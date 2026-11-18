"""Turn a live page into a compact, LLM-friendly observation.

Raw HTML is useless to a model (hundreds of KB of Next/TikTok markup); we only
report what a human would look at:

    {"url","title","login_wall","captcha","dialogs":[],"toasts":[],
     "elements":[{"ref":"e12","role":"button","name":"Follow","state":{...}}],
     "new_refs":["e12"],"scroll":{"y":0,"max":1200}}

Every interactive element gets a `data-spi-ref` attribute so the model can refer
to it by name (`click("e12")`) and we can click it again later even if the DOM
shifted.
"""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Page

MAX_ELEMENTS = 70

_COLLECTOR = r"""
(focus) => {
  const VISIBLE = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && r.bottom > -50 && r.top < innerHeight + 400;
  };
  const clean = (v) => (v || '').replace(/\s+/g, ' ').trim();
  const NAME = (el) => {
    const own = el.getAttribute('aria-label') || el.getAttribute('title');
    if (own) return clean(own).slice(0, 80);
    const child = el.querySelector('[aria-label]');
    if (child) return clean(child.getAttribute('aria-label')).slice(0, 80);
    return clean(
      (el.innerText || '').trim() || el.getAttribute('alt') ||
      el.getAttribute('placeholder') || el.getAttribute('name')
    ).slice(0, 80);
  };
  const HINT = (el) => {
    let node = el, guard = 0;
    while (node && guard++ < 6) {
      const tag = (node.tagName || '').toLowerCase();
      if (tag.includes('-')) return tag;
      if (node.id) return '#' + node.id;
      node = node.parentElement;
    }
    return '';
  };

  // Word-boundary keywords from the plan ("suka" must not match "Bisukan").
  const kw = (focus && focus.length)
    ? new RegExp('\\b(' + focus.join('|') + ')\\b', 'i')
    : null;
  const NOISE = /^(panduan|guide|beranda|home|shorts|subscription|anda|you|telusuri|search|telusuri dengan suara|putar|play|bisukan|mute|setelan|settings|layar penuh|tampilan bioskop|subtitel|putar otomatis|menu akun|notifikasi|buat|create|youtube premium|beranda youtube premium)$/i;

  const SEL = 'button, a[href], input:not([type=hidden]), textarea, select, [role=button], [role=link], [role=tab], [role=checkbox], [role=radio]';
  const scored = [];
  for (const el of document.querySelectorAll(SEL)) {
    if (!VISIBLE(el)) continue;
    if (el.disabled) continue;
    const name = NAME(el);
    if (!name && !el.getAttribute('aria-label')) continue;

    let score = 0;
    if (kw && kw.test(name)) score += 100;
    if (el.getAttribute('aria-pressed') !== null || el.getAttribute('aria-checked') !== null) score += 15;
    if (el.closest('ytd-watch-metadata, #above-the-fold, ytd-comments, article, main')) score += 30;
    if (NOISE.test(name.trim())) score -= 90;
    scored.push({el, name, score});
    if (scored.length > 400) break;
  }
  scored.sort((a, b) => b.score - a.score);

  const out = [];
  let n = 0;
  for (const {el, name} of scored) {
    if (out.length >= LIMIT) break;
    n += 1;
    const ref = 'e' + n;
    el.setAttribute('data-spi-ref', ref);
    const state = {};
    for (const attr of ['aria-pressed', 'aria-checked', 'aria-selected', 'aria-expanded', 'aria-disabled']) {
      const v = el.getAttribute(attr);
      if (v !== null) state[attr.replace('aria-', '')] = v;
    }
    if (el.tagName === 'INPUT') state.type = el.type;
    const r = el.getBoundingClientRect();
    out.push({
      ref, tag: el.tagName.toLowerCase(),
      role: el.getAttribute('role') || el.tagName.toLowerCase(),
      name, hint: HINT(el), state,
      y: Math.round(r.top + scrollY),
    });
  }
  const dialogs = Array.from(document.querySelectorAll('[role=dialog], dialog[open]'))
    .map(d => (d.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 300)).filter(Boolean);
  const toasts = Array.from(document.querySelectorAll('[role=status], [role=alert], .Toastify__toast'))
    .map(t => (t.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200)).filter(Boolean);
  const iframes = Array.from(document.querySelectorAll('iframe'))
    .map(f => f.src || '').filter(s => /captcha|challenge|recaptcha|hcaptcha/i.test(s));
  const bodyStart = (document.body.innerText || '').slice(0, 6000).toLowerCase();
  const AUTH_SELECTORS = [
    'a[href*="ServiceLogin"]', 'a[href*="accounts.google.com/SignOutOptions"]',
    'a[href*="/accounts/login"]', 'a[href="/login"]', '[data-e2e="top-login-button"]',
    'a[href*="/login/"]',
  ];
  const auth_link = AUTH_SELECTORS.some(sel => document.querySelector(sel));
  const auth_text = /sign in to (like|subscribe|comment)|log in to (like|continue)|masuk untuk (menyukai|berlangganan)|you must be logged in|harus masuk|anda telah logout|you.ve been logged out/.test(bodyStart);
  const needs_auth = auth_text || (auth_link && !document.querySelector('img[alt*="avatar" i], [aria-label*="Akun" i], [aria-label*="Account" i]'));
  const vid = document.querySelector('video');
  const video = vid ? {
    duration: Math.round(vid.duration || 0),
    position: Math.round(vid.currentTime || 0),
    paused: !!vid.paused,
    progress: vid.duration ? Math.round((vid.currentTime / vid.duration) * 100) : 0,
  } : null;

  return {
    url: location.href,
    title: document.title,
    login_wall: !!document.querySelector('input[type=password]') ||
      /log ?in|sign ?in|masuk/i.test(document.body.innerText.slice(0, 4000)) && !!document.querySelector('[name=username],[name=email]'),
    captcha: iframes.length > 0 || !!document.querySelector('#captcha-verify-container-main-page, [class*=captcha]'),
    needs_auth, video,
    dialogs, toasts,
    scroll: {y: Math.round(window.scrollY), max: Math.round(document.documentElement.scrollHeight)},
    elements: out,
  };
}
"""


