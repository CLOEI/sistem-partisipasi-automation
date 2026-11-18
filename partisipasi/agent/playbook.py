"""Long-term memory: one markdown playbook per platform.

After every run the interesting lessons ("Instagram reels: the Like heart sits on
the right, aria-label switches to 'Unlike'") are appended, so the next task of
the same platform starts with human knowledge instead of from scratch.  This is
the mechanism that makes the agent *adapt across runs* instead of only within
one task.

    playbooks/instagram.md
    playbooks/youtube.md
    playbooks/tiktok.md
"""

from __future__ import annotations

import time
from pathlib import Path

from ..config import ROOT
from ..llm import DeepSeek

PLAYBOOK_DIR = ROOT / "playbooks"

TEMPLATE = """# {platform} playbook

Lessons learned by the agent. Keep bullets short and actionable.

## Selectors that work
## Traps
## Proof screenshots
"""


def path_for(platform: str) -> Path:
    return PLAYBOOK_DIR / f"{platform}.md"


def load(platform: str, max_chars: int = 1800) -> str:
    path = path_for(platform)
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8")
    return text[:max_chars]


def ensure(platform: str) -> Path:
    PLAYBOOK_DIR.mkdir(parents=True, exist_ok=True)
    path = path_for(platform)
    if not path.exists():
        path.write_text(TEMPLATE.format(platform=platform.title()), encoding="utf-8")
    return path


def append_lesson(platform: str, lesson: str) -> None:
    lesson = " ".join(lesson.split()).strip()
    if not lesson:
        return
    path = ensure(platform)
    stamp = time.strftime("%Y-%m-%d")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"- ({stamp}) {lesson}\n")


def distill(platform: str, plan_summary: str, actions: list[dict], outcome: str, llm: DeepSeek) -> str:
    """Ask the model what is worth remembering, then store it."""
    if not llm.available:
        return ""
    payload = {
        "platform": platform,
        "goal": plan_summary,
        "actions": [
            {"action": a.get("action"), "detail": a.get("detail"), "ok": a.get("ok")}
            for a in actions[-12:]
        ],
        "outcome": outcome,
    }
    system = (
        "You maintain a short playbook for a browser automation agent. From this run, "
        "write at most 2 bullet points of durable, reusable knowledge (working button "
        "labels, aria states that prove success, layout traps). No fluff, no restating "
        "the obvious. Return JSON: {\"lessons\": [\"...\"]}. Empty list if nothing new."
    )
    try:
        data = llm.json(system, str(payload), max_tokens=400)
    except Exception:
        return ""
    lessons = [str(x) for x in (data.get("lessons") or []) if str(x).strip()]
    for lesson in lessons[:2]:
        append_lesson(platform, lesson)
    return "; ".join(lessons[:2])


def known_platforms() -> list[str]:
    if not PLAYBOOK_DIR.exists():
        return []
    return sorted(p.stem for p in PLAYBOOK_DIR.glob("*.md"))
