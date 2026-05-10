"""Spotify for Creators (Podcasters) automation via CloakBrowser.

Replaces the agent-browser-driven `spotify_browser.py` for this site
specifically. Spotify's reCAPTCHA blocks plain Playwright + a UA-only
stealth flag (which is all `agent-browser` provides). CloakBrowser is a
patched Chromium fork (49 source-level fingerprint patches) that
defeats reCAPTCHA v3 / Cloudflare Turnstile out of the box, with a
drop-in Playwright API.

Profile is persistent: `~/.cloak-profiles/spotify-creators/` carries the
login session across runs, so re-auth only happens when Spotify forces
it (every few weeks).

CLI:
    python3 spotify_cloak.py --test-login
    python3 spotify_cloak.py --edit-episode <EPISODE_NUM>
        [--season 1] [--cover PATH] [--title "..."]
        [--headed]   # visible browser (first login + debugging)
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from cloakbrowser import launch_persistent_context
from dotenv import load_dotenv


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_PATH = REPO_ROOT / "scripts" / "podcast_lib" / ".env"
load_dotenv(ENV_PATH, override=False)

PROFILE_DIR = Path.home() / ".cloak-profiles" / "spotify-creators"
PROFILE_DIR.mkdir(parents=True, exist_ok=True)

SPOTIFY_LOGIN_URL = "https://accounts.spotify.com/login"
DASHBOARD_URL = "https://creators.spotify.com/pod/dashboard/episodes"
EMAIL = os.environ.get("SPOTIFY_EMAIL", "")
PASSWORD = os.environ.get("SPOTIFY_PASSWORD", "")


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------

def _is_logged_in(page) -> bool:
    """We're on the creators dashboard if the URL contains creators.spotify.com
    AND the page has an episode list / 'New episode' CTA visible."""
    url = page.url
    if "creators.spotify.com" not in url:
        return False
    body = page.locator("body").inner_text(timeout=2000)
    text = (body or "").lower()
    return "new episode" in text or "your episodes" in text or "episodes" in text


def login_if_needed(page) -> None:
    """Drive the 2-step Spotify login (email → Continue → password → Log in).
    Skips if already authenticated. After success the page sits on the
    creators dashboard."""
    page.goto(DASHBOARD_URL)
    page.wait_for_timeout(3000)
    if _is_logged_in(page):
        print("[login] already authenticated")
        return

    # Spotify redirects to accounts.spotify.com/login when the dashboard
    # session is missing. Navigate explicitly in case the redirect fired
    # to a different page.
    if "accounts.spotify.com" not in page.url:
        page.goto(SPOTIFY_LOGIN_URL)
        page.wait_for_timeout(3000)

    # Step 1: email
    print("[login] filling email")
    page.locator("input#username").fill(EMAIL)
    page.locator('button[data-testid="login-button"], button:has-text("Continue")').first.click()
    page.wait_for_timeout(4000)

    # Spotify may interstitial with "Continue with password" before showing
    # the password field. Click that link if present.
    pw_link = page.locator('a:has-text("password"), button:has-text("Log in with a password")')
    if pw_link.count() > 0:
        print("[login] choosing password method")
        pw_link.first.click()
        page.wait_for_timeout(3000)

    # Step 2: password
    print("[login] filling password")
    page.locator("input#login-password, input[type='password']").first.fill(PASSWORD)
    page.locator('button[data-testid="login-button"], button:has-text("Log in")').first.click()
    page.wait_for_timeout(6000)

    # 2FA — prompt user via stdin if Spotify requires it.
    if "challenge" in page.url or page.locator('input[type="tel"], input[autocomplete="one-time-code"]').count() > 0:
        code = (
            os.environ.get("SPOTIFY_2FA_CODE")
            or input("[login] enter Spotify verification code: ").strip()
        )
        page.locator('input[type="tel"], input[autocomplete="one-time-code"]').first.fill(code)
        page.locator('button:has-text("Verify"), button:has-text("Confirm")').first.click()
        page.wait_for_timeout(6000)

    # Some accounts hit a "Trust this device?" prompt next.
    trust = page.locator('button:has-text("Trust"), button:has-text("Yes")')
    if trust.count() > 0:
        trust.first.click()
        page.wait_for_timeout(3000)

    # Force-navigate to dashboard in case the post-login redirect missed.
    if "creators.spotify.com" not in page.url:
        page.goto(DASHBOARD_URL)
        page.wait_for_timeout(4000)

    if not _is_logged_in(page):
        out = REPO_ROOT / "scripts" / "podcast_lib" / "_spotify_login_fail.html"
        out.write_text(page.content())
        page.screenshot(path=str(out.with_suffix(".png")), full_page=True)
        raise RuntimeError(
            f"login did not complete; current URL={page.url}. "
            f"Snapshot dumped to {out} and {out.with_suffix('.png')}."
        )
    print("[login] success →", page.url)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--test-login", action="store_true",
                   help="Verify login lands on the creators dashboard.")
    p.add_argument("--headed", action="store_true",
                   help="Run with a visible window (recommended for first run).")
    p.add_argument("--keep-open", action="store_true",
                   help="Don't close the browser when the script finishes — "
                        "useful for manual exploration after a successful login.")
    args = p.parse_args(argv)

    if not EMAIL or not PASSWORD:
        print("SPOTIFY_EMAIL + SPOTIFY_PASSWORD must be set in .env",
              file=sys.stderr)
        return 2

    ctx = launch_persistent_context(
        str(PROFILE_DIR),
        headless=not args.headed,
        humanize=True,
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        login_if_needed(page)
        if args.test_login:
            print("[login] OK; profile saved at", PROFILE_DIR)
        if args.keep_open:
            print("[keep-open] browser stays open. Ctrl-C when done.")
            try:
                while True:
                    time.sleep(60)
            except KeyboardInterrupt:
                pass
    finally:
        if not args.keep_open:
            ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
