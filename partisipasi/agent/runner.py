"""Stage 5 - batch runner: fetch -> understand -> act -> verify -> submit.

Deterministic orchestration around the LLM:

    pending tasks (API)
      -> sort: open tasks worth points first, then expired by money already lost
      -> per task: understand() -> run_task() -> submit (only if verified)
      -> run log in artifacts/runs/<stamp>/summary.json

Submission never happens for a task the agent could not verify.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..api import PartisipasiAPI
from ..config import ARTIFACTS
from ..auth import BrowserSession
from ..llm import DeepSeek
from ..models import TaskItem
from .loop import RunResult, RulePolicy, run_task
from .planner import TaskPlan, understand


@dataclass
class BatchReport:
    started: str
    finished: str | None = None
    stopped_early: bool = False
    results: list[RunResult] = field(default_factory=list)
    run_dir: str = ""

    def to_dict(self) -> dict:
        return {
            "started": self.started,
            "finished": self.finished,
            "run_dir": self.run_dir,
            "stopped_early": self.stopped_early,
            "summary": {
                "total": len(self.results),
                "done": sum(1 for r in self.results if r.status == "done"),
                "verified": sum(1 for r in self.results if r.ok),
                "needs_human": sum(1 for r in self.results if r.status == "needs_human"),
                "blocked": sum(1 for r in self.results if r.status == "blocked"),
                "failed": sum(1 for r in self.results if r.status == "failed"),
            },
            "tasks": [r.to_dict() for r in self.results],
        }


def prioritise(tasks: Iterable[TaskItem], penalty_by_task: dict[int, int]) -> list[TaskItem]:
    """Open tasks (max points still available) first, then the costliest expired ones."""
    tasks = list(tasks)
    opening = sorted(
        [t for t in tasks if t.is_open],
        key=lambda t: (t.points_if_done_now() or 0, t.hours_left() or 0),
        reverse=True,
    )
    expired = sorted(
        [t for t in tasks if t.is_expired],
        key=lambda t: penalty_by_task.get(t.task_id, 0),
        reverse=True,
    )
    upcoming = [t for t in tasks if not t.is_open and not t.is_expired]
    return opening + expired + upcoming


def run_batch(
    *,
    limit: int | None = 1,
    stop_after: int = 5,
    task_ids: list[int] | None = None,
    headful: bool = False,
    channel: str | None = None,
    profile: str | None = None,
    budget: int = 18,
    submit: bool = False,
    llm: DeepSeek | None = None,
    no_llm: bool = False,
    on_progress: Callable[[str], None] = print,
) -> BatchReport:
    api = PartisipasiAPI()
    ledger = api.ledger()
    penalty_by_task = ledger.penalty_by_task()

    pending = api.pending_tasks()
    if task_ids:
        wanted = set(task_ids)
        selected = [t for t in pending if t.task_id in wanted]
        missing = wanted - {t.task_id for t in selected}
        if missing:
            on_progress(f"! task(s) not pending: {sorted(missing)}")
    else:
        ordered = prioritise(pending, penalty_by_task)
        selected = ordered if limit in (None, 0) else ordered[:limit]

    report = BatchReport(started=time.strftime("%Y-%m-%dT%H:%M:%S"))

    # the browser must come up first: a locked profile should fail before we
    # create an (empty) run directory
    with BrowserSession(headless=not headful, channel=channel, profile=profile) as ctx:
        run_dir = ARTIFACTS / "runs" / time.strftime("%Y%m%d-%H%M%S")
        run_dir.mkdir(parents=True, exist_ok=True)
        report.run_dir = str(run_dir)
        on_progress(f"run dir: {run_dir}")
        on_progress(f"tasks: {[t.task_id for t in selected]}")

        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        streak = 0
        for index, task in enumerate(selected, 1):
            plan: TaskPlan = understand(task, None if no_llm else llm)
            on_progress(
                f"\n>> task {task.task_id} [{plan.platform}] {task.name[:44]} | "
                f"actions={plan.required_actions} source={plan.source}"
            )

            policy = RulePolicy(plan) if (no_llm or llm is None or not llm.available) else None
            result = run_task(
                page,
                plan,
                llm=llm,
                headful=headful,
                budget=budget,
                proof_dir=run_dir,
                policy=policy,
            )
            on_progress(
                f"   -> {result.status} verified={result.verified} "
                f"steps={result.steps} proof={result.proof}"
            )
            if result.verification:
                on_progress(f"   verify: {result.verification}")
            if result.lessons:
                on_progress(f"   learned: {result.lessons}")

            if submit and result.ok:
                try:
                    report_txt = api.submit_with_proof(
                        task.task_id,
                        [result.proof] if result.proof else [],
                        reason="-" if task.is_expired else None,
                    )
                    result.evidence.append(f"submitted={report_txt.get('submitted')}")
                    on_progress(f"   submitted: {report_txt.get('submitted')}")
                except Exception as e:
                    result.evidence.append(f"submit failed: {e}")
                    on_progress(f"   ! submit failed: {e}")
            elif submit:
                why = "verified" if result.verified else "not verified"
                on_progress(f"   skipped submit ({result.status}, {why})")

            report.results.append(result)

            if result.ok or result.status == "needs_human":
                streak = 0
            else:
                streak += 1
                if stop_after and streak >= stop_after:
                    on_progress(
                        f"\n!! {streak} consecutive failures - stopping the batch "
                        "(use --stop-after 0 to disable)"
                    )
                    report.stopped_early = True
                    break

    report.finished = time.strftime("%Y-%m-%dT%H:%M:%S")
    (Path(report.run_dir) / "summary.json").write_text(
        json.dumps(report.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    on_progress(f"\nsummary -> {Path(report.run_dir) / 'summary.json'}")

    retry = [r.task_id for r in report.results if not r.ok and r.status != "needs_human"]
    human = [r.task_id for r in report.results if r.status == "needs_human"]
    if retry:
        on_progress(
            "retry:        python -m partisipasi run --submit "
            + " ".join(f"--task {t}" for t in retry)
        )
    if human:
        on_progress(
            "needs human:  python -m partisipasi run --headful --submit "
            + " ".join(f"--task {t}" for t in human)
        )
    if llm and llm.available:
        on_progress(f"llm usage: {llm.describe()}")
    return report


def load_run(run_dir: str | Path) -> dict:
    return json.loads((Path(run_dir) / "summary.json").read_text(encoding="utf-8"))
