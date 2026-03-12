"""
Instagram scraper using instaloader.

Fetches the latest post from a public Instagram profile without login.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import instaloader

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class InstagramPost:
    """Represents the data extracted from a single Instagram post."""

    post_id: str
    post_url: str
    image_url: str
    caption: str
    timestamp: Optional[str]


def fetch_latest_post(account: str, retries: int = 2) -> Optional[InstagramPost]:
    """
    Fetch the most recent post from a public Instagram account.

    Returns None if scraping fails after retries.
    """
    L = instaloader.Instaloader()

    for attempt in range(retries + 1):
        try:
            profile = instaloader.Profile.from_username(L.context, account)
            posts = profile.get_posts()
            latest = next(iter(posts))

            timestamp_str = None
            if latest.date_utc:
                timestamp_str = latest.date_utc.replace(tzinfo=timezone.utc).isoformat()

            return InstagramPost(
                post_id=latest.shortcode,
                post_url=f"https://www.instagram.com/p/{latest.shortcode}/",
                image_url=latest.url,
                caption=latest.caption or "",
                timestamp=timestamp_str,
            )

        except StopIteration:
            logger.warning("No posts found for account: %s", account)
            return None
        except Exception as e:
            logger.warning("Attempt %d/%d failed: %s", attempt + 1, retries + 1, e)
            if attempt == retries:
                logger.error("All attempts failed for account: %s", account)
                return None

    return None
