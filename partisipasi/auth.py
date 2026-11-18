"""Authentication - no browser needed.

`POST /api/login` accepts `{"email": ..., "password": ...}` and returns the same
RS256 JWT the web app puts in its `access_token` cookie (found via the Scribe
API reference at /docs).  The token is valid ~1 year, so we cache it and only
talk HTTP afterwards.

`login_with_browser()` is kept as a fallback (and is still the way to seed the
persistent `./profile` with YouTube / Instagram / TikTok sessions).
"""

from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timezone

import requests

from pathlib import Path

from .config import API_BASE, BROWSER_CHANNEL, TOKEN_CACHE, WEB_BASE, profile_dir, settings


class AuthError(RuntimeError):
    pass


class ProfileLocked(AuthError):
    """Chromium allows only one process per user-data-dir."""

    def __init__(self, profile: Path, detail: str) -> None:
        self.profile = profile
        parts = [
            f"cannot open the browser profile {profile}",
            f"  {detail.splitlines()[0][:160]}",
            "  -> a browser is already using that directory. Either close it, or use the",
            "     agent's own profile (default: ./profile/<channel>) instead of your daily",
            "     Edge/Chrome profile. Your daily profile is always locked while that",
            "     browser is open - and automation should not share it anyway.",
        ]
        super().__init__(chr(10).join(parts))


# --------------------------------------------------------------------- jwt
def jwt_exp(token: str) -> int | None:
    """Read the `exp` claim without verifying the signature."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return int(json.loads(base64.urlsafe_b64decode(payload))["exp"])
    except Exception:
        return None


def token_is_fresh(token: str | None, min_days: int = 3) -> bool:
    if not token:
        return False
    exp = jwt_exp(token)
    return exp is not None and exp - time.time() > min_days * 86400


def token_expiry(token: str) -> str:
    exp = jwt_exp(token)
    if exp is None:
        return "unknown"
    return datetime.fromtimestamp(exp, tz=timezone.utc).strftime("%Y-%m-%d")


# ------------------------------------------------------------------- cache
def read_cached_token() -> str | None:
    if TOKEN_CACHE.exists():
        tok = TOKEN_CACHE.read_text(encoding="utf-8").strip()
        return tok or None
    return None


def save_token(token: str) -> None:
    TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_CACHE.write_text(token, encoding="utf-8")


# ------------------------------------------------------------- api login
def login_via_api(email: str | None = None, password: str | None = None) -> tuple[str, dict]:
    """POST /api/login -> (accessToken, user profile payload). No browser involved."""
    if email is None or password is None:
        email, password = settings.require_credentials()
    resp = requests.post(
        f"{API_BASE}/login",
        json={"email": email, "password": password},
        headers={"Accept": "application/json"},
        timeout=45,
    )
    if resp.status_code != 200:
        raise AuthError(f"login failed ({resp.status_code}): {resp.text[:200]}")
    payload = resp.json()
    data = payload.get("data") or {}
    token = data.get("accessToken") or data.get("access_token")
    if not token:
        raise AuthError(f"login response has no accessToken: {list(data)}")
    return token, data


# --------------------------------------------------------- browser login
def login_with_browser(headless: bool = True) -> str:
    """Fallback: log in through the web UI and return the API JWT.

    Also useful once in a while because it refreshes the persistent profile in
    ./profile (where the social-media sessions live).
    """
    from playwright.sync_api import sync_playwright

    email, password = settings.require_credentials()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir()),
            headless=headless,
            channel=BROWSER_CHANNEL,
            viewport={"width": 1440, "height": 900},
            locale="id-ID",
            args=STEALTH_ARGS,
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(f"{WEB_BASE}/dashboard", wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(1500)
            if "/dashboard" not in page.url:
                page.fill('input[type="email"]', email)
                page.fill('input[type="password"]', password)
                page.click('button[type="submit"]')
                page.wait_for_url("**/dashboard**", timeout=60_000)
                page.wait_for_timeout(2000)
            token = page.evaluate(
                "() => (document.cookie.match(/(?:^|; )access_token=([^;]+)/) || [])[1]"
            )
            if not token:
                raise AuthError("no access_token cookie after login")
            return token
        finally:
            ctx.close()


# ------------------------------------------------------------------- entry
def get_token(force_login: bool = False, via_browser: bool = False) -> str:
    """Return a usable API token: cache -> POST /api/login -> browser."""
    if not force_login:
        cached = read_cached_token()
        if token_is_fresh(cached):
            return cached  # type: ignore[arg-type]

    try:
        token, _ = login_via_api()
    except Exception:
        if via_browser is False and not TOKEN_CACHE.exists():
            raise
        token = login_with_browser()
    save_token(token)
    return token


STEALTH_ARGS = [
    "--disable-blink-features=AutomationControlled",  # navigator.webdriver
    "--disable-dev-shm-usage",
    "--no-first-run",
    "--no-default-browser-check",
]


class BrowserSession:
    """Persistent Chromium profile (headful by default) with the JWT injected.

    Used for the parts that genuinely need a browser: the social-media actions
    (Instagram / YouTube / TikTok) and the proof screenshots.
    """

    def __init__(
        self,
        headless: bool = False,
        channel: str | None = None,
        profile: str | Path | None = None,
    ) -> None:
        self.headless = headless
        self.channel = channel if channel is not None else BROWSER_CHANNEL
        self.profile = profile_dir(self.channel, profile)
        self._pw = None
        self.ctx = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            self.ctx = self._pw.chromium.launch_persistent_context(
                user_data_dir=str(self.profile),
                headless=self.headless,
                channel=self.channel,
                viewport={"width": 1440, "height": 900},
                locale="id-ID",
                args=STEALTH_ARGS,
            )
        except Exception as e:
            self._pw.stop()
            self._pw = None
            raise ProfileLocked(self.profile, str(e)) from None
        token = get_token()
        from urllib.parse import urlparse

        self.ctx.add_cookies(
            [
                {
                    "name": "access_token",
                    "value": token,
                    "domain": urlparse(WEB_BASE).hostname or "",
                    "path": "/",
                    "secure": True,
                    "sameSite": "Lax",
                }
            ]
        )
        return self.ctx

    def __exit__(self, *_) -> None:
        if self.ctx:
            self.ctx.close()
        if self._pw:
            self._pw.stop()
