# Sistem Partisipasi Automation

Toolkit for the Partisipasi task system
(`https://admin.sistem-partisipasi.jovasoftware.id`): read the task list and
point ledger over plain HTTP, then complete the social-media actions in a real
browser (Playwright) and submit the proofs through the API.

Full reverse-engineering notes: **[docs/ANALYSIS.md](docs/ANALYSIS.md)**.
The LLM agent flow (perceive → decide → act → verify → submit): **[docs/AGENT.md](docs/AGENT.md)**.

## No browser needed (except for the social actions)

| Step | Transport |
|---|---|
| Login | `POST /api/login` → JWT (~1 year), cached in `artifacts/.token` |
| Task list, details, points, ledger | REST + Bearer token |
| Proof upload | `POST /api/task/upload-photo` (multipart) |
| Submit / late reason | `POST /api/task/{id}/user-submit-task[/reason]` |
| Like / Follow / Subscribe + proof screenshot | **browser** (Playwright, persistent profile) |

## Setup

```bash
uv pip install -r requirements.txt        # or: pip install -r requirements.txt
.venv/Scripts/python.exe -m playwright install chromium
cp .env.example .env                      # EMAIL / PASSWORD
python -m partisipasi login               # caches the token — no browser
```

Set `DEEPSEEK_API_KEY` in `.env` for the LLM agent (without it, `run` falls back
to the deterministic rule policy).

Log in to YouTube / Instagram / TikTok once — `doctor` does it for you:

```bash
python -m partisipasi doctor          # checks, opens the browser, waits for your login
python -m partisipasi doctor --check-only   # just report who is signed in
```

It polls the cookie jar, so it detects the login the moment you finish — no
"press Enter when done".

The agent uses its **own profile directory** (`profile/msedge`), not your daily
Edge profile: Chromium allows only one process per `user-data-dir`, so your open
browser would block it — and sharing it would expose your personal sessions to
automation. See
[docs/AGENT.md](docs/AGENT.md#why-the-agent-has-its-own-profile-and-not-your-daily-edge-profile).

The agent runs **headful with a real browser channel** (`BROWSER_CHANNEL=msedge`
by default, `chrome` if installed) because bundled-Chromium-headless leaks
`HeadlessChrome` in the UA and reports a `Chromium` brand — see the measurements
in [docs/AGENT.md](docs/AGENT.md#browser-driver-playwright--a-real-browser-channel-not-zendriver).

## Usage

```bash
python -m partisipasi status                # points, burn rate, priority tasks
python -m partisipasi tasks                 # pending tasks (+ accrued penalty)
python -m partisipasi tasks --actionable    # only open / expired ones
python -m partisipasi tasks --json          # machine readable (for the agent)
python -m partisipasi history               # point ledger, penalties vs rewards
python -m partisipasi detail 1110           # raw detail payload of one task
python -m partisipasi plan --task 1110      # what the agent understands (no browser)
python -m partisipasi run --task 1110 --headful   # let the LLM drive the browser
python -m partisipasi run --limit 3 --submit      # batch + submit when verified
python -m partisipasi social-login          # explicit login-only flow
python -m partisipasi doctor                # check + auto-login + fingerprint
python -m partisipasi doctor --check-only   # report only, no browser
PROFILE_DIR=/path/to/user-data-dir          # optional: your own profile dir
python -m partisipasi playbooks             # lessons the agent accumulated
python -m partisipasi submit --task 1110 --proof artifacts/proofs/1110.png --dry-run   # upload only
python -m partisipasi submit --task 1110 --proof artifacts/proofs/1110.png             # real submit
python -m partisipasi submit --task 924  --proof artifacts/proofs/924.png --reason "-" # late task
```

```
 CURRENT POINT : -967   (open quarter, live)
 QUARTER       : Q4 2026 (BTM) (no snapshot yet)
 PAST QUARTERS : Q1 2026 (BTM)=-56(#27)  Q2 2026 (BTM)=-4113(#29)  Q3 2026 (BTM)=-2893(#33)
 TOKEN         : valid until 2027-11-18   (no browser needed)
 LEDGER        : net -953  =  earned +10194  + penalties -11147
 BURN RATE     : -41.1 points/day (last 7 days)  <- 1 point/day per expired task
 PENDING       : 48   open=5  expired=43  not-started=0
 STOP LOSS     : submitting the 43 expired tasks stops ~-43/day (already cost 967 points)

    ID   PTS            WINDOW   COST PLATFORM   TASK
  1106    +2        42.6h left      0 youtube    GAMESERU : Help View Video
  1110    +2        42.1h left      0 instagram  CLOUDBANK: Tolong Like & Follow (Instagram)
   924  late expired 1109h ago    -46 youtube    ASIA STORIES : Subscribe & Help View Video
```

## How points work

- Submit within **12 h** of `start_date` → **+2**, within 24 h → **+1**, within
  48 h → **0**.
- Past `end_date` the submission needs a written reason, and each still-open
  task costs **-1 point per day** — that is the `COST` column and the `BURN RATE`.
- If a late-submission reason is **approved**, the deducted points are refunded.
- `profile.total_point` is the live total for the open quarter; closed quarters
  are frozen as snapshots (`/quarter-period/my-quarters`).

## Layout

```
partisipasi/
  config.py    URLs, paths, .env
  auth.py      POST /api/login + JWT cache, BrowserSession (persistent profile)
  api.py       REST client: read (tasks, points, ledger) + write (upload, submit, reason)
  models.py    Task / Platform / Quarter / Ledger models + parsers (WIB tz fix)
  submit.py    browser fallback: drive the real upload/submit form (handles "Task Expired")
  cli.py       `python -m partisipasi …`
  llm.py       DeepSeek client (tool calling, JSON mode, usage log)
  agent/
    planner.py   task copy -> {platform, actions, acceptance, cautions}
    observe.py   page -> compact JSON observation (stable element refs)
    actions.py   the only actions the model may take (+ safety guards)
    loop.py      perceive -> decide -> act -> verify, with a step budget
    playbook.py  per-platform lessons that carry over between runs
    runner.py    batch: prioritise -> run -> submit -> summary
    social.py    one-time human login into IG / YT / TikTok
docs/
  ANALYSIS.md          the findings (endpoint inventory, point economics, gotchas)
  api/openapi.yaml     Swagger spec published by the API's own /docs page
  api/collection.json  Postman collection of every endpoint
artifacts/   .token, runs/<stamp>/ (transcripts + proofs), llm-usage.jsonl — gitignored
profile/     one persistent browser profile per channel (msedge/, chromium/) — gitignored
playbooks/   what the agent has learned per platform (committed)
```

## Status

- [x] Auth over REST (`POST /api/login`), token cached — no browser
- [x] Task list / detail / points / quarters / point ledger
- [x] Proof upload + submit + late reason over REST
- [x] Browser fallback for the same flow (`--via browser`)
- [x] CLI (`status`, `tasks`, `history`, `detail`, `submit`, `login`)
- [x] Deterministic per-platform actions + LLM tool-calling loop
- [x] Task understanding (LLM planner, rules fallback)
- [x] Verification before submit (state checks + LLM judge)
- [x] Batch runner, proof screenshots, transcripts, playbook memory
- [ ] Run it against a logged-in profile end-to-end (needs `social-login` first)
- [ ] Late-task submit path against a live task
