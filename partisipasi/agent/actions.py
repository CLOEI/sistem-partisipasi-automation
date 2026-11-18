"""The only things the LLM is allowed to do.

Small, boring, auditable vocabulary.  Every action returns
`{"ok": bool, "detail": str}` so the transcript is readable and the model can
recover from a failure instead of silently looping.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Page, TimeoutError as PWTimeout

# Navigation allowlist: task links only ever point at these, plus the admin app.
ALLOWED_HOSTS = {
    "instagram.com",
    "youtube.com",
    "youtu.be",
    "m.youtube.com",
    "tiktok.com",
    "facebook.com",
    "fb.watch",
    "x.com",
    "twitter.com",
    "sistem-partisipasi.jovasoftware.id",
}

# Never click these - the task copy explicitly says "jangan unfollow".
FORBIDDEN_NAME = re.compile(
    r"\b(unfollow|unsubscribe|unlike|report|block|delete|remove|hapus|laporkan|"
    r"buy|purchase|subscribe now|bayar|checkout|donate)\b",
    re.I,
)


@dataclass
class Actuator:
    page: Page
    headful: bool = False
    screenshot_dir: Path | None = None
    log: list[dict] = field(default_factory=list)

    # ------------------------------------------------------------- helpers
    def _record(self, action: str, args: dict, ok: bool, detail: str) -> dict:
        entry = {"action": action, **args, "ok": ok, "detail": detail}
        self.log.append(entry)
        return entry

    def _host_ok(self, url: str) -> bool:
        host = (urlparse(url).netloc or "").lower().removeprefix("www.")
        return any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)

    def _ref_locator(self, ref: str):
        return self.page.locator(f'[data-spi-ref="{ref}"]')

    def _resolve(self, ref_or_name: str):
        loc = self._ref_locator(ref_or_name)
        if loc.count() > 0:
            return loc.first
        # fall back to a visible text match (the model sometimes passes a label)
        candidate = self.page.get_by_role("button", name=ref_or_name, exact=False)
        if candidate.count() > 0:
            return candidate.first
        candidate = self.page.get_by_role("link", name=ref_or_name, exact=False)
        if candidate.count() > 0:
            return candidate.first
        return None

    # ------------------------------------------------------------- actions
    def click(self, ref: str) -> dict:
        loc = self._resolve(ref)
        if loc is None:
            return self._record("click", {"ref": ref}, False, f"element '{ref}' not found")
        label = (loc.inner_text() or loc.get_attribute("aria-label") or "").strip()
        if FORBIDDEN_NAME.search(label):
            return self._record("click", {"ref": ref}, False, f"refused to click destructive button '{label}'")
        try:
            loc.scroll_into_view_if_needed(timeout=4000)
            loc.click(timeout=8000)
            self.page.wait_for_timeout(800)
            return self._record("click", {"ref": ref}, True, f"clicked '{label or ref}'")
        except PWTimeout:
            return self._record("click", {"ref": ref}, False, f"timeout clicking '{label or ref}'")
        except Exception as e:
            return self._record("click", {"ref": ref}, False, f"{type(e).__name__}: {str(e)[:120]}")

    def type_text(self, ref: str, text: str, submit: bool = False) -> dict:
        loc = self._resolve(ref)
        if loc is None:
            return self._record("type", {"ref": ref}, False, f"field '{ref}' not found")
        try:
            loc.click(timeout=5000)
            loc.fill(text, timeout=5000)
            if submit:
                loc.press("Enter")
            self.page.wait_for_timeout(400)
            return self._record("type", {"ref": ref}, True, f"typed {len(text)} chars")
        except Exception as e:
            return self._record("type", {"ref": ref}, False, f"{type(e).__name__}: {str(e)[:120]}")

    def scroll(self, direction: str = "down", amount: int = 600) -> dict:
        delta = abs(int(amount)) * (1 if str(direction).lower().startswith("d") else -1)
        self.page.mouse.wheel(0, delta)
        self.page.wait_for_timeout(600)
        return self._record("scroll", {"direction": direction, "amount": amount}, True, f"scrolled {delta}px")

    def goto(self, url: str) -> dict:
        if not self._host_ok(url):
            return self._record("goto", {"url": url}, False, "domain not in allowlist")
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
            self.page.wait_for_timeout(1500)
            return self._record("goto", {"url": url}, True, f"opened {url}")
        except Exception as e:
            return self._record("goto", {"url": url}, False, f"{type(e).__name__}: {str(e)[:120]}")

    def seek(self, position: str | int | float = "end") -> dict:
        """Jump the video timeline (<video> element).

        Needed for "watch until the end" tasks: instead of idling for 20 real
        minutes the agent moves the playhead, exactly like the manual workaround.
        """
        js = """(pos) => {
            const v = document.querySelector('video');
            if (!v || !isFinite(v.duration) || v.duration <= 0) return {ok: false, why: 'no video'};
            const target = pos === 'end' ? v.duration - 1
                         : pos === 'start' ? 0
                         : Math.min(Number(pos), v.duration - 1);
            v.currentTime = target;
            v.play?.().catch(() => {});
            return {ok: true, position: Math.round(v.currentTime), duration: Math.round(v.duration)};
        }"""
        try:
            res = self.page.evaluate(js, position)
            self.page.wait_for_timeout(1200)
            if not res.get("ok"):
                return self._record("seek", {"position": str(position)}, False, res.get("why", "failed"))
            return self._record(
                "seek", {"position": str(position)}, True,
                f"playhead {res['position']}s / {res['duration']}s",
            )
        except Exception as e:
            return self._record("seek", {"position": str(position)}, False, str(e)[:120])

    def back(self) -> dict:
        try:
            self.page.go_back(wait_until="domcontentloaded", timeout=15_000)
            self.page.wait_for_timeout(1200)
            return self._record("back", {}, True, f"went back to {self.page.url[:80]}")
        except Exception as e:
            return self._record("back", {}, False, str(e)[:120])

    def press(self, key: str = "Escape") -> dict:
        try:
            self.page.keyboard.press(key)
            self.page.wait_for_timeout(500)
            return self._record("press", {"key": key}, True, f"pressed {key}")
        except Exception as e:
            return self._record("press", {"key": key}, False, str(e)[:120])

    def wait(self, seconds: float = 2) -> dict:
        seconds = max(0.2, min(float(seconds), 15))
        self.page.wait_for_timeout(int(seconds * 1000))
        return self._record("wait", {"seconds": seconds}, True, f"waited {seconds}s")

    def screenshot(self, name: str = "step") -> dict:
        try:
            target = (self.screenshot_dir or Path(".")) / f"{name}.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(target), full_page=False)
            return self._record("screenshot", {"name": name}, True, str(target))
        except Exception as e:
            return self._record("screenshot", {"name": name}, False, str(e)[:120])

    def ask_human(self, question: str) -> dict:
        """Hand the wheel to a person (captcha, login wall, 2FA...)."""
        print(f"\n[human] {question}\n[human] finish it in the browser, then press Enter here...")
        try:
            input()
            return self._record("ask_human", {"question": question}, True, "human confirmed")
        except (EOFError, KeyboardInterrupt):
            return self._record("ask_human", {"question": question}, False, "cancelled")

    # ------------------------------------------------------------- dispatch
    def run(self, name: str, args: dict[str, Any]) -> dict:
        handlers = {
            "click": lambda: self.click(args.get("ref", "")),
            "type": lambda: self.type_text(
                args.get("ref", ""), args.get("text", ""), bool(args.get("submit"))
            ),
            "scroll": lambda: self.scroll(args.get("direction", "down"), args.get("amount", 600)),
            "goto": lambda: self.goto(args.get("url", "")),
            "press": lambda: self.press(args.get("key", "Escape")),
            "seek": lambda: self.seek(args.get("position", "end")),
            "back": lambda: self.back(),
            "wait": lambda: self.wait(args.get("seconds", 2)),
            "screenshot": lambda: self.screenshot(args.get("name", "step")),
            "ask_human": lambda: self.ask_human(args.get("question", "please help")),
        }
        if name not in handlers:
            return self._record(name, args, False, f"unknown action '{name}'")
        return handlers[name]()
