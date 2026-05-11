"""
Refresh Instagram cookies for the rice bot.

Opens a headful Chromium window. Log in manually (including 2FA if any),
then come back to the terminal and press Enter. Cookies are saved to
.ig_cookies.json and a screenshot is saved to logs/after_login.png.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COOKIES_PATH = ROOT / ".ig_cookies.json"
SCREENSHOT_PATH = ROOT / "logs" / "after_login.png"


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright not installed. Run: pip install playwright && playwright install chromium")
        return 1

    SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
        )

        if COOKIES_PATH.exists():
            try:
                ctx.add_cookies(json.loads(COOKIES_PATH.read_text()))
                print(f"Loaded existing cookies from {COOKIES_PATH.name}")
            except Exception as e:
                print(f"Could not reuse old cookies ({e}); continuing fresh.")

        page = ctx.new_page()
        page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded")

        print()
        print("=" * 60)
        print("Log in to Instagram in the opened window.")
        print("Complete any 2FA / 'save login info' prompts.")
        print("Waiting for `sessionid` cookie to appear (up to 10 min)...")
        print("=" * 60)

        import time
        deadline = time.time() + 600
        cookies: list[dict] = []
        while time.time() < deadline:
            cookies = ctx.cookies()
            if any(c["name"] == "sessionid" for c in cookies):
                print("Detected `sessionid` — login complete.")
                # Give IG a moment to set ds_user_id etc.
                time.sleep(3)
                cookies = ctx.cookies()
                break
            time.sleep(2)
        else:
            print("Timed out waiting for login. Cookies NOT saved.")
            browser.close()
            return 2

        page.screenshot(path=str(SCREENSHOT_PATH), full_page=False)
        COOKIES_PATH.write_text(json.dumps(cookies, indent=2, ensure_ascii=False))
        print(f"Saved {len(cookies)} cookies → {COOKIES_PATH}")
        print(f"Screenshot           → {SCREENSHOT_PATH}")
        browser.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
