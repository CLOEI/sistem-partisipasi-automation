"""Human login into the social platforms (persistent profile).

Two jobs:

* `ensure_logins()` - open a headful browser, and for every platform that is not
  signed in yet, wait until the *session cookie actually appears*.  No "press
  Enter when you're done" guessing: the tool watches the cookie jar and moves on
  by itself the moment you finish logging in.
* `session_status()` - read the cookie database directly (no browser at all), so
  "am I logged in?" can be answered instantly, even while a profile is locked.
"""

from __future__ import annotations

import pathlib
import shutil
import sqlite3
import tempfile
import time
from typing import Callable

from ..auth import BrowserSession
from ..config import profile_dir
from .observe import Observer

HOME = {
    "instagram": "https://www.instagram.com/",
    "youtube": "https://www.youtube.com/",
    "tiktok": "https://www.tiktok.com/",
}

# Cookies that only exist after a real login: (host suffixes, cookie names).
SESSION_PROBES: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {
    "youtube": (
        ("youtube.com", "google.com"),
        frozenset(
            {"SID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID",
             "__Secure-1PSIDTS", "__Secure-3PSIDTS"}
        ),
    ),
    "instagram": (("instagram.com",), frozenset({"sessionid", "sessionid_ss", "ds_user_id"})),
    "tiktok": (("tiktok.com",), frozenset({"sessionid", "sessionid_ss", "sid_tt", "uid_tt"})),
}


# --------------------------------------------------------------- cookie check
def _has_session(cookies: list[dict], platform: str) -> bool:
    hosts, names = SESSION_PROBES[platform]
    for c in cookies:
        domain = (c.get("domain") or "").lstrip(".").lower()
        if any(domain == h or domain.endswith("." + h) for h in hosts) and c.get("name") in names:
            return True
    return False


def logged_in_platforms(ctx, platforms: list[str]) -> dict[str, bool]:
    cookies = ctx.cookies()
    return {p: _has_session(cookies, p) for p in platforms}


def session_status(profile: str | None = None) -> dict[str, object]:
    """Read the profile's cookie DB (no browser) and report who is signed in."""
    base = pathlib.Path(profile) if profile else profile_dir()
    db = base / "Default" / "Network" / "Cookies"
    result: dict[str, object] = {"profile": str(base), "cookies_db": db.exists()}
    if not db.exists():
        result["error"] = "no cookie database yet (the browser never ran here)"
        return result

    tmp = pathlib.Path(tempfile.mkdtemp()) / "Cookies"
    try:
        shutil.copy2(db, tmp)  # a running browser holds the file; a copy still works
    except OSError as e:
        result["error"] = f"cookie db is locked ({type(e).__name__}) - is that browser open?"
        return result

    try:
        con = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        rows = con.execute("select host_key, name from cookies").fetchall()
        con.close()
    except sqlite3.Error as e:
        result["error"] = f"could not read cookies: {e}"
        return result

    status: dict[str, str] = {}
    for platform, (hosts, auth_names) in SESSION_PROBES.items():
        found = {
            name
            for host, name in rows
            if any(host.lstrip(".").endswith(h) for h in hosts) and name in auth_names
        }
        status[platform] = "signed in" if found else "not signed in"
    result["platforms"] = status
    result["cookie_count"] = len(rows)
    return result


# ------------------------------------------------------------------ login flow
def ensure_logins(
    platforms: list[str] | None = None,
    *,
    channel: str | None = None,
    profile: str | None = None,
    timeout: int = 300,
    on_progress: Callable[[str], None] = print,
    page_hook: Callable[[object], None] | None = None,
) -> dict[str, object]:
    """Open the browser and log into every platform that is not signed in yet.

    Returns {"status": {platform: bool}, "browser": fingerprint-or-None}.
    """
    platforms = platforms or list(HOME)
    unknown = [p for p in platforms if p not in HOME]
    if unknown:
        raise ValueError(f"unknown platform(s): {unknown}; pick from {list(HOME)}")

    result: dict[str, object] = {"status": {}}
    with BrowserSession(headless=False, channel=channel, profile=profile) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        page.goto(HOME["youtube"], wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(1500)
        result["browser"] = fingerprint_of(page)

        state = logged_in_platforms(ctx, platforms)
        for platform in platforms:
            if state.get(platform):
                on_progress(f"[{platform}] already signed in - nothing to do")
                result["status"][platform] = True
                continue

            page.goto(HOME[platform], wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(1500)
            if page_hook:
                page_hook(page)

            on_progress(
                f"[{platform}] NOT signed in -> log in in the browser window now "
                f"(waiting up to {timeout}s, Ctrl+C to skip)"
            )
            ok = _wait_for_login(ctx, platform, timeout, on_progress)
            result["status"][platform] = ok
            on_progress(f"[{platform}] {'signed in' if ok else 'skipped / timed out'}")
    return result


def _wait_for_login(ctx, platform: str, timeout: int, on_progress) -> bool:
    """Poll the cookie jar: the login is detected, not confirmed by hand."""
    deadline = time.time() + timeout
    last_note = 0.0
    while time.time() < deadline:
        time.sleep(2)
        try:
            if _has_session(ctx.cookies(), platform):
                return True
        except Exception:
            return False  # window closed / context gone
        remaining = int(deadline - time.time())
        if remaining and time.time() - last_note >= 30:
            last_note = time.time()
            on_progress(f"    ... still waiting for the {platform} session ({remaining}s left)")
    return False


def open_login(
    platforms: list[str], channel: str | None = None, profile: str | None = None
) -> dict[str, bool]:
    """CLI entry for `social-login`."""
    result = ensure_logins(platforms, channel=channel, profile=profile)
    return dict(result["status"])  # type: ignore[arg-type]


# ------------------------------------------------------------------ fingerprint
FINGERPRINT_JS = """() => ({
    ua: navigator.userAgent,
    webdriver: navigator.webdriver,
    plugins: navigator.plugins.length,
    brands: navigator.userAgentData ? navigator.userAgentData.brands.map(b => b.brand + ' ' + b.version) : null,
    languages: navigator.languages,
    headless_token: /HeadlessChrome/.test(navigator.userAgent),
})"""


def fingerprint_of(page) -> dict:
    data = page.evaluate(FINGERPRINT_JS)
    obs = Observer(page).observe()
    data["needs_auth"] = bool(obs.get("needs_auth") or obs.get("login_wall"))
    return data


def fingerprint(
    channel: str | None = None, profile: str | None = None, url: str = "https://www.youtube.com/"
) -> dict:
    """What the target site sees, in a throw-away browser session."""
    with BrowserSession(headless=False, channel=channel, profile=profile) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(2000)
        data = fingerprint_of(page)
        data["logged_in"] = not data.pop("needs_auth")
        return data
