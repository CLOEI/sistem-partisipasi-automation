"""Command line entry point.

    python -m partisipasi status          # points + burn rate + task summary
    python -m partisipasi tasks           # full pending task list
    python -m partisipasi tasks --json    # machine readable (for the agent)
    python -m partisipasi history         # point ledger summary
    python -m partisipasi login           # refresh the cached API token (no browser)
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from datetime import datetime
from typing import Iterable

from .api import ApiError, PartisipasiAPI
from .auth import ProfileLocked, get_token, token_expiry
from .models import JAKARTA, Ledger, Platform, TaskItem


# ------------------------------------------------------------------ printing
def _fmt_left(task: TaskItem) -> str:
    left = task.hours_left()
    if left is None:
        return "-"
    if left < 0:
        return f"expired {abs(left):.0f}h ago"
    if left < 48:
        return f"{left:.1f}h left"
    return f"{left / 24:.1f}d left"


def _fmt_points(task: TaskItem) -> str:
    if task.is_expired:
        return "late"
    pts = task.points_if_done_now()
    return f"+{pts}" if isinstance(pts, int) else "?"


def print_status(api: PartisipasiAPI, show_tasks: int = 12) -> None:
    prof = api.profile()
    quarters = api.quarters()
    pending = api.pending_tasks()
    ledger = api.ledger()

    now = datetime.now(JAKARTA)
    opening = [t for t in pending if t.is_open]
    expired = [t for t in pending if t.is_expired]
    upcoming = [t for t in pending if not t.is_open and not t.is_expired]
    penalty_by_task = ledger.penalty_by_task()

    print()
    print("=" * 84)
    print(f" {prof.name}  <{prof.email}>   role={prof.role}  location={prof.location}")
    print("=" * 84)
    print(f" CURRENT POINT : {prof.total_point:+d}   (open quarter, live)")
    print(f" QUARTER       : {quarters.current_quarter_name or '-'}")
    closed = quarters.closed
    if closed:
        trail = "  ".join(f"{q.name}={q.total_point:+d}(#{q.rank})" for q in closed[-4:])
        print(f" PAST QUARTERS : {trail}")
        print(f" ALL QUARTERS  : {quarters.total_all_points:+d}")
    print(f" TOKEN         : valid until {token_expiry(api.token or '')}   (no browser needed)")
    print("-" * 84)
    print(f" LEDGER        : net {ledger.net:+d}  =  earned {ledger.earned_total:+d}  "
          f"+ penalties {-ledger.penalty_total:+d}")
    print(f" BURN RATE     : -{ledger.burn_per_day(7):.1f} points/day (last 7 days)  "
          f"<- 1 point/day per expired task")
    print("-" * 84)
    print(
        f" PENDING       : {len(pending)}   open={len(opening)}  "
        f"expired={len(expired)}  not-started={len(upcoming)}"
    )
    print(f" POTENTIAL NOW : +{sum(t.points_if_done_now() or 0 for t in opening)} points "
          f"from {len(opening)} open tasks")
    bleeding = sum(penalty_by_task.get(t.task_id, 0) for t in expired)
    print(f" STOP LOSS     : submitting the {len(expired)} expired tasks stops ~"
          f"-{len(expired)}/day (already cost {bleeding} points)")
    print("=" * 84)

    # priority: open tasks first (worth +2 now), then the most expensive expired ones
    opening.sort(key=lambda t: (t.points_if_done_now() or 0, t.hours_left() or 0), reverse=True)
    expired.sort(key=lambda t: penalty_by_task.get(t.task_id, 0), reverse=True)
    rows = (opening + expired)[:show_tasks]

    if rows:
        print(f"\n{'ID':>6} {'PTS':>5} {'WINDOW':>17}  {'COST':>5} {'PLATFORM':<10} {'TASK':<36} URL")
        print("-" * 120)
        for t in rows:
            cost = penalty_by_task.get(t.task_id, 0)
            print(
                f"{t.task_id:>6} {_fmt_points(t):>5} {_fmt_left(t):>17}  "
                f"{-cost if cost else 0:>5} {t.primary_platform.value:<10} "
                f"{t.name[:36]:<36} {(t.urls[0] if t.urls else '-')[:40]}"
            )
        if len(opening) + len(expired) > len(rows):
            print(f"... and {len(opening) + len(expired) - len(rows)} more (use `tasks`)")
    print()

    anns = api.announcements()
    if anns:
        print(" ANNOUNCEMENTS")
        for a in anns[:3]:
            print(f"  - {a.title}: {(a.description or '')[:90]}")


def print_tasks(
    tasks: Iterable[TaskItem],
    as_json: bool,
    only_actionable: bool = False,
    ledger: Ledger | None = None,
) -> None:
    tasks = list(tasks)
    if only_actionable:
        tasks = [t for t in tasks if t.is_open or t.is_expired]
    penalty_by_task = ledger.penalty_by_task() if ledger else {}

    if as_json:
        out = []
        for t in tasks:
            d = t.to_dict()
            d["penalty_accrued"] = penalty_by_task.get(t.task_id, 0)
            out.append(d)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return

    print(f"{'ID':>6} {'PLAT':<10} {'WINDOW':<17} {'PTS':>5} {'COST':>5} {'STATUS':<10} URL")
    print("-" * 130)
    for t in tasks:
        status = "expired" if t.is_expired else ("open" if t.is_open else "scheduled")
        cost = penalty_by_task.get(t.task_id, 0)
        print(
            f"{t.task_id:>6} {t.primary_platform.value:<10} {_fmt_left(t):<17} "
            f"{_fmt_points(t):>5} {-cost if cost else 0:>5} {status:<10} "
            f"{(t.urls[0] if t.urls else '-')[:60]}"
        )


def print_history(ledger: Ledger, limit: int = 25) -> None:
    print(f"net {ledger.net:+d} | earned {ledger.earned_total:+d} | "
          f"penalty {ledger.penalty_total} | burn {ledger.burn_per_day(7):.1f}/day\n")

    by_reason = collections.Counter()
    for e in ledger.entries:
        by_reason[(e.type, e.reason)] += e.point
    print("BY REASON")
    for (t, reason), pts in by_reason.most_common(8):
        sign = "+" if t == 1 else "-"
        print(f"  {sign}{pts:<6} {reason[:90]}")

    print(f"\nLAST {limit} ENTRIES")
    for e in ledger.entries[:limit]:
        print(
            f"  {e.created_at.strftime('%d %b %H:%M') if e.created_at else '-'}  "
            f"{e.signed:+3d}  {e.reason[:44]:<44} {(e.task_name or '')[:50]}"
        )


# ---------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m partisipasi")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="current point, burn rate and task summary")
    p_status.add_argument("--show", type=int, default=12, help="how many tasks to list")
    p_status.add_argument("--json", action="store_true")

    p_tasks = sub.add_parser("tasks", help="list tasks")
    p_tasks.add_argument("--json", action="store_true")
    p_tasks.add_argument(
        "--status", default="0", help="submission status filter: 0 pending, 2 done, all"
    )
    p_tasks.add_argument("--actionable", action="store_true", help="only open/expired ones")
    p_tasks.add_argument("--platform", choices=[p.value for p in Platform])

    p_hist = sub.add_parser("history", help="point ledger summary")
    p_hist.add_argument("--limit", type=int, default=25)

    p_login = sub.add_parser("login", help="refresh the cached API token")
    p_login.add_argument("--via-browser", action="store_true", help="use the web UI instead")

    p_detail = sub.add_parser("detail", help="dump one task detail (debug helper)")
    p_detail.add_argument("task_id", type=int)

    p_submit = sub.add_parser("submit", help="upload proof(s) and submit a task")
    p_submit.add_argument("--task", type=int, required=True, help="task id")
    p_submit.add_argument("--proof", action="append", default=[], help="proof image (repeatable)")
    p_submit.add_argument("--reason", default=None, help="reason for late submission")
    p_submit.add_argument("--dry-run", action="store_true", help="upload only, never submit")
    p_submit.add_argument("--via", choices=["api", "browser"], default="api")
    p_submit.add_argument("--headless", action="store_true", help="(browser mode)")

    # ------------------------------------------------------------ agent
    p_plan = sub.add_parser("plan", help="understand a task (no browser, no points spent)")
    p_plan.add_argument("--task", type=int, action="append", required=True)
    p_plan.add_argument("--json", action="store_true")
    p_plan.add_argument("--no-llm", action="store_true", help="use the deterministic rules only")

    p_run = sub.add_parser("run", help="let the LLM drive the browser for a task")
    p_run.add_argument("--task", type=int, action="append", default=[], help="task id (repeatable)")
    p_run.add_argument("--limit", type=int, default=1, help="how many tasks when --task is omitted")
    p_run.add_argument("--all", action="store_true", help="process every pending task")
    p_run.add_argument(
        "--stop-after", type=int, default=5,
        help="abort the batch after N consecutive failures (0 = never)",
    )
    p_run.add_argument("--budget", type=int, default=16, help="max model steps per task")
    p_run.add_argument("--headful", action="store_true", help="force a visible browser (default)")
    p_run.add_argument(
        "--headless", action="store_true",
        help="force headless (NOT recommended: exposes HeadlessChrome UA to the platform)",
    )
    p_run.add_argument("--channel", default=None, help="browser channel: msedge | chrome | '' (bundled)")
    p_run.add_argument("--profile", default=None, help="user-data-dir override ($PROFILE_DIR)")
    p_run.add_argument("--submit", action="store_true", help="upload proof + submit when verified")
    p_run.add_argument("--no-llm", action="store_true", help="rule policy only (smoke test)")
    p_run.add_argument("--json", action="store_true")

    sub.add_parser("playbooks", help="list the per-platform playbooks the agent learns")

    p_social = sub.add_parser("social-login", help="log the persistent profile into IG/YT/TikTok")
    p_social.add_argument(
        "--platform", action="append", default=[], help="instagram | youtube | tiktok (repeatable)"
    )
    p_social.add_argument("--channel", default=None, help="browser channel (default $BROWSER_CHANNEL)")
    p_social.add_argument("--profile", default=None, help="user-data-dir override")

    p_doc = sub.add_parser(
        "doctor", help="check everything; log into the social platforms if needed"
    )
    p_doc.add_argument(
        "--check-only", action="store_true",
        help="report only - never open a browser to log in",
    )
    p_doc.add_argument(
        "--platform", action="append", default=[],
        help="limit the login check to some platforms (instagram|youtube|tiktok)",
    )
    p_doc.add_argument("--timeout", type=int, default=300, help="seconds to wait per login")
    p_doc.add_argument("--channel", default=None, help="browser channel")
    p_doc.add_argument("--profile", default=None, help="user-data-dir override")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "login":
            tok = get_token(force_login=True, via_browser=args.via_browser)
            print(f"token cached (expires {token_expiry(tok)})")
            return 0

        api = PartisipasiAPI()

        if args.cmd == "status":
            if args.json:
                ledger = api.ledger()
                penalty_by_task = ledger.penalty_by_task()
                snap = {
                    "fetched_at": datetime.now(JAKARTA).isoformat(timespec="seconds"),
                    "profile": api.profile().raw,
                    "current_point": api.profile().total_point,
                    "ledger": {
                        "net": ledger.net,
                        "earned": ledger.earned_total,
                        "penalty": ledger.penalty_total,
                        "burn_per_day": round(ledger.burn_per_day(7), 2),
                    },
                    "pending_tasks": [
                        {**t.to_dict(), "penalty_accrued": penalty_by_task.get(t.task_id, 0)}
                        for t in api.pending_tasks()
                    ],
                }
                print(json.dumps(snap, indent=2, ensure_ascii=False))
            else:
                print_status(api, show_tasks=args.show)
            return 0

        if args.cmd == "tasks":
            status = None if args.status == "all" else args.status
            tasks = api.my_tasks(status)
            if args.platform:
                tasks = [t for t in tasks if args.platform in [p.value for p in t.platforms]]
            print_tasks(tasks, as_json=args.json, only_actionable=args.actionable,
                        ledger=api.ledger())
            return 0

        if args.cmd == "history":
            print_history(api.ledger(), limit=args.limit)
            return 0

        if args.cmd == "detail":
            detail = api.task_detail(args.task_id)
            print(json.dumps(detail.raw, indent=2, ensure_ascii=False))
            return 0

        if args.cmd == "submit":
            return _cmd_submit(api, args)

        if args.cmd == "plan":
            return _cmd_plan(api, args)

        if args.cmd == "run":
            return _cmd_run(args)

        if args.cmd == "doctor":
            return _cmd_doctor(args)

        if args.cmd == "social-login":
            from .agent.social import HOME, open_login

            platforms = args.platform or list(HOME)
            bad = [p for p in platforms if p not in HOME]
            if bad:
                print(f"unknown platform(s): {bad}; pick from {list(HOME)}", file=sys.stderr)
                return 1
            print(json.dumps(open_login(platforms, channel=args.channel, profile=args.profile), indent=2))
            return 0

        if args.cmd == "playbooks":
            from .agent import playbook

            names = playbook.known_platforms()
            if not names:
                print("no playbooks yet - they are created after the first verified run")
            for name in names:
                body = playbook.load(name, max_chars=400)
                print(f"\n=== {name} ({playbook.path_for(name)}) ===\n{body}")
            return 0

    except ApiError as e:
        print(f"API error: {e}", file=sys.stderr)
        return 2
    except ProfileLocked as e:
        print(f"browser profile problem: {e}", file=sys.stderr)
        return 3

    return 0


def _cmd_submit(api: PartisipasiAPI, args) -> int:
    task = api.task_detail(args.task).task
    if task.submission_status in (1, 2):
        print(f"task {task.task_id} already submitted (status {task.submission_status})")
        return 1
    if task.include_proof and not args.proof and not args.dry_run:
        print("this task requires a proof image: pass --proof <file>", file=sys.stderr)
        return 1

    if args.via == "api":
        if args.dry_run:
            paths = api.upload_photos(args.proof)
            print(f"dry-run: uploaded {len(paths)} proof(s) -> {paths} (not submitted)")
            return 0
        report = api.submit_with_proof(task.task_id, args.proof, reason=args.reason)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report.get("submitted") else 1

    from .submit import submit_task
    from .auth import BrowserSession

    with BrowserSession(headless=args.headless) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        result = submit_task(page, task.task_id, proofs=args.proof,
                             reason=args.reason, dry_run=args.dry_run)
    print(f"ok={result.ok} expired_dialog={result.expired_dialog} "
          f"uploaded={result.uploaded} :: {result.message}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())


def _cmd_plan(api: PartisipasiAPI, args) -> int:
    from .agent.planner import understand
    from .llm import DeepSeek

    llm = None if args.no_llm else DeepSeek()
    if llm is not None and not llm.available:
        print("(no DEEPSEEK_API_KEY - using the deterministic rules planner)\n")
        llm = None

    plans = [understand(api.task_detail(tid).task, llm) for tid in args.task]
    if args.json:
        print(json.dumps([p.to_dict() for p in plans], indent=2, ensure_ascii=False))
        return 0

    for p in plans:
        print(f"=== task {p.task_id}  [{p.platform}]  (source: {p.source})")
        print(f"    name       : {p.name}")
        print(f"    goal       : {p.goal}")
        print(f"    actions    : {', '.join(p.required_actions)}")
        print(f"    acceptance :")
        for a in p.acceptance:
            print(f"       - {a}")
        if p.cautions:
            print("    cautions   :")
            for c in p.cautions:
                print(f"       - {c}")
        print(f"    urls       : {len(p.urls)}")
        for u in p.urls:
            print(f"       {u}")
        print()
    if llm is not None:
        print(f"llm usage: {llm.describe()}")
    return 0


def _cmd_run(args) -> int:
    from .agent.runner import run_batch
    from .llm import DeepSeek

    llm = DeepSeek()
    no_llm = args.no_llm
    if not no_llm and not llm.available:
        print("! DEEPSEEK_API_KEY missing - falling back to the rule policy (--no-llm)\n")
        no_llm = True

    headful = not args.headless
    if args.headless:
        from .config import BROWSER_CHANNEL as _chan

        if _chan:
            print(f"headless via the real '{_chan}' browser (no HeadlessChrome UA)")
        else:
            print(
                "! headless with bundled chromium leaks HeadlessChrome + 0 plugins. "
                "Set BROWSER_CHANNEL=msedge (or chrome) for a clean fingerprint."
            )

    report = run_batch(
        limit=None if args.all else args.limit,
        stop_after=args.stop_after,
        task_ids=args.task or None,
        headful=headful,
        channel=args.channel,
        profile=args.profile,
        budget=args.budget,
        submit=args.submit,
        llm=None if no_llm else llm,
        no_llm=no_llm,
    )
    payload = report.to_dict()
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        s = payload["summary"]
        print(
            f"\n{ s['total'] } task(s): {s['done']} done, {s['verified']} verified, "
            f"{s['blocked']} blocked, {s['needs_human']} need a human, {s['failed']} failed"
        )
        for r in payload["tasks"]:
            print(f"  - {r['task_id']}: {r['status']} verified={r['verified']} :: {r['summary'][:80]}")
    return 0 if all(r.ok or r.status == "needs_human" for r in report.results) else 1


def _cmd_doctor(args) -> int:
    """One command to get ready: token, sessions (auto-login), fingerprint."""
    from .config import BROWSER_CHANNEL, PROFILE_DIR_ENV, profile_dir
    from .agent.social import HOME, ensure_logins, session_status

    platforms = args.platform or list(HOME)

    # ------------------------------------------------------------- account
    api = PartisipasiAPI()
    prof = api.profile()
    ledger = api.ledger()
    print("== account ==")
    print(f"  {prof.name} <{prof.email}>  role={prof.role}  location={prof.location}")
    print(f"  current point {prof.total_point:+d} | burn {ledger.burn_per_day(7):.1f}/day | "
          f"token valid until {token_expiry(api.token or '')}")

    # ------------------------------------------------- sessions (no browser)
    print()
    print("== sessions ==")
    print(f"  channel : {BROWSER_CHANNEL or 'bundled chromium'}"
          f"{' (PROFILE_DIR override)' if PROFILE_DIR_ENV else ''}")
    print(f"  profile : {profile_dir(args.profile)}")
    status = session_status(args.profile)
    missing: list[str] = []
    if status.get("platforms"):
        for platform, state in status["platforms"].items():  # type: ignore[union-attr]
            if platform in platforms:
                print(f"  {platform:<9}: {state}")
                if state != "signed in":
                    missing.append(platform)
    elif status.get("error"):
        print(f"  unknown : {status['error']}")
        missing = platforms

    if args.check_only:
        if missing:
            print(f"  -> {', '.join(missing)} need a login:")
            print("     python -m partisipasi social-login "
                  + " ".join(f"--platform {p}" for p in missing))
        return 0 if not missing else 4

    if missing:
        print(f"  -> opening the browser to log you in: {', '.join(missing)}")
        print("     a window will open; just log in normally and the agent moves on")
        print("     as soon as the session cookie appears")
    else:
        print("  all requested platforms are signed in - only verifying the fingerprint")

    # ------------------------------------------- one browser: login + probe
    try:
        result = ensure_logins(
            platforms,
            channel=args.channel,
            profile=args.profile,
            timeout=args.timeout,
        )
    except ProfileLocked as e:
        print(f"browser profile problem: {e}", file=sys.stderr)
        return 3

    fp = result.get("browser") or {}
    print()
    print("== browser ==")
    print(f"  ua      : {fp.get('ua')}")
    print(f"  brands  : {fp.get('brands')}")
    print(f"  env     : webdriver={fp.get('webdriver')} plugins={fp.get('plugins')} "
          f"langs={fp.get('languages')}")
    verdict = []
    if fp.get("headless_token"):
        verdict.append("HEADLESS UA LEAK")
    if fp.get("webdriver"):
        verdict.append("navigator.webdriver=true")
    if fp.get("plugins") == 0:
        verdict.append("plugins=0 (headless tell)")
    brands = fp.get("brands") or []
    if brands and not any("Google Chrome" in b for b in brands):
        verdict.append("no 'Google Chrome' brand (bundled chromium tell)")
    print(f"  verdict : {', '.join(verdict) if verdict else 'looks like a normal browser'}")

    print()
    print("== result ==")
    status_map = result.get("status") or {}
    for platform in platforms:
        print(f"  {platform:<9}: {'signed in' if status_map.get(platform) else 'NOT signed in'}")
    failed = [p for p in platforms if not status_map.get(p)]
    if failed:
        print("  re-run when ready: python -m partisipasi doctor")
        return 4
    print("  ready: python -m partisipasi run --task <id>")
    return 0
