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
    get_last_noon_sent_date,
    get_last_post_id,
    set_last_noon_sent_date,
    set_last_post_id,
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
TIMEZONE: str = os.environ.get("TIMEZONE", "Asia/Seoul")
GEMINI_API_KEY: str = os.environ.get("GEMINI_API_KEY", "")

# 인스타 체크 활성 시간대 (10:30 ~ 12:30)
POLL_WINDOW_START = (10, 30)  # (hour, minute)
POLL_WINDOW_END   = (12, 30)


# ---------------------------------------------------------------------------
# Workday / holiday guard
# ---------------------------------------------------------------------------

def _is_workday(now: datetime) -> bool:
    """평일(월~금)이고 한국 공휴일이 아닌 날이면 True."""
    if now.weekday() >= 5:  # 5=토, 6=일
        return False
    kr_holidays = holidays.KR(years=now.year)
    return now.date() not in kr_holidays


def _is_in_poll_window(now: datetime) -> bool:
    """현재 시각이 10:30 ~ 12:30 사이이면 True."""
    start = now.replace(hour=POLL_WINDOW_START[0], minute=POLL_WINDOW_START[1], second=0, microsecond=0)
    end   = now.replace(hour=POLL_WINDOW_END[0],   minute=POLL_WINDOW_END[1],   second=0, microsecond=0)
    return start <= now <= end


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


def _poll_callback() -> None:
    """
    Called every CHECK_INTERVAL_MINUTES by PollingScheduler.

    Sends a Slack alert only when the scraped post ID differs from the
    last recorded post ID (new post detection).
    Only runs on weekdays (Mon–Fri), non-holidays, between 10:30–12:30 KST.
    """
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)

    if not _is_workday(now):
        logger.info("오늘은 주말 또는 공휴일 — 폴링 건너뜀.")
        return
    if not _is_in_poll_window(now):
        logger.info("현재 시각 %s은 체크 시간대(10:30~12:30) 외 — 폴링 건너뜀.", now.strftime("%H:%M"))
        return

    logger.info("Polling Instagram for new posts...")
    try:
        post = fetch_latest_post(INSTAGRAM_ACCOUNT)
    except LoginWallError as exc:
        logger.error("Login wall during polling; skipping this cycle. %s", exc)
        return

    if post is None:
        logger.info("No post retrieved; will retry at next interval.")
        return

    last_seen = get_last_post_id()
    if post.post_id == last_seen:
        logger.info("No new post (latest: %s).", post.post_id)
        return

    logger.info(
        "New post detected: %s (previous: %s)", post.post_id, last_seen or "<none>"
    )
    sent = send_post_to_slack(SLACK_WEBHOOK_URL, post, alert_type=AlertType.IMMEDIATE)
    if sent:
        set_last_post_id(post.post_id)


# ---------------------------------------------------------------------------
# Mode 2: Noon scheduled notification
# ---------------------------------------------------------------------------


def _find_weekly_schedule(posts: list[InstagramPost]) -> Optional[InstagramPost]:
    """최근 포스트 중 주간식단표를 찾는다 (캡션에 '식단표' 포함)."""
    for post in posts:
        if "식단표" in post.caption:
            return post
    return None


def _find_daily_menu(posts: list[InstagramPost]) -> Optional[InstagramPost]:
    """최근 포스트 중 오늘의 일일 메뉴를 찾는다 (캡션에 '중식' 포함)."""
    for post in posts:
        if "중식" in post.caption:
            return post
    return None


def _noon_callback() -> None:
    """
    Called daily at NOON_HOUR by NoonScheduler.

    On Mondays: sends the weekly schedule + daily menu.
    Other days: sends only the daily menu.
    Only runs on weekdays (Mon–Fri) and non-holidays.
    """
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    today = now.strftime("%Y-%m-%d")

    if not _is_workday(now):
        logger.info("오늘은 주말 또는 공휴일 (%s) — 12시 알림 건너뜀.", today)
        return

    if get_last_noon_sent_date() == today:
        logger.info("Noon notification already sent today (%s); skipping.", today)
        return

    logger.info("Noon callback triggered — fetching recent posts.")
    posts = fetch_recent_posts(INSTAGRAM_ACCOUNT, count=6)
    if not posts:
        logger.warning("Noon callback: could not retrieve any posts.")
        return

    is_monday = now.weekday() == 0
    sent_any = False

    # 월요일: 주간식단표 먼저 전송
    if is_monday:
        weekly = _find_weekly_schedule(posts)
        if weekly:
            logger.info("월요일 — 주간식단표 전송: %s", weekly.post_id)
            send_post_to_slack(SLACK_WEBHOOK_URL, weekly, alert_type=AlertType.NOON)
            sent_any = True
        else:
            logger.warning("월요일이지만 주간식단표를 찾지 못함.")

    # 매일: 오늘의 일일 메뉴 전송
    daily = _find_daily_menu(posts)
    if daily:
        logger.info("오늘의 식단 전송: %s", daily.post_id)
        nutrition = None
        if GEMINI_API_KEY:
            nutrition = analyze_menu_nutrition(daily.image_url, daily.caption, GEMINI_API_KEY)
        send_post_to_slack(SLACK_WEBHOOK_URL, daily, alert_type=AlertType.NOON, nutrition=nutrition)
        set_last_post_id(daily.post_id)
        sent_any = True
    else:
        # 일일 메뉴 없으면 최신 포스트라도 전송
        logger.warning("일일 메뉴(중식)를 찾지 못함 — 최신 포스트 전송.")
        latest = posts[0]
        nutrition = None
        if GEMINI_API_KEY:
            nutrition = analyze_menu_nutrition(latest.image_url, latest.caption, GEMINI_API_KEY)
        send_post_to_slack(SLACK_WEBHOOK_URL, latest, alert_type=AlertType.NOON, nutrition=nutrition)
        set_last_post_id(latest.post_id)
        sent_any = True

    if sent_any:
        set_last_noon_sent_date(today)
    else:
        logger.warning("Noon callback: 아무 포스트도 전송하지 못함.")


# ---------------------------------------------------------------------------
# Run modes
# ---------------------------------------------------------------------------


def run_both() -> None:
    """Run polling and noon scheduler concurrently (blocks until interrupted)."""
    noon_sched = NoonScheduler(
        callback=_noon_callback,
        hour=NOON_HOUR,
        minute=NOON_MINUTE,
        timezone=TIMEZONE,
    )
    noon_sched.start()
    logger.info("Next noon notification: %s", noon_sched.next_run_str())

    poll_sched = PollingScheduler(
        callback=_poll_callback,
        interval_minutes=CHECK_INTERVAL_MINUTES,
    )
    poll_sched.start()

    _wait_for_shutdown()

    poll_sched.stop()
    noon_sched.stop()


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
    """Run only the noon scheduler (blocks until interrupted)."""
    noon_sched = NoonScheduler(
        callback=_noon_callback,
        hour=NOON_HOUR,
        minute=NOON_MINUTE,
        timezone=TIMEZONE,
    )
    noon_sched.start()
    logger.info("Next noon notification: %s", noon_sched.next_run_str())
    _wait_for_shutdown()
    noon_sched.stop()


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
        "Rice starting up (account=@%s, mode=%s, interval=%dm, noon=%02d:00 %s)",
        INSTAGRAM_ACCOUNT,
        mode_label,
        CHECK_INTERVAL_MINUTES,
        NOON_HOUR,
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
