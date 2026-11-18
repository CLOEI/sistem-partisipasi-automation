# Agent flow — from "fetch tasks" to "submitted proof"

Model: **DeepSeek** (`deepseek-chat`, OpenAI-compatible, tool calling).
Everything that can be deterministic *is* deterministic; the LLM is used where a
script would break: understanding the Indonesian copy, and recovering when the
page does not behave.

```
                       ┌─────────────────────────── deterministic (HTTP) ───────────────────────────┐
  .env                 │                                                                            │
  DEEPSEEK_API_KEY ─┐  │  1 LOGIN          2 FETCH + PRIORITISE      6 SUBMIT                        │
                    │  │  POST /api/login  GET /task/user-submit      POST /task/upload-photo       │
                    │  │  -> JWT (cached)  GET /profile/point-history POST /task/{id}/user-submit    │
                    │  │                   -> open tasks first       POST .../reason (late tasks)     │
                    │  └───────┬───────────────────┬───────────────────────────▲───────────────────┘
                    │          │                   │                           │
                    │          ▼                   ▼                           │
                    └──► 3 UNDERSTAND ────────► 4 ACT (browser) ──────► 5 VERIFY ─┘
                          (LLM, text only,       perceive→decide→act      state check
                           1 call per task)      (LLM + tools)           + LLM judge
                                                        │
                                                        └──► 7 LEARN  playbooks/<platform>.md
```

## 1. Login — no browser

`POST /api/login` → JWT cached in `artifacts/.token` for ~1 year
(`partisipasi/auth.py`). Only re-run when the token is missing or 401s.

## 2. Fetch + prioritise — no browser, no LLM

```python
pending = api.pending_tasks()                    # GET /task/user-submit-task?status=0
penalty = api.ledger().penalty_by_task()         # GET /profile/point-history
tasks = prioritise(pending, penalty)
```

Order (`agent/runner.py:prioritise`):

1. **open tasks**, by points still available (`+2` before the 12 h window closes)
2. **expired tasks**, by how many points they already cost (`COST` column) — each
   one bleeds `-1/day` until submitted, and an approved reason refunds it
3. not-started tasks last

## 3. Understand the task — 1 cheap LLM call

`agent/planner.py:understand(task, llm)` sends the copy (HTML stripped) and gets
back strict JSON:

```json
{
  "platform": "youtube",
  "required_actions": ["like", "subscribe", "watch"],
  "goal": "Like and subscribe to GAMESERU, watch the video to the end.",
  "acceptance": ["like button aria-pressed=true", "subscribe button reads Subscribed",
                 "video position > 0"],
  "cautions": ["copy says 'jangan di unsubs' - never unsubscribe"],
  "proof": ["screenshot of the video page with like+subscribe applied"]
}
```

This is where the model earns its keep on wording like *"like **saja** kalau
sudah follow"* or *"kalau tidak ada akun tiktok, submit screenshot keterangan"* —
rules cannot read that. Without a key, `rules_plan()` covers the common cases
(keyword + URL inference), so the pipeline still runs offline.

## 4. Act — the perceive → decide → act loop

`agent/loop.py:run_task()` — one tool call per turn, page re-observed after each.

**Observation** (`agent/observe.py`) is deliberately small — ~1–3 KB of JSON:

```json
{"url": "...", "needs_auth": false, "video": {"position": 0, "duration": 1272},
 "dialogs": ["..."], "error_toasts": [], "new_elements": ["e19"],
 "elements": [{"ref": "e19", "name": "suka video ini bersama 36 orang lainnya",
               "hint": "button-view-model", "state": {"pressed": "false"}}]}
```

Every interactive element gets a stable `data-spi-ref`, so the model says
`click("e19")` and the executor can find it again even if the DOM shifts.

**Tool vocabulary** (the whole surface the model controls):

| tool | args | notes |
|---|---|---|
| `click` | `ref` | refuses destructive labels (unlike/dislike/unsubscribe/report/buy…) |
| `type` | `ref`, `text`, `submit` | for search/comment fields (rarely needed) |
| `scroll` | `direction`, `amount` | reveal lazy content |
| `goto` | `url` | domain allowlist: IG / YT / TikTok / FB / X only |
| `press` | `key` | Escape to dismiss dialogs |
| `wait` | `seconds` | capped at 15 s |
| `screenshot` | `name` | becomes the proof file |
| `ask_human` | `question` | captcha / login wall / 2FA → pause, human fixes, Enter |
| `finish` | `status`, `summary`, `evidence[]` | `done` / `blocked` / `failed` |

## 5. Verify — never trust the model's "done"

`agent/loop.py:_verify()` runs **deterministic state checks first**:

| requirement | proof in the observation |
|---|---|
| like | like control `aria-pressed=true`, or label flips to `Unlike` |
| follow | a `Following` / `Mengikuti` control appears |
| subscribe | a `Subscribed` control appears |
| watch | `video.position > 0` or `progress >= 5%` |

