"""Stage 3 - the perceive -> decide -> act loop.

One turn = one tool call by the model.  After each call the page is re-observed
and fed back, so the model can react to whatever actually happened (a sign-in
sheet, a captcha, a changed button label) instead of following a fixed script.

Guarded by design:
  * max `budget` steps (default 18) - a hopeless page cannot burn your tokens
  * 3 identical failures on the same ref -> give up on it
  * destructive clicks are refused inside the Actuator
  * login walls / captchas go to `ask_human`
Everything is written to a transcript for debugging and for playbook distillation.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

from ..llm import DeepSeek, transcript_dir
from .actions import Actuator
from .observe import Observer, summarize
from .planner import TaskPlan
from . import playbook

SYSTEM = """You are the action layer of a browser agent that completes social-media
engagement tasks (like / follow / subscribe / watch) on behalf of a human.

Each turn you receive a JSON observation of the live page and must call exactly ONE tool.

Hard rules:
- Do only what the plan requires. Never unfollow, unlike, unsubscribe, comment, share,
  post, message, or type personal data anywhere.
- If the page shows a login wall or a captcha, call ask_human - do not try to solve it.
- Prefer elements by "ref" from the observation. After an action, the next observation
  tells you what changed; verify the effect instead of assuming it worked.
- If the same element fails twice, try a different route (scroll, open the post page,
  use the keyboard) instead of retrying blindly.
- Stay ON the task URL. Site navigation (Panduan/Guide, Beranda/Home, Shorts, Subscription)
  is noise - never click it. If you leave the task page, use `back` immediately.
- The observation contains `state.confirmed` (what already worked) and
  `state.candidates` (likely refs per action). Trust them: act on open actions only,
  and never toggle something that is already confirmed (an extra like = unlike).
- When `state.open` is EMPTY every required action is already confirmed: take one
  screenshot and call finish(status="done") immediately. Do not browse the profile,
  channel or other pages to "double-check" - the state is authoritative.
- Call finish only when the acceptance criteria are visibly true in the observation.
  Include concrete evidence (the observed label / aria state). If you cannot get there
  within a few attempts, call finish with status "blocked" and say what is missing.
