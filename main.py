"""
Rice — Oakwood Cafeteria Seoul Instagram → Slack notifier.

Runs two concurrent scheduling modes:

  poll   Checks Instagram every CHECK_INTERVAL_MINUTES (default: 15).
         Sends a Slack alert only when a NEW post is detected.

  noon   Sends the latest post automatically at NOON_HOUR (default: 12:00 KST)
         every day regardless of whether the post was seen before.

Both modes run concurrently by default.

Usage
-----
    python main.py                  # both modes (default)
    python main.py --mode poll      # polling only
    python main.py --mode noon      # noon scheduler only
    python main.py --once           # fetch once and send immediately, then exit
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from datetime import datetime
from typing import Optional

import holidays
import pytz
from dotenv import load_dotenv

from gemini import analyze_menu_nutrition
from instagram import InstagramPost, fetch_latest_post, fetch_recent_posts
from scheduler import NoonScheduler, PollingScheduler
from slack import AlertType, send_post_to_slack
from state import (
    get_last_dinner_sent_date,
    get_last_lunch_sent_date,
    get_last_post_id,
    get_last_weekly_sent_date,
    set_last_dinner_sent_date,
    set_last_lunch_sent_date,
    set_last_post_id,
    set_last_weekly_sent_date,
)

# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("rice")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SLACK_WEBHOOK_URL: str = os.environ.get("SLACK_WEBHOOK_URL", "")
INSTAGRAM_ACCOUNT: str = os.environ.get("INSTAGRAM_ACCOUNT", "oakwood_cafeteria_seoul")
CHECK_INTERVAL_MINUTES: int = int(os.environ.get("CHECK_INTERVAL_MINUTES", "15"))
NOON_HOUR: int = int(os.environ.get("NOON_HOUR", "12"))
NOON_MINUTE: int = int(os.environ.get("NOON_MINUTE", "20"))
DINNER_HOUR: int = int(os.environ.get("DINNER_HOUR", "17"))
DINNER_MINUTE: int = int(os.environ.get("DINNER_MINUTE", "0"))
TIMEZONE: str = os.environ.get("TIMEZONE", "Asia/Seoul")
GEMINI_API_KEY: str = os.environ.get("GEMINI_API_KEY", "")

# 인스타 체크 활성 시간대
LUNCH_WINDOW  = ((10, 30), (12, 30))
DINNER_WINDOW = ((16,  0), (17,  0))


# ---------------------------------------------------------------------------
# Workday / holiday guard
# ---------------------------------------------------------------------------

def _is_workday(now: datetime) -> bool:
    """평일(월~금)이고 한국 공휴일이 아닌 날이면 True."""
    if now.weekday() >= 5:  # 5=토, 6=일
        return False
    kr_holidays = holidays.KR(years=now.year)
    return now.date() not in kr_holidays


def _in_window(now: datetime, window: tuple[tuple[int, int], tuple[int, int]]) -> bool:
    (sh, sm), (eh, em) = window
    start = now.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end   = now.replace(hour=eh, minute=em, second=0, microsecond=0)
    return start <= now <= end


def _parse_post_datetime(post: InstagramPost, tz) -> Optional[datetime]:
    """Parse post.timestamp (ISO8601) into a tz-aware datetime in *tz*."""
    if not post.timestamp:
        return None
    raw = post.timestamp.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = pytz.utc.localize(dt)
    return dt.astimezone(tz)


def _is_today_post(post: InstagramPost, tz) -> bool:
    dt = _parse_post_datetime(post, tz)
    if dt is None:
        return False
    return dt.date() == datetime.now(tz).date()


# 포스트 업로드 시각(KST) 기준 끼니 판별 — 캡션 키워드 의존 제거.
# 카페테리아가 캡션 양식("중식입니다." 등)을 바꿔도 깨지지 않도록,
# 점심은 오전 10~12시, 저녁은 오후 16~18시 사이에 올라온 포스트로 본다.
LUNCH_POST_HOURS = (10, 12)   # 10:00 ≤ 업로드 < 12:00 → 점심
DINNER_POST_HOURS = (16, 18)  # 16:00 ≤ 업로드 < 18:00 → 저녁


def _post_meal_type(post: "InstagramPost", tz) -> Optional[str]:
    """오늘 업로드된 포스트면 업로드 시각으로 'lunch'/'dinner' 분류, 아니면 None."""
    dt = _parse_post_datetime(post, tz)
    if dt is None or dt.date() != datetime.now(tz).date():
        return None
    if LUNCH_POST_HOURS[0] <= dt.hour < LUNCH_POST_HOURS[1]:
        return "lunch"
    if DINNER_POST_HOURS[0] <= dt.hour < DINNER_POST_HOURS[1]:
        return "dinner"
    return None


def _find_meal_post(
    posts: list["InstagramPost"], meal: str, tz
) -> Optional["InstagramPost"]:
    """오늘 업로드 시각이 *meal*('lunch'|'dinner') 끼니에 해당하는 첫 포스트."""
    for post in posts:
        if _post_meal_type(post, tz) == meal:
            return post
    return None


# ---------------------------------------------------------------------------
# Configuration validation
# ---------------------------------------------------------------------------


def _validate_config() -> None:
    errors: list[str] = []

    if not SLACK_WEBHOOK_URL:
        errors.append("SLACK_WEBHOOK_URL is not set in environment / .env")
    elif not SLACK_WEBHOOK_URL.startswith("https://hooks.slack.com/"):
        errors.append(
            f"SLACK_WEBHOOK_URL looks invalid: {SLACK_WEBHOOK_URL!r}. "
            "Expected https://hooks.slack.com/..."
        )

    if not (1 <= CHECK_INTERVAL_MINUTES <= 1440):
        errors.append(
            f"CHECK_INTERVAL_MINUTES must be 1-1440, got {CHECK_INTERVAL_MINUTES}"
        )

    if not (0 <= NOON_HOUR <= 23):
        errors.append(f"NOON_HOUR must be 0-23, got {NOON_HOUR}")

    try:
        pytz.timezone(TIMEZONE)
    except Exception:
        errors.append(f"TIMEZONE is invalid: {TIMEZONE!r}")

    if errors:
        for err in errors:
            logger.error("Config error: %s", err)
        sys.exit(1)


# ---------------------------------------------------------------------------
# Core fetch-and-send logic (shared by both modes)
# ---------------------------------------------------------------------------


def _fetch_and_send(alert_type: AlertType) -> Optional[InstagramPost]:
    """
    Fetch the latest Instagram post and send it to Slack.

    Returns the post on success, None otherwise.
    """
    logger.info("Fetching latest post from @%s ...", INSTAGRAM_ACCOUNT)
    try:
        post = fetch_latest_post(INSTAGRAM_ACCOUNT)
    except LoginWallError as exc:
        logger.error("Instagram login wall encountered: %s", exc)
        return None

    if post is None:
        logger.warning("No post returned from the Instagram scraper.")
        return None

    logger.info("Fetched post: %s (id=%s)", post.post_url, post.post_id)

    nutrition = None
    if GEMINI_API_KEY:
        logger.info("Analyzing menu nutrition with Gemini...")
        nutrition = analyze_menu_nutrition(post.image_url, post.caption, GEMINI_API_KEY)
        if nutrition:
            logger.info("Gemini identified %d dish(es).", len(nutrition))
        else:
            logger.warning("Gemini returned no nutrition data; sending without it.")
    else:
        logger.debug("GEMINI_API_KEY not set — skipping nutrition analysis.")

    sent = send_post_to_slack(SLACK_WEBHOOK_URL, post, alert_type=alert_type, nutrition=nutrition)
    return post if sent else None


# ---------------------------------------------------------------------------
# Mode 1: Immediate polling
# ---------------------------------------------------------------------------


def _send_meal(
    post: InstagramPost,
    alert_type: AlertType,
    today: str,
    meal: str,
) -> bool:
    """Run Gemini analysis (if configured) and post to Slack. Mark state on success."""
    nutrition = None
    if GEMINI_API_KEY:
        nutrition = analyze_menu_nutrition(post.image_url, post.caption, GEMINI_API_KEY)
    sent = send_post_to_slack(SLACK_WEBHOOK_URL, post, alert_type=alert_type, nutrition=nutrition)
    if sent:
        set_last_post_id(post.post_id)
        if meal == "lunch":
            set_last_lunch_sent_date(today)
        elif meal == "dinner":
            set_last_dinner_sent_date(today)
    return sent


def _poll_callback() -> None:
    """
    Called every CHECK_INTERVAL_MINUTES by PollingScheduler.

    평일 한정. 점심 윈도우(10:30~12:30)에는 오늘 날짜의 '중식' 포스트를,
    저녁 윈도우(16:00~17:00)에는 오늘 날짜의 '석식' 포스트를 찾아 전송.
    각 끼니는 하루 한 번만 전송.
    """
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    today = now.strftime("%Y-%m-%d")

    if not _is_workday(now):
        logger.info("오늘은 주말 또는 공휴일 — 폴링 건너뜀.")
        return

    in_lunch  = _in_window(now, LUNCH_WINDOW)
    in_dinner = _in_window(now, DINNER_WINDOW)
    if not (in_lunch or in_dinner):
        logger.info("현재 %s — 폴링 시간대 외, 건너뜀.", now.strftime("%H:%M"))
        return

    lunch_needed  = in_lunch  and get_last_lunch_sent_date()  != today
    dinner_needed = in_dinner and get_last_dinner_sent_date() != today
    if not (lunch_needed or dinner_needed):
        logger.info("이미 해당 끼니 전송 완료 — 건너뜀.")
        return

    logger.info("Polling Instagram (lunch=%s, dinner=%s)...", lunch_needed, dinner_needed)
    posts = fetch_recent_posts(INSTAGRAM_ACCOUNT, count=6)
    if not posts:
        logger.info("No posts retrieved; will retry next interval.")
        return

    if lunch_needed:
        lunch = _find_meal_post(posts, "lunch", tz)
        if lunch:
            logger.info("점심(중식) 새 포스트 감지: %s", lunch.post_id)
            _send_meal(lunch, AlertType.IMMEDIATE, today, "lunch")
        else:
            logger.info("오늘자 중식 포스트 아직 없음.")

    if dinner_needed:
        dinner = _find_meal_post(posts, "dinner", tz)
        if dinner:
            logger.info("저녁(석식) 새 포스트 감지: %s", dinner.post_id)
            _send_meal(dinner, AlertType.IMMEDIATE, today, "dinner")
        else:
            logger.info("오늘자 석식 포스트 아직 없음.")


# ---------------------------------------------------------------------------
# Mode 2: Noon scheduled notification
# ---------------------------------------------------------------------------


def _find_weekly_schedule(posts: list[InstagramPost], tz) -> Optional[InstagramPost]:
    """오늘 날짜의 주간식단표 포스트 (캡션에 '식단표' 포함)."""
    for post in posts:
        if "식단표" in (post.caption or "") and _is_today_post(post, tz):
            return post
    return None


def _lunch_callback() -> None:
    """
    12:20 정시 점심 알림. 월요일에는 주간식단표도 함께 전송.
    이미 폴링에서 전송됐으면 건너뜀.
    """
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    today = now.strftime("%Y-%m-%d")

    if not _is_workday(now):
        logger.info("오늘은 주말/공휴일 (%s) — 점심 알림 건너뜀.", today)
        return

    lunch_done  = get_last_lunch_sent_date()  == today
    weekly_done = get_last_weekly_sent_date() == today
    is_monday   = now.weekday() == 0

    if lunch_done and (not is_monday or weekly_done):
        logger.info("점심 알림 이미 처리됨 (%s).", today)
        return

    logger.info("점심 정시 알림 — 포스트 조회.")
    posts = fetch_recent_posts(INSTAGRAM_ACCOUNT, count=6)
    if not posts:
        logger.warning("점심 알림: 포스트를 받지 못함.")
        return

    if is_monday and not weekly_done:
        weekly = _find_weekly_schedule(posts, tz)
        if weekly:
            logger.info("월요일 — 주간식단표 전송: %s", weekly.post_id)
            if send_post_to_slack(SLACK_WEBHOOK_URL, weekly, alert_type=AlertType.NOON):
                set_last_weekly_sent_date(today)
        else:
            logger.info("월요일이지만 오늘자 주간식단표 없음.")

    if not lunch_done:
        lunch = _find_meal_post(posts, "lunch", tz)
        if lunch:
            logger.info("점심 메뉴 전송: %s", lunch.post_id)
            _send_meal(lunch, AlertType.NOON, today, "lunch")
        else:
            logger.info("오늘자 중식 포스트 없음 — 점심 알림 생략.")


def _dinner_callback() -> None:
    """17:00 정시 저녁 알림. 폴링에서 이미 전송됐으면 건너뜀."""
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    today = now.strftime("%Y-%m-%d")

    if not _is_workday(now):
        logger.info("오늘은 주말/공휴일 (%s) — 저녁 알림 건너뜀.", today)
        return

    if get_last_dinner_sent_date() == today:
        logger.info("저녁 알림 이미 처리됨 (%s).", today)
        return

    logger.info("저녁 정시 알림 — 포스트 조회.")
    posts = fetch_recent_posts(INSTAGRAM_ACCOUNT, count=6)
    if not posts:
        logger.warning("저녁 알림: 포스트를 받지 못함.")
        return

    dinner = _find_meal_post(posts, "dinner", tz)
    if dinner:
        logger.info("저녁 메뉴 전송: %s", dinner.post_id)
        _send_meal(dinner, AlertType.NOON, today, "dinner")
    else:
        logger.info("오늘자 석식 포스트 없음 — 저녁 알림 생략.")


# ---------------------------------------------------------------------------
# Run modes
# ---------------------------------------------------------------------------


def _build_lunch_scheduler() -> NoonScheduler:
    return NoonScheduler(
        callback=_lunch_callback,
        hour=NOON_HOUR,
        minute=NOON_MINUTE,
        timezone=TIMEZONE,
    )


def _build_dinner_scheduler() -> NoonScheduler:
    return NoonScheduler(
        callback=_dinner_callback,
        hour=DINNER_HOUR,
        minute=DINNER_MINUTE,
        timezone=TIMEZONE,
    )


def run_both() -> None:
    """Run polling + lunch + dinner schedulers concurrently."""
    lunch_sched  = _build_lunch_scheduler()
    dinner_sched = _build_dinner_scheduler()
    lunch_sched.start()
    dinner_sched.start()
    logger.info("Next lunch:  %s",  lunch_sched.next_run_str())
    logger.info("Next dinner: %s", dinner_sched.next_run_str())

    poll_sched = PollingScheduler(
        callback=_poll_callback,
        interval_minutes=CHECK_INTERVAL_MINUTES,
    )
    poll_sched.start()

    _wait_for_shutdown()

    poll_sched.stop()
    lunch_sched.stop()
    dinner_sched.stop()


def run_poll_only() -> None:
    """Run only the polling loop (blocks until interrupted)."""
    poll_sched = PollingScheduler(
        callback=_poll_callback,
        interval_minutes=CHECK_INTERVAL_MINUTES,
    )
    poll_sched.start()
    _wait_for_shutdown()
    poll_sched.stop()


def run_noon_only() -> None:
    """Run only the lunch + dinner schedulers (blocks until interrupted)."""
    lunch_sched  = _build_lunch_scheduler()
    dinner_sched = _build_dinner_scheduler()
    lunch_sched.start()
    dinner_sched.start()
    logger.info("Next lunch:  %s",  lunch_sched.next_run_str())
    logger.info("Next dinner: %s", dinner_sched.next_run_str())
    _wait_for_shutdown()
    lunch_sched.stop()
    dinner_sched.stop()


def run_once() -> None:
    """Fetch once and send immediately — useful for manual testing."""
    logger.info("One-shot mode: fetching and sending immediately.")
    post = _fetch_and_send(AlertType.IMMEDIATE)
    if post:
        logger.info("Done. Sent post: %s", post.post_url)
    else:
        logger.warning("Done. No post was sent.")
        sys.exit(1)


# ---------------------------------------------------------------------------
# Graceful shutdown
# ---------------------------------------------------------------------------

_shutdown_event = threading.Event()


def _wait_for_shutdown() -> None:
    """Block the main thread until a shutdown signal is received."""
    try:
        _shutdown_event.wait()
    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt received — shutting down.")


def _install_signal_handlers() -> None:
    def _handler(signum, frame):  # noqa: ANN001
        logger.info("Signal %s received — initiating shutdown...", signum)
        _shutdown_event.set()

    signal.signal(signal.SIGINT, _handler)
    signal.signal(signal.SIGTERM, _handler)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Rice — Oakwood Cafeteria Seoul Instagram → Slack notifier",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--mode",
        choices=["both", "poll", "noon"],
        default="both",
        help="Scheduling mode to run (default: both)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Fetch latest post, send to Slack, then exit immediately",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    _validate_config()
    _install_signal_handlers()

    mode_label = "once" if args.once else args.mode
    logger.info(
        "Rice starting up (account=@%s, mode=%s, interval=%dm, lunch=%02d:%02d, dinner=%02d:%02d %s)",
        INSTAGRAM_ACCOUNT,
        mode_label,
        CHECK_INTERVAL_MINUTES,
        NOON_HOUR,
        NOON_MINUTE,
        DINNER_HOUR,
        DINNER_MINUTE,
        TIMEZONE,
    )

    if args.once:
        run_once()
    elif args.mode == "poll":
        run_poll_only()
    elif args.mode == "noon":
        run_noon_only()
    else:
        run_both()


if __name__ == "__main__":
    main()