class Observer:
    """Collects observations and tracks which element refs are new since last time."""

    def __init__(self, page: Page, limit: int = MAX_ELEMENTS) -> None:
        self.page = page
        self.limit = limit
        self.focus: list[str] = []
        self._seen: set[str] = set()

    def observe(self, focus: list[str] | None = None) -> dict[str, Any]:
        if focus is not None:
            self.focus = focus
        try:
            data = self.page.evaluate(
                _COLLECTOR.replace("LIMIT", str(self.limit)), self.focus or []
            )
        except Exception as e:  # page navigating / detached frame
            return {"error": str(e)[:200], "elements": [], "url": self.page.url}

        refs = {f"{e['name']}|{e['tag']}" for e in data.get("elements", [])}
        data["new_refs"] = sorted(refs - self._seen)
        self._seen |= refs
        data["error_toasts"] = [t for t in data.get("toasts", []) if _looks_like_error(t)]
        return data

    # ------------------------------------------------------------- helpers
    def find(self, ref_or_name: str) -> dict | None:
        """Resolve a ref ('e12') or a visible name ('Follow') to an element."""
        try:
            data = self.page.evaluate(
                _COLLECTOR.replace("LIMIT", str(self.limit)), self.focus or []
            )
        except Exception:
            return None
        elements = data.get("elements", [])
        needle = ref_or_name.strip().lower()
        for el in elements:
            if el["ref"] == ref_or_name:
                return el
        for el in elements:
            if el["name"].strip().lower() == needle:
                return el
        for el in elements:
            if needle and needle in el["name"].strip().lower():
                return el
        return None

    def has_button(self, *names: str) -> bool:
        try:
            data = self.page.evaluate(
                _COLLECTOR.replace("LIMIT", str(self.limit)), self.focus or []
            )
        except Exception:
            return False
        lowered = [n.lower() for n in names]
        return any(el["name"].strip().lower() in lowered for el in data.get("elements", []))

    def state_of(self, name: str, keys: tuple[str, ...] = ("pressed", "checked", "selected")) -> dict:
        el = self.find(name)
        if not el:
            return {}
        return {k: v for k, v in el.get("state", {}).items() if k in keys}


def _looks_like_error(text: str) -> bool:
    lowered = text.lower()
    return any(
        w in lowered
        for w in ("error", "failed", "gagal", "tidak", "not allowed", "try again", "coba lagi", "blocked")
    )


def summarize(obs: dict[str, Any], max_elements: int = 22) -> dict[str, Any]:
    """Compact form that goes into the prompt (keeps token usage predictable)."""
    elements = obs.get("elements", [])[:max_elements]
    return {
        "url": obs.get("url"),
        "title": obs.get("title"),
        "login_wall": obs.get("login_wall"),
        "needs_auth": obs.get("needs_auth"),
        "captcha": obs.get("captcha"),
        "video": obs.get("video"),
        "dialogs": obs.get("dialogs", [])[:2],
        "toasts": obs.get("toasts", [])[:3],
        "error_toasts": obs.get("error_toasts", [])[:3],
        "scroll": obs.get("scroll"),
        "new_elements": obs.get("new_refs", [])[:10],
        "elements": [
            {k: v for k, v in e.items() if k in ("ref", "name", "hint", "role", "state") and v}
            for e in elements
        ],
    }
