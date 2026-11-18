"""Paths, URLs and credential loading."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts"
PROFILE_ROOT = ROOT / "profile"     # one profile per browser channel, see profile_dir()

# Bundled Playwright Chromium reports `brands: [Chromium, Not/A)Brand]` and
# `HeadlessChrome/...` when headless - both are textbook bot tells.  A real
# installed browser (Edge/Chrome) presents a coherent fingerprint instead.
BROWSER_CHANNEL = os.getenv("BROWSER_CHANNEL", "msedge").strip() or None

# Optional escape hatch: point the agent at any Chromium user-data-dir you like.
# Note that a profile can only be opened by ONE browser process at a time, so this
# cannot be your daily Edge/Chrome profile while that browser is running.
PROFILE_DIR_ENV = os.getenv("PROFILE_DIR", "").strip()
TOKEN_CACHE = ARTIFACTS / ".token"  # cached JWT for the admin API
PROOFS = ARTIFACTS / "proofs"       # proof screenshots produced by the action layer

WEB_BASE = "https://admin.sistem-partisipasi.jovasoftware.id"
API_BASE = "https://api.sistem-partisipasi.jovasoftware.id/api"

load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    email: str
    password: str

    def require_credentials(self) -> tuple[str, str]:
        if not self.email or not self.password:
            raise SystemExit(
                "Missing credentials. Copy .env.example to .env and set EMAIL / PASSWORD."
            )
        return self.email, self.password


settings = Settings(
    email=os.getenv("EMAIL", "").strip(),
    password=os.getenv("PASSWORD", "").strip(),
)

def profile_dir(channel: str | None = None, override: str | Path | None = None) -> Path:
    """Persistent profile dir: explicit override > $PROFILE_DIR > per-channel default."""
    explicit = override or PROFILE_DIR_ENV
    if explicit:
        path = Path(explicit).expanduser()
    else:
        channel = channel if channel is not None else BROWSER_CHANNEL
        path = PROFILE_ROOT / (channel or "chromium")
    path.mkdir(parents=True, exist_ok=True)
    return path


for d in (ARTIFACTS, PROFILE_ROOT):
    d.mkdir(parents=True, exist_ok=True)
