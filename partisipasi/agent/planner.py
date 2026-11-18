"""Stage 2 - understand the task (cheap, text-only, cacheable).

Turns the API payload into a plan the browser loop can follow:

    {"platform":"instagram","urls":[...],"goal":"...",
     "required_actions":["like","follow"],
     "acceptance":["like button shows Unlike / aria-pressed=true", ...],
     "cautions":["Do not unfollow afterwards"]}

Two paths:
  * `rules_plan()`  - deterministic keyword/URL inference, no API key needed
  * `llm_plan()`    - DeepSeek reads the actual copy (needed for odd wording)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..models import Platform, TaskItem, strip_tags
from ..llm import DeepSeek

ACTION_HINTS: dict[str, tuple[str, ...]] = {
    "like": ("like", "suka", "menyukai", "heart"),
    "follow": ("follow", "ikuti", "follower"),
    "subscribe": ("subscribe", "langganan", "subscriber"),
    "watch": ("view video", "help view", "tonton", "watch", "sampai habis", "watch hours"),
    "comment": ("comment", "komentar"),
    "share": ("share", "bagikan", "repost"),
}

ACCEPTANCE: dict[str, list[str]] = {
    "instagram": [
        "the like icon is active (aria-label becomes Unlike/Unlike Suka)",
        "the follow button now reads Following / Mengikuti",
    ],
    "youtube": [
        "the like button shows aria-pressed=true (thumb filled)",
        "the subscribe button reads Subscribed",
        "the video played (progress > 0)",
    ],
    "tiktok": [
        "the heart icon is filled (no longer the outline)",
        "the follow button reads Following",
    ],
    "unknown": ["the required action visibly took effect on the page"],
}


@dataclass
class TaskPlan:
    task_id: int
    name: str
    platform: str
    urls: list[str]
    goal: str
    required_actions: list[str]
    acceptance: list[str]
    cautions: list[str] = field(default_factory=list)
    proof: list[str] = field(default_factory=list)
    source: str = "rules"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "name": self.name,
            "platform": self.platform,
            "urls": self.urls,
            "goal": self.goal,
            "required_actions": self.required_actions,
            "acceptance": self.acceptance,
            "cautions": self.cautions,
            "proof": self.proof,
            "source": self.source,
        }


def normalize_urls(urls: list[str], platform: str) -> list[str]:
    """Platform quirks that reliably break automation.

    * Instagram `/reel(s)/<code>` renders a full-screen player whose controls are
      unstable; the same media is reachable at `/p/<code>/` (findings from the
      previous Selenium implementation, still true).
    * `youtu.be/<id>` redirects fine but `/shorts/<id>` does not expose the normal
      like/subscribe row, so shorten it back to the watch URL.
    """
    out: list[str] = []
    for url in urls:
        match = re.search(r"instagram\.com/(?:reel|reels|tv)/([A-Za-z0-9_-]+)", url)
        if match:
            out.append(f"https://www.instagram.com/p/{match.group(1)}/")
            continue
        match = re.search(r"youtube\.com/shorts/([A-Za-z0-9_-]+)", url)
        if match:
            out.append(f"https://www.youtube.com/watch?v={match.group(1)}")
            continue
        out.append(url)
    return list(dict.fromkeys(out))


def normalize_actions(actions: list[str], platform: str) -> list[str]:
    """Platform vocabulary: YouTube has Subscribe (not Follow); TikTok has Follow."""
    out = list(actions)
    if platform == Platform.YOUTUBE.value:
        if "follow" in out:
            out = [a for a in out if a != "follow"] + ["subscribe"]
    if platform == Platform.TIKTOK.value and "subscribe" in out:
        out = [a for a in out if a != "subscribe"]
    if platform == Platform.INSTAGRAM.value and "subscribe" in out:
        out = [a for a in out if a != "subscribe"]
    return list(dict.fromkeys(out))


def rules_plan(task: TaskItem) -> TaskPlan:
    """No-LLM baseline: infer the actions from the copy + URL."""
    text = strip_tags(task.description_html).lower()
    name = task.name.lower()
    blob = f"{name} {text}"

    actions: list[str] = []
    for action, hints in ACTION_HINTS.items():
        if any(h in blob for h in hints):
            actions.append(action)

    # "Help View Video" has no explicit verb other than view
    if "subscribe" in actions and "watch" not in actions:
        actions.append("watch")
    if not actions:
        actions = ["watch"]

    platforms = [p.value for p in task.platforms]
    platform = platforms[0] if platforms else Platform.UNKNOWN.value

    # YouTube tasks are about watch time by nature ("watch hours"), so playback is
    # always part of the acceptance even when the copy does not spell it out.
    if platform == Platform.YOUTUBE.value and "watch" not in actions:
        actions.append("watch")

    cautions = []
    if "unfollow" in text or "jangan" in text:
        cautions.append("Do NOT unfollow/unlike after completing the task (the copy forbids it).")
    if "like saja" in text or "bukti like" in text:
        cautions.append("Proof must show the like state; follow proof only if not following before.")
    if len(task.urls) > 1:
        cautions.append(f"Task contains {len(task.urls)} links - do the actions on all of them.")

    handles = _handles(text)
    goal = (
        f"On {platform}, perform {', '.join(actions)} for: {task.name}."
        + (f" Target account: {', '.join(handles)}." if handles else "")
    )

    acceptance = list(ACCEPTANCE.get(platform, ACCEPTANCE["unknown"]))
    acceptance = [a for a in acceptance if not _acceptance_irrelevant(a, actions)] or acceptance[-1:]

    actions = normalize_actions(actions, platform)

    return TaskPlan(
        task_id=task.task_id,
        name=task.name,
        platform=platform,
        urls=normalize_urls(task.urls, platform),
        goal=goal,
        required_actions=actions,
        acceptance=acceptance,
        cautions=cautions,
        proof=[f"final screenshot of {platform} with the action applied"],
        source="rules",
    )


def llm_plan(task: TaskItem, llm: DeepSeek) -> TaskPlan:
    """Let the model read the Indonesian copy and decide what "done" means."""
    base = rules_plan(task)
    payload = {
        "task_name": task.name,
        "description_text": strip_tags(task.description_html),
        "links": task.urls,
        "platform_guess": base.platform,
        "points_if_done_now": task.points_if_done_now(),
        "expired": task.is_expired,
        "detected_actions": base.required_actions,
    }
    system = (
        "You are planning a social-media engagement task. The copy is usually Indonesian. "
        "Return STRICT JSON with keys: platform (instagram|youtube|tiktok|unknown), "
        "required_actions (array from: like, follow, subscribe, watch, comment, share), "
        "goal (one sentence), acceptance (array of observable page states that prove success), "
        "cautions (array of things the copy forbids or requires), "
        "proof (array of screenshots to keep). "
        "Only include actions the copy actually asks for. Never invent actions."
    )
    try:
        data = llm.json(system, str(payload))
    except Exception:
        return base

    actions = [a for a in data.get("required_actions", []) if a in ACTION_HINTS] or base.required_actions
    platform = data.get("platform") if data.get("platform") in {p.value for p in Platform} else base.platform
    actions = normalize_actions(actions, str(platform))
    return TaskPlan(
        task_id=task.task_id,
        name=task.name,
        platform=str(platform),
        urls=normalize_urls(task.urls or base.urls, str(platform)),
        goal=str(data.get("goal") or base.goal),
        required_actions=actions,
        acceptance=[str(a) for a in (data.get("acceptance") or base.acceptance)][:6],
        cautions=[str(c) for c in (data.get("cautions") or base.cautions)][:6],
        proof=[str(p) for p in (data.get("proof") or base.proof)][:4],
        source="llm",
    )


def understand(task: TaskItem, llm: DeepSeek | None = None) -> TaskPlan:
    if llm is not None and llm.available:
        return llm_plan(task, llm)
    return rules_plan(task)


# ------------------------------------------------------------------ helpers
def _handles(text: str) -> list[str]:
    """Brand/account names mentioned in the copy.

    Only trust `@handle` and brand-like tokens (`cloudbank.id`) - a bare word after
    "akun" is usually the platform name ("akun Instagram Cloudbank.id").
    """
    found = re.findall(r"@([a-z0-9._]{3,30})", text)
    found += re.findall(r"([a-z0-9][a-z0-9_-]{2,}\.(?:id|com|co|net|io|my))", text)
    cleaned = [h for h in found if h not in {"instagram", "youtube", "tiktok", "facebook", "gmail.com"}]
    return list(dict.fromkeys(cleaned))[:3]


def _acceptance_irrelevant(criterion: str, actions: list[str]) -> bool:
    lowered = criterion.lower()
    if "follow" in lowered and "follow" not in actions:
        return True
    if "subscribe" in lowered and "subscribe" not in actions:
        return True
    if "played" in lowered and "watch" not in actions:
        return True
    return False