If those are inconclusive, a second (cheap) LLM call judges the plan's acceptance
criteria against the observation and must answer `{"done": true|false, "reason"}`.
A task is only `ok` when `status == done` **and** `verified is True` — and
`--submit` refuses anything else. This already caught a real false positive
during development (the rule policy "submitted" a task whose like never applied
because YouTube was signed out).

## 6. Submit — deterministic, no LLM

```python
api.submit_with_proof(task_id, [proof_png], reason="-" if task.is_expired else None)
# -> POST /task/upload-photo          multipart (path="tasks")
# -> POST /task/{id}/user-submit-task {"files": ["tasks/1755_...png"]}
# -> on 4xx: POST /task/{id}/user-submit-task/reason {"reason": "..."} then retry
```

## 7. Learn — how it adapts *across* runs

`agent/playbook.py` keeps `playbooks/<platform>.md`. After every run the model is
asked for **at most 2 durable lessons** from the transcript (working labels, aria
states that prove success, layout traps) and they are appended. The next task on
that platform gets the playbook prepended to its prompt.

```
playbooks/youtube.md
- (2026-11-18) Like control inside button-view-model exposes aria-label
  "suka video ini bersama N orang lainnya" with aria-pressed toggling to true.
- (2026-11-18) Logged-out profile shows needs_auth; never try to click through it.
```

## How it adapts *within* a task

| situation | mechanism |
|---|---|
| unexpected dialog / "Task Expired" style modal | appears in `dialogs`, model calls `press(Escape)` or clicks the dismiss ref |
| button label differs per locale (`Suka`/`Like`, `Langganan`/`Subscribe`) | observation carries the real labels, no hardcoded text |
| action had no effect | next observation shows the unchanged state → model tries another route (scroll, `goto`, keyboard) |
| same ref fails 3× | loop aborts that approach (`blocked`) instead of looping |
| captcha / sign-in wall | `ask_human` → headful browser, human solves, Enter resumes |
| page never loads | `wait` then `goto` retry, budget cap ends the task |
| model returns prose instead of a tool call | loop replies "you must call exactly one tool" and continues |
| verification fails | task stays unsubmitted and is reported, never silently counted as done |

## Cost control

* planning: 1 call, ~1–2 K input tokens (the copy), output ~200
* acting: 2–8 calls per task, each ~1–3 K input (observation grows slowly) + 1 tool call
* verification: 0–1 call
* **`--budget` caps steps per task (default 18)**; identical-failure guard stops
  runaway loops; `deepseek-chat` is cheap enough that ~10 tasks costs cents.
* usage is logged to `artifacts/llm-usage.jsonl` and printed per run

## Running it

```bash
# once: token + social sessions (this is the whole setup)
python -m partisipasi login                       # API token, no browser
python -m partisipasi doctor                      # logs you in wherever needed
```

`doctor` is the one command to get ready:

1. prints the account, current point and burn rate
2. reads the profile's cookie DB (no browser) and says who is signed in
3. for anything missing it **opens the browser** and waits — you log in normally
   and it moves on by itself the moment the session cookie appears
4. reports the browser fingerprint and a verdict

```
== sessions ==
  profile : ...\profile\msedge
  youtube  : not signed in
  instagram: not signed in
  -> opening the browser to log you in: youtube, instagram
[youtube] NOT signed in -> log in in the browser window now (waiting up to 300s)
[youtube] signed in
```

Useful flags: `--check-only` (report only, no browser), `--platform youtube`
(limit it), `--timeout 600`. Exit code 4 means "still not signed in".

The old explicit command still exists: `python -m partisipasi social-login`.

```bash
# understand without spending browser time or points
python -m partisipasi plan --task 1110 --task 1106

# act (no submit). --headful lets you solve captchas live
python -m partisipasi run --task 1110 --budget 12 --headful

# act + submit when verified
python -m partisipasi run --task 1110 --submit

# batch: 3 highest-priority pending tasks
python -m partisipasi run --limit 3 --submit

# smoke test without any API key
python -m partisipasi run --task 1106 --no-llm
```

Output per task:

```
>> task 1106 [youtube] GAMESERU : Help View Video | actions=['like','subscribe','watch'] source=rules
   -> done verified=True steps=5 proof=artifacts/runs/20261118-150000/task-1106.png
   verify: like: ok | subscribe: ok | watch: ok (position=6s)
   learned: Like control lives in button-view-model; aria-pressed flips to true
   submitted: True
```

Everything is persisted in `artifacts/runs/<stamp>/`: `task-<id>.json` (full
transcript incl. every observation and tool call), `task-<id>.png` (proof) and
`summary.json`.

## Browser driver: Playwright + a real browser channel (not zendriver)

Measured on this machine, same task page, 2026-11-18 (all with
`--disable-blink-features=AutomationControlled`):

