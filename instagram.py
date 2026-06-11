"""
Instagram scraper with Playwright (cookie-authenticated).

Uses a headless browser with saved cookies to bypass Instagram's login wall.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

COOKIES_PATH = Path(__file__).parent / ".ig_cookies.json"


@dataclass(frozen=True)
class InstagramPost:
    """Represents the data extracted from a single Instagram post."""

    post_id: str
    post_url: str
    image_url: str
    caption: str
    timestamp: Optional[str]


def _load_cookies() -> list[dict]:
    """Load Instagram cookies from disk."""
    if not COOKIES_PATH.exists():
        logger.warning("No cookies file at %s", COOKIES_PATH)
        return []
    with open(COOKIES_PATH) as f:
        return json.load(f)


def _extract_post_from_page(page, shortcode: str) -> Optional[InstagramPost]:
    """Extract post data from an already-navigated Playwright page."""
    post_url = f"https://www.instagram.com/p/{shortcode}/"

    # Prefer the actual <img> (uncropped) over og:image (square-cropped)
    image_url = ""
    all_imgs = page.query_selector_all('img[src*="cdninstagram"]')
    for img_el in all_imgs:
        alt = img_el.get_attribute("alt") or ""
        if "profile picture" in alt.lower():
            continue
        image_url = img_el.get_attribute("src") or ""
        if image_url:
            break
    if not image_url:
        og_image = page.query_selector('meta[property="og:image"]')
        if og_image:
            image_url = og_image.get_attribute("content") or ""

    caption = ""
    og_desc = page.query_selector('meta[property="og:description"]')
    if og_desc:
        caption = og_desc.get_attribute("content") or ""

    timestamp_str = None
    time_el = page.query_selector("time[datetime]")
    if time_el:
        timestamp_str = time_el.get_attribute("datetime")

    if not image_url:
        logger.warning("Could not extract image URL for post %s", shortcode)
        return None

    return InstagramPost(
        post_id=shortcode,
        post_url=post_url,
        image_url=image_url,
        caption=caption,
        timestamp=timestamp_str,
    )


def _open_browser_context(playwright):
    """Create a Playwright browser context with Instagram cookies."""
    browser = playwright.chromium.launch(headless=True)
    ctx = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        viewport={"width": 1280, "height": 900},
    )
    cookies = _load_cookies()
    if cookies:
        ctx.add_cookies(cookies)
    return browser, ctx


def fetch_latest_post(account: str, **kwargs) -> Optional[InstagramPost]:
    """Fetch the most recent post from an Instagram account."""
    posts = fetch_recent_posts(account, count=1)
    return posts[0] if posts else None


def fetch_recent_posts(account: str, count: int = 6) -> list[InstagramPost]:
    """
    Fetch the *count* most recent posts from an Instagram account.

    Returns a list of InstagramPost ordered newest-first.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.error("Playwright not installed")
        return []

    try:
        with sync_playwright() as p:
            browser, ctx = _open_browser_context(p)
            page = ctx.new_page()

            page.goto(
                f"https://www.instagram.com/{account}/",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            try:
                page.wait_for_selector('a[href*="/p/"]', timeout=15000)
            except Exception:
                pass

            post_links = page.query_selector_all('a[href*="/p/"]')
            if not post_links:
                logger.warning("No post links found on profile page")
                browser.close()
                return []

            # Collect unique shortcodes
            shortcodes: list[str] = []
            for link in post_links:
                href = link.get_attribute("href") or ""
                sc = href.strip("/").split("/")[-1]
                if sc and sc not in shortcodes:
                    shortcodes.append(sc)
                if len(shortcodes) >= count:
                    break

            results: list[InstagramPost] = []
            for sc in shortcodes:
                page.goto(
                    f"https://www.instagram.com/p/{sc}/",
                    wait_until="domcontentloaded",
                    timeout=20000,
                )
                try:
                    page.wait_for_selector('img[src*="cdninstagram"], meta[property="og:image"]', timeout=10000)
                except Exception:
                    pass
                post = _extract_post_from_page(page, sc)
                if post:
                    results.append(post)
                    logger.info("Fetched post %s", sc)

            browser.close()
            return results

    except Exception as e:
        logger.error("Playwright fetch failed: %s", e)
        return []