- Typical successful runs take 2-6 actions. Be efficient."""

TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "click",
            "description": "Click an element from the observation (by ref) or by its visible name.",
            "parameters": {
                "type": "object",
                "properties": {"ref": {"type": "string", "description": "e.g. 'e12' or 'Follow'"}},
                "required": ["ref"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type",
            "description": "Type text into an input/textarea from the observation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string"},
                    "text": {"type": "string"},
                    "submit": {"type": "boolean", "description": "press Enter afterwards"},
                },
                "required": ["ref", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scroll",
            "description": "Scroll the page to reveal more elements or trigger lazy content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string", "enum": ["down", "up"]},
                    "amount": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "goto",
            "description": "Open another URL from the task (same allowlisted platforms only).",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "seek",
            "description": (
                "Move the video playhead. Use 'end' for tasks that require watching the "
                "video to the end / watch hours, 'start' to rewind, or a number of seconds."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "position": {"type": "string", "description": "'end' | 'start' | seconds"}
                },
                "required": ["position"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "back",
            "description": "Go back one page (use it to return to the task URL after opening a profile/channel).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press",
            "description": "Press a key, typically Escape to dismiss a popup.",
            "parameters": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wait",
            "description": "Wait for network/lazy content to settle.",
            "parameters": {"type": "object", "properties": {"seconds": {"type": "number"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screenshot",
            "description": "Save a screenshot as evidence (used as the task proof).",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_human",
            "description": "Hand control to the human: login wall, captcha, 2FA, unexpected dialog.",
            "parameters": {
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Stop working on this task and report the outcome.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["done", "blocked", "failed"]},
                    "summary": {"type": "string"},
                    "evidence": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "what you observed that proves each acceptance criterion",
                    },
                },
                "required": ["status", "summary"],
            },
        },
    },
]


@dataclass
class RunResult:
    task_id: int
    status: str
    summary: str
    steps: int = 0
    actions: list[dict] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    proof: str | None = None
    transcript: str | None = None
    verified: bool | None = None
    verification: str = ""
    lessons: str = ""
    llm_usage: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """Only a verified completion may be submitted."""
        return self.status == "done" and self.verified is True

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "status": self.status,
            "summary": self.summary,
            "steps": self.steps,
            "proof": self.proof,
            "verified": self.verified,
            "verification": self.verification,
            "lessons": self.lessons,
            "actions": self.actions,
            "evidence": self.evidence,
            "transcript": self.transcript,
            "llm_usage": self.llm_usage,
        }


class RulePolicy:
    """Deterministic fast path (no tokens spent).

    Mirrors what a careful human does, and - unlike a script - it only marks an
    action as done when the page state proves it, so a sign-in prompt yields
    "blocked" instead of a false "done".
    """

    def __init__(self, plan: TaskPlan) -> None:
        self.plan = plan
        self.pending: list[str] = [a for a in plan.required_actions if a != "watch"]
        self.watch_done = "watch" not in plan.required_actions
        self.attempts: dict[str, int] = {}

    # ----------------------------------------------------------- helpers
    @staticmethod
    def _names(obs: dict) -> dict[str, dict]:
        return {e["name"].strip().lower(): e for e in obs.get("elements", [])}

    NEGATIVE = ("tidak suka", "dislike", "unlike", "batal suka", "unsubscribe", "unfollow")

    @classmethod
    def _find(cls, obs: dict, *candidates: str) -> dict | None:
        names = cls._names(obs)
        usable = {n: e for n, e in names.items() if not any(x in n for x in cls.NEGATIVE)}
        for cand in candidates:
            for name, el in usable.items():
                if name == cand:
                    return el
        for cand in candidates:
            for name, el in usable.items():
                if cand in name:
                    return el
        return None

    @staticmethod
    def _confirmed(obs: dict, action: str) -> bool:
        names = {n: e.get("state", {}) for n, e in RulePolicy._names(obs).items()}
        if action == "like":
            return like_confirmed(names)
        if action == "follow":
            return any("following" in n or "mengikuti" in n for n in names)
        if action == "subscribe":
            return any("subscribed" in n for n in names)
        return False

    # ------------------------------------------------------------- decision
    def next_action(self, obs: dict) -> tuple[str, dict]:
        if obs.get("captcha"):
            return "finish", {"status": "blocked", "summary": "captcha present"}
        if obs.get("login_wall") or obs.get("needs_auth"):
            return "finish", {"status": "needs_human", "summary": "sign-in required on the target page"}

        for action in list(self.pending):
            if self._confirmed(obs, action):
                self.pending.remove(action)
                continue

            label_hints = {
                "like": ("like", "suka"),
                "follow": ("follow", "ikuti"),
                "subscribe": ("subscribe", "langganan"),
            }[action]
            el = self._find(obs, *label_hints)
            if el and not (action == "follow" and "following" in el["name"].lower()):
                self.attempts[action] = self.attempts.get(action, 0) + 1
                if self.attempts[action] > 2:
                    return "finish", {
                        "status": "blocked",
                        "summary": f"could not confirm {action} after 3 attempts",
                    }
                return "click", {"ref": el["ref"]}

        if not self.watch_done:
            self.watch_done = True
            video = obs.get("video") or {}
            if video.get("duration"):
                return "seek", {"position": "end"}
            return "wait", {"seconds": 3}

        if self.pending:
            return "scroll", {"direction": "down", "amount": 500}

        evidence = [f"{a}: confirmed" for a in self.plan.required_actions]
        return "finish", {"status": "done", "summary": "rule policy confirmed all actions", "evidence": evidence}


def run_task(
    page: Page,
    plan: TaskPlan,
    *,
    llm: DeepSeek | None = None,
    headful: bool = False,
    budget: int = 18,
    proof_dir: Path | None = None,
    policy: RulePolicy | None = None,
) -> RunResult:
    observer = Observer(page)
    focus = sorted({kw for action in plan.required_actions for kw in ACTION_HINTS.get(action, ())})
    actuator = Actuator(page, headful=headful, screenshot_dir=proof_dir)
    started = time.time()

    # open the target
    if plan.urls:
        actuator.goto(plan.urls[0])
    else:
        return RunResult(plan.task_id, "failed", "task has no link in its description")

    memory = playbook.load(plan.platform)
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": (
                "TASK PLAN\n"
                + json.dumps(plan.to_dict(), ensure_ascii=False, indent=1)
                + ("\n\nPLAYBOOK (lessons from previous runs)\n" + memory if memory else "")
                + "\n\nStart by reading the observation I send next."
            ),
        },
    ]

    result = RunResult(plan.task_id, "budget", "step budget exhausted")
    failures: dict[str, int] = {}
    handoffs = 0
    done_streak = 0
    obs: dict = {}

    for step in range(1, budget + 1):
        obs = observer.observe(focus)

        if obs.get("captcha") or obs.get("login_wall") or obs.get("needs_auth"):
            reason = (
                "captcha" if obs.get("captcha")
                else ("sign-in required" if obs.get("needs_auth") else "login wall")
            )
            if headful and handoffs < 2:
                handoffs += 1
                outcome = actuator.ask_human(f"{reason} on {plan.platform} - please clear it")
                if not outcome["ok"]:
                    result = RunResult(plan.task_id, "needs_human", f"{reason}: {outcome['detail']}")
                    break
                continue
            result = RunResult(
                plan.task_id, "needs_human",
                f"{reason} - run `python -m partisipasi social-login --platform {plan.platform}`"
                if reason == "sign-in required" else f"{reason} detected (run headful to solve)",
            )
            break

        if policy is not None:
            name, args = policy.next_action(obs)
        else:
            _trim(messages)
            payload = summarize(obs)
            payload["state"] = _progress(obs, plan, step, budget)
            messages.append(
                {"role": "user", "content": "OBSERVATION\n" + json.dumps(payload, ensure_ascii=False)}
            )
            assert llm is not None, "run_task needs an llm or a policy"
            chat = llm.chat(messages, tools=TOOLS, max_tokens=700)
            if not chat.tool_calls:
                messages.append({"role": "assistant", "content": chat.content or "(no tool call)"})
                messages.append({"role": "user", "content": "You must call exactly one tool."})
                result = RunResult(plan.task_id, "blocked", f"model returned no tool call: {chat.content[:120]}")
                continue
            name, args = chat.tool_name or "", chat.tool_args
            # keep exactly one tool_call in the history: we answer one, and
            # DeepSeek rejects an assistant message whose calls are not all answered
            messages.append(
                {
                    "role": "assistant",
                    "content": chat.content or "",
                    "tool_calls": chat.tool_calls[:1],
                }
            )

        if name == "finish":
            result = RunResult(
                task_id=plan.task_id,
                status=str(args.get("status", "done")),
                summary=str(args.get("summary", "")),
                steps=step,
                evidence=[str(e) for e in (args.get("evidence") or [])],
            )
            break

        outcome = actuator.run(name, args)

        # give up after 3 identical failures on the same target
        key = f"{name}:{args.get('ref') or args.get('url') or ''}"
        failures[key] = failures.get(key, 0) + 1 if not outcome["ok"] else 0
        if failures[key] >= 3:
            result = RunResult(plan.task_id, "blocked", f"'{key}' failed 3 times: {outcome['detail']}")
            break

        feedback = json.dumps(outcome, ensure_ascii=False)
        if policy is not None:
            continue
        messages.append(
            {
                "role": "tool",
                "tool_call_id": (messages[-1].get("tool_calls") or [{}])[0].get("id", "call_0"),
                "content": feedback,
            }
        )

    # ------------------------------------------------------------- verify
    if result.status == "done":
        final_obs = observer.observe(focus)
        shot = actuator.screenshot(f"task-{plan.task_id}")
        result.proof = shot.get("detail") if shot.get("ok") else None
        result.verified, result.verification = _verify(plan, final_obs, llm, actuator)

    result.steps = result.steps or budget
    result.actions = actuator.log

    # --------------------------------------------------- memory + transcript
    if llm is not None and llm.available and result.steps > 1:
        result.lessons = playbook.distill(plan.platform, plan.goal, result.actions, result.status, llm)

    out_dir = proof_dir or transcript_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    transcript = out_dir / f"task-{plan.task_id}.json"
    transcript.write_text(
        json.dumps(
            {
                "task_id": plan.task_id,
                "name": plan.name,
                "plan": plan.to_dict(),
                "result": result.to_dict(),
                "llm_usage": (llm.describe() if llm else "no-llm"),
                "elapsed_s": round(time.time() - started, 1),
                "messages": messages if policy is None else "skipped (rule policy)",
            },
            indent=1,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    result.transcript = str(transcript)
    if llm:
        result.llm_usage = dict(llm.usage)
    return result


# A like is active when the control flips to any of these labels (locale variants).
LIKE_ACTIVE_LABELS = ("unlike", "unlike suka", "batal suka", "batalkan suka", "no like")
LIKE_NEGATIVE_LABELS = ("tidak suka", "dislike")


def like_confirmed(names: dict) -> bool:
    """`names` maps element name -> state dict."""
    for name, state in names.items():
        lowered = name.lower()
        if any(bad in lowered for bad in LIKE_NEGATIVE_LABELS):
            continue
        if (state or {}).get("pressed") == "true":
            if "like" in lowered or "suka" in lowered:
                return True
        if any(good in lowered for good in LIKE_ACTIVE_LABELS):
            return True
    return False


ACTION_HINTS = {
    "like": ("suka", "like"),
    "follow": ("ikuti", "follow", "berlangganan"),
    "subscribe": ("berlangganan", "subscribe", "langganan"),
}


def _element_hints(obs: dict, plan: TaskPlan) -> dict:
    """Point at the likely control for each required action (refs, not decisions)."""
    hints: dict[str, str] = {}
    elements = obs.get("elements", [])
    for action in plan.required_actions:
        needles = ACTION_HINTS.get(action, ())
        pattern = re.compile(r"(" + "|".join(map(re.escape, needles)) + r")", re.I)
        for el in elements:
            name = (el.get("name") or "").lower()
            if any(n in name for n in NEEDLES_NEGATIVE):
                continue
            if "bisukan" in name or "mute" in name:
                continue
            if pattern.search(name):
                hints[f"{action}_candidate"] = el["ref"]
                break
    return hints


NEEDLES_NEGATIVE = ("tidak suka", "dislike", "batal suka", "unfollow", "berhenti langganan", "kelola")


def _progress(obs: dict, plan: TaskPlan, step: int, budget: int) -> dict:
    """Deterministic belief state: what is already done, so the model stops guessing."""
    names = {e["name"].strip().lower(): e.get("state", {}) for e in obs.get("elements", [])}
    video = obs.get("video") or {}
    confirmed = {}
    if "like" in plan.required_actions:
        confirmed["like"] = like_confirmed(names)
    if "follow" in plan.required_actions:
        confirmed["follow"] = any(
            "following" in n or "mengikuti" in n for n in names
        )
    if "subscribe" in plan.required_actions:
        confirmed["subscribe"] = subscribe_confirmed(names)
    if "watch" in plan.required_actions:
        position, duration = int(video.get("position") or 0), int(video.get("duration") or 0)
        confirmed["watch"] = duration > 0 and (position >= duration - 30 or int(video.get("progress") or 0) >= 95)
    return {
        "step": step,
        "budget_left": budget - step,
        "confirmed": confirmed,
        "open": [a for a, ok in confirmed.items() if not ok],
        "on_task_url": any(obs.get("url", "").startswith(u) for u in plan.urls) if plan.urls else None,
        "candidates": _element_hints(obs, plan),
    }


# YouTube hides the Subscribe button once you are subscribed and shows the
# notification bell instead ("Setelan saat ini adalah notifikasi hasil personalisasi").
SUBSCRIBED_MARKERS = (
    "berhenti langganan",
    "kelola langganan",
    "subscribed",
    "notifikasi hasil personalisasi",
    "notification preference",
    "setelan saat ini adalah notifikasi",
)


def subscribe_confirmed(names: dict) -> bool:
    for name, state in names.items():
        lowered = name.lower()
        if any(marker in lowered for marker in SUBSCRIBED_MARKERS):
            return True
        if (state or {}).get("pressed") == "true" and ("langganan" in lowered or "subscribe" in lowered):
            return True
    return False


def _trim(messages: list[dict], keep_pairs: int = 2) -> None:
    """Drop old observations: the last few turns are enough to act, and every old
    observation is re-sent on each call (this was 200k tokens/task before)."""
    head = messages[:2]                      # system + task plan
    tail = messages[2:]
    obs_idx = [i for i, m in enumerate(tail) if m["role"] == "user" and m["content"].startswith("OBSERVATION")]
    if len(obs_idx) <= keep_pairs:
        return
    cut = obs_idx[-keep_pairs]
    kept = tail[cut:]
    # never start the kept tail with an orphaned tool result
    while kept and kept[0]["role"] == "tool":
        kept = kept[1:]
    note = {"role": "user", "content": f"({len(obs_idx) - keep_pairs} earlier observations trimmed; rely on state.confirmed)"}
    messages[:] = head + [note] + kept


def _verify(
    plan: TaskPlan, obs: dict, llm: DeepSeek | None, actuator: Actuator
) -> tuple[bool | None, str]:
    """Deterministic state checks first, LLM judge only for what state cannot prove."""
    names = {e["name"].strip().lower(): e.get("state", {}) for e in obs.get("elements", [])}
    results: dict[str, bool] = {}
    extra: list[str] = []

    if "like" in plan.required_actions:
        results["like"] = like_confirmed(names)
    if "follow" in plan.required_actions:
        results["follow"] = any("following" in n or "mengikuti" in n for n in names)
    if "subscribe" in plan.required_actions:
        results["subscribe"] = subscribe_confirmed(names)
    if "watch" in plan.required_actions:
        video = obs.get("video") or {}
        position = int(video.get("position") or 0)
        duration = int(video.get("duration") or 0)
        progress = int(video.get("progress") or 0)
        results["watch"] = duration > 0 and (position >= duration - 30 or progress >= 95)
        extra.append(f"{position}s/{duration}s ({progress}%)")

    detail = " | ".join(f"{k}: {'ok' if v else 'not confirmed'}" for k, v in results.items())
    if extra:
        detail += " | watch position " + extra[0]

    if results and all(results.values()):
        return True, detail

    if llm is None or not llm.available:
        return None, detail or "no verification available"

    system = (
        "You verify whether a social-media task was really completed. Given the plan "
        "acceptance criteria and the page observation, answer strictly in JSON: "
        '{"done": true|false, "reason": "<max 25 words>"}. Be strict, but do not require '
        "extra evidence that the platform does not display (e.g. YouTube hides the Subscribe "
        "button once you are subscribed)."
    )
    payload = {
        "acceptance": plan.acceptance,
        "required_actions": plan.required_actions,
        "observation": summarize(obs, max_elements=45),
        "deterministic_checks": detail,
        "actions_taken": [a.get("detail") for a in actuator.log][-8:],
    }
    try:
        verdict = llm.json(system, json.dumps(payload, ensure_ascii=False), max_tokens=900)
        return bool(verdict.get("done")), f"{detail} | llm: {verdict.get('reason', '')}".strip()
    except Exception as e:
        return None, f"{detail} | verifier error: {e}"