| configuration | UA token | `navigator.webdriver` | plugins | `userAgentData.brands` |
|---|---|---|---|---|
| Playwright bundled chromium, **headless** | `HeadlessChrome/159` | false | **0** | Chromium 159, Not/A)Brand |
| Playwright bundled chromium, headful | `Chrome/159` | false | 5 | **Chromium 159** (no "Google Chrome") |
| Playwright **msedge** channel, headful | `Chrome/157` | false | 5 | **Google Chrome 157**, Chromium 157 |
| zendriver, headless | — | false | 7 | — |
| zendriver, headful | `Chrome/157` | false | 7 | — |

Two tells decided it:

1. **`HeadlessChrome/…` in the UA + `plugins=0`** — the single strongest signal,
   and it is purely a *headless* problem. Playwright headful is clean.
2. **`brands` missing "Google Chrome"** — bundled Chromium self-reports as
   `Chromium`, which contradicts its own `Chrome/159` UA. A real installed
   browser (`BROWSER_CHANNEL=msedge`, or `chrome` where available) reports a
   coherent `Google Chrome 157` brand.

So: **headful + real channel**. Both are configured, not ad-hoc:

```bash
BROWSER_CHANNEL=msedge     # .env; '' falls back to the bundled chromium
python -m partisipasi doctor     # prints the fingerprint + a verdict
```

`doctor` output on this machine after the switch:

```
channel : msedge
ua      : ...Chrome/157.0.0.0 Safari/537.36
brands  : ['Not-A.Brand 99', 'Google Chrome 157', 'Chromium 157']
env     : webdriver=False plugins=5 langs=['id-ID']
verdict : looks like a normal browser
```

Each channel gets its own profile directory (`profile/msedge`, `profile/chromium`)
because Chrome refuses to open a profile written by a newer build — mixing them
silently breaks the sessions. Social logins must be done in the channel you run.

### Why not zendriver?

* It is a good library (CDP-native, async, no webdriver) and it measured fine
  (`webdriver=false`, no `console.debug` CDP leak, screenshots work). It is not
  what the platforms were reacting to — headless and the Chromium brand were.
* Cost of switching: our whole stack is sync Playwright with locators,
  `set_input_files`, auto-wait and traces. zendriver is asyncio-only with raw
  CDP; the observer/actuator/loop would all be rewritten for no measured gain.
* It ships/locates **its own browser build**, so the profile (and the social
  logins) would have to be redone, and it could not open the existing one
  ("Failed to connect to browser").

If Instagram/TikTok ever do start flagging us, the seam is already in place:
`Observer` + `Actuator` (`agent/observe.py`, `agent/actions.py`) are the only two
places that touch the page, and both speak a tiny vocabulary
(`evaluate`, `click(ref)`, `screenshot`, `goto`). Swapping the driver means
re-implementing those two classes — the planner, loop, verification, submission
and transcripts stay as they are.


## Why the agent has its own `profile/` (and not your daily Edge profile)

Short version: **Chromium allows one browser process per `user-data-dir`**, and
your daily Edge *is* that process.

Measured on this machine:

```
tasklist | grep -c msedge        -> 20 processes (daily Edge is open)
second launch on the same profile -> "Opening in existing browser session.
                                     This usually means that the profile is
                                     already in use by another instance of Chromium."
```

So pointing the agent at the Edge `User Data` folder in `%LOCALAPPDATA%` would
fail every time your browser is open. Even with Edge closed it is the wrong idea:

| | dedicated `profile/<channel>` | your daily Edge profile |
|---|---|---|
| can launch while you browse | yes | **no** (single-instance lock) |
| stealth flags (`--disable-blink-features=…`) | applied | ignored if Edge is already running |
| automation interacts with | the task accounts | **your personal sessions/tabs** |
| screenshots stored as task proof | only agent pages | your inbox, your documents… |
| extensions / sync / autofill | none | interfere, can pop UI |
| damage if it goes wrong | delete the folder | your real browser data |

What we do instead: log in **once** per platform into the agent profile
(`python -m partisipasi social-login`). Those cookies are persistent, verified to
survive a browser restart:

```
run1 (write): cookie with a 30-day expiry -> present
run2 (read) : same cookie                 -> still present
```

Escape hatch if you really want another directory (an exported profile copy, a
second Edge profile you created by hand, a portable install…):

```bash
PROFILE_DIR=D:/browser/agent-profile     # .env, or:
python -m partisipasi run --task 1110 --profile D:/browser/agent-profile
```

It still has to be a directory nothing else is using; the CLI says so clearly when
it is locked and exits with code 3.

## Known limits

* Needs a **logged-in profile** per platform; a fresh profile correctly stops at
  `needs_human` (verified: YouTube reports `needs_auth` and the run aborts).
  Log in once with `python -m partisipasi social-login` (headful).
* TikTok may serve a captcha → `ask_human` with `--headful`.
* YouTube "watch hours" tasks really want playback time; the agent seeks/plays but
  a 20-minute video is not watched to the end by default (`--budget`/`wait` only).
* The submit endpoint's behaviour for *late* tasks is implemented defensively
  (submit → reason → retry) but has not been exercised against a live late task yet.
* Post/comment/share tasks are intentionally out of scope (the tool vocabulary and
  the forbidden-label guard make them hard to do by accident).
