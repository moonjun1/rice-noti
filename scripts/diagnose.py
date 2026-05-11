"""
Diagnose why Instagram profile scraping returns 0 posts.

Loads .ig_cookies.json, visits the profile, and dumps:
  - logs/diag_screenshot.png      full-page screenshot
  - logs/diag_page.html           rendered HTML
  - logs/diag_summary.txt         counts + signals
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COOKIES_PATH = ROOT / ".ig_cookies.json"
LOG_DIR = ROOT / "logs"
ACCOUNT = "oakwood_cafeteria_seoul"


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright not installed.")
        return 1

    LOG_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
        )
        if COOKIES_PATH.exists():
            ctx.add_cookies(json.loads(COOKIES_PATH.read_text()))

        page = ctx.new_page()
        url = f"https://www.instagram.com/{ACCOUNT}/"
        resp = page.goto(url, wait_until="networkidle", timeout=30000)

        final_url = page.url
        status = resp.status if resp else None
        title = page.title()

        # Try to wait for the post grid; don't fail if absent.
        try:
            page.wait_for_selector('a[href*="/p/"]', timeout=8000)
        except Exception:
            pass

        post_links = page.query_selector_all('a[href*="/p/"]')
        login_form = page.query_selector('input[name="username"]')
        login_link = page.query_selector('a[href*="/accounts/login/"]')
        has_challenge = "challenge" in final_url or "login" in final_url
        ratelimit_text = "Please wait a few minutes" in page.content()

        html = page.content()
        screenshot = LOG_DIR / "diag_screenshot.png"
        html_path = LOG_DIR / "diag_page.html"
        summary_path = LOG_DIR / "diag_summary.txt"

        page.screenshot(path=str(screenshot), full_page=True)
        html_path.write_text(html, encoding="utf-8")

        summary = "\n".join(
            [
                f"requested:        {url}",
                f"final_url:        {final_url}",
                f"http_status:      {status}",
                f"title:            {title}",
                f"html_length:      {len(html)}",
                f"post_link_count:  {len(post_links)}",
                f"login_form_seen:  {bool(login_form)}",
                f"login_link_seen:  {bool(login_link)}",
                f"redirected_auth:  {has_challenge}",
                f"ratelimit_text:   {ratelimit_text}",
                f"cookies_loaded:   {len(json.loads(COOKIES_PATH.read_text())) if COOKIES_PATH.exists() else 0}",
            ]
        )
        summary_path.write_text(summary)
        print(summary)
        browser.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
