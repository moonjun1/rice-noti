"""
Slack webhook sender.

Builds and POSTs a Slack message that includes the Instagram post image
(as an attachment), the caption, and a Korean header "오늘의 메뉴 🍱".

Slack attachments payload format used::

    {
        "text": "🍱 오늘의 Oakwood 카페테리아 메뉴가 올라왔어요!",
        "attachments": [
            {
                "image_url": "<instagram_image_url>",
                "text": "<caption>",
                "footer": "Oakwood Cafeteria Seoul",
                "ts": <unix_timestamp>
            }
        ]
    }
"""

from __future__ import annotations

import calendar
import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

import httpx

from gemini import DishNutrition
from instagram import InstagramPost

logger = logging.getLogger(__name__)

# Slack API constants
SLACK_TIMEOUT = 10  # seconds
MAX_CAPTION_LENGTH = 3000  # Slack attachment text limit


# ---------------------------------------------------------------------------
# Alert type
# ---------------------------------------------------------------------------


class AlertType(str, Enum):
    IMMEDIATE = "immediate"  # New-post detected during polling
    NOON = "noon"            # Scheduled daily noon notification


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _truncate(text: str, max_len: int = MAX_CAPTION_LENGTH) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _iso_to_unix(iso_str: Optional[str]) -> Optional[int]:
    """
    Convert an ISO 8601 datetime string to a UNIX timestamp (integer).

    Returns None if *iso_str* is absent or cannot be parsed.
    Slack's ``ts`` field expects a UNIX timestamp as an integer or numeric string.
    """
    if not iso_str:
        return None
    # Try common ISO 8601 formats
    formats = [
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(iso_str, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return calendar.timegm(dt.utctimetuple())
        except ValueError:
            continue
    logger.debug("Could not parse timestamp %r", iso_str)
    return None


# ---------------------------------------------------------------------------
# Payload builder
# ---------------------------------------------------------------------------


def _build_header_text(alert_type: AlertType) -> str:
    if alert_type == AlertType.NOON:
        return "🍱 오늘의 Oakwood 카페테리아 메뉴가 올라왔어요!"
    return "🔔 Oakwood 카페테리아에 새 게시물이 올라왔어요!"


def _build_nutrition_text(dishes: list[DishNutrition]) -> str:
    """Format dish nutrition list into a Slack mrkdwn string."""
    lines = ["📊 *영양 정보 (Gemini AI 추정)*"]
    for d in dishes:
        lines.append(
            f"• *{d.dish}*: 🔥 {d.calories}kcal"
            f" | 💪 단백질 {d.protein_g}g"
            f" | 🌾 탄수화물 {d.carbs_g}g"
            f" | 🥑 지방 {d.fat_g}g"
        )

    total_cal = sum(d.calories for d in dishes)
    total_pro = round(sum(d.protein_g for d in dishes), 1)
    total_car = round(sum(d.carbs_g for d in dishes), 1)
    total_fat = round(sum(d.fat_g for d in dishes), 1)

    lines.append("")
    lines.append(
        f"*총합 — 🔥 {total_cal}kcal"
        f" | 💪 단백질 {total_pro}g"
        f" | 🌾 탄수화물 {total_car}g"
        f" | 🥑 지방 {total_fat}g*"
    )
    return "\n".join(lines)


def _build_payload(
    post: InstagramPost,
    alert_type: AlertType,
    nutrition: list[DishNutrition] | None = None,
) -> dict[str, Any]:
    """
    Construct the Slack incoming webhook JSON payload.

    The top-level ``text`` field is the notification header and also serves
    as the fallback message in environments that cannot render attachments.

    The ``attachments`` list carries the inline image, caption, footer, and
    timestamp in the format Slack's legacy attachment API expects.
    If *nutrition* is provided, a second attachment with per-dish nutrition
    info is appended below the menu image.
    """
    caption = _truncate((post.caption or "").strip())
    ts = _iso_to_unix(post.timestamp)

    image_attachment: dict[str, Any] = {
        "image_url": post.image_url,
        "text": caption,
        "footer": "Oakwood Cafeteria Seoul",
        "footer_icon": "https://www.instagram.com/favicon.ico",
        "title": "Instagram에서 보기 →",
        "title_link": post.post_url,
        "color": "#E1306C",  # Instagram brand pink
    }
    if ts is not None:
        image_attachment["ts"] = ts

    attachments: list[dict[str, Any]] = [image_attachment]

    if nutrition:
        attachments.append(
            {
                "text": _build_nutrition_text(nutrition),
                "color": "#36a64f",  # green
                "mrkdwn_in": ["text"],
            }
        )

    return {
        "text": _build_header_text(alert_type),
        "attachments": attachments,
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def send_post_to_slack(
    webhook_url: str,
    post: InstagramPost,
    alert_type: AlertType = AlertType.IMMEDIATE,
    nutrition: list[DishNutrition] | None = None,
) -> bool:
    """
    POST *post* to the Slack *webhook_url*.

    Returns True on success, False on any failure.  Errors are logged but
    never re-raised so the caller can continue its polling/scheduling loop.
    """
    payload = _build_payload(post, alert_type, nutrition=nutrition)
    logger.debug(
        "Sending %s Slack alert for post %s", alert_type.value, post.post_id
    )

    try:
        response = httpx.post(
            webhook_url,
            json=payload,
            timeout=SLACK_TIMEOUT,
        )
        response.raise_for_status()

        # Slack webhooks return the literal string "ok" on success
        if response.text.strip().lower() == "ok":
            logger.info(
                "Slack notification sent (%s) — post %s",
                alert_type.value,
                post.post_id,
            )
            return True

        logger.warning(
            "Slack responded with unexpected body (status=%s): %s",
            response.status_code,
            response.text[:200],
        )
        return False

    except httpx.HTTPStatusError as exc:
        logger.error(
            "Slack webhook returned HTTP %s: %s",
            exc.response.status_code,
            exc.response.text[:200],
        )
    except httpx.RequestError as exc:
        logger.error("Network error sending to Slack: %s", exc)
    except Exception as exc:
        logger.error("Unexpected error sending to Slack: %s", exc)

    return False
