# Analysis: `admin.sistem-partisipasi.jovasoftware.id`

Everything below was verified live on **2026-11-18** with account
`cendy@pmberjaya.com` (user id `73`, role `Member`, location `Batam`).
The full Swagger spec and Postman collection are vendored in `docs/api/`.

**TL;DR** — the whole read *and write* path is plain REST:

```http
POST /api/login                       {"email","password"}      -> data.accessToken (JWT, ~1 year)
GET  /api/task/user-submit-task?status=0                        -> pending tasks (+ description, rules)
GET  /api/profile                                               -> total_point (current quarter)
GET  /api/profile/point-history                                 -> penalty/reward ledger
POST /api/task/upload-photo           multipart path+photo       -> "tasks/1721_x.jpg"
POST /api/task/{id}/user-submit-task  {"files":["tasks/…"]}      -> submits
POST /api/task/{id}/user-submit-task/reason {"reason":"…"}       -> late submission explanation
```

A browser is only needed for the **social-media actions** (Like / Follow /
Subscribe) and the proof screenshot — not for auth, listing, or submitting.

---

## 1. Architecture

| Piece | Detail |
|---|---|
| Frontend | **Next.js 15 App Router** SPA at `https://admin.sistem-partisipasi.jovasoftware.id` |
| Backend | **Laravel** REST API at `https://api.sistem-partisipasi.jovasoftware.id/api` |
| API docs | Scribe reference at **`https://api.sistem-partisipasi.jovasoftware.id/docs`** — plain HTML, no auth. Also `…/docs/openapi.yaml` and `…/docs/collection.json` (Postman) |
| Auth | JWT RS256, `aud=1`, `sub=73`, valid ~1 year, sent as `Authorization: Bearer …` |
| Table UI | `react-data-table-component` (`.rdt_Table`, `.rdt_TableCell[data-column-id=N]`) |
| Mutations (web) | Next.js **server actions**: `signInAction`, `uploadProofAction`, `submitAction`, `AddReasonAction` — build hashes, change on every deploy |

The SPA happens to sign in through a server action and stores the JWT in a
non-httpOnly cookie `access_token`, but the same JWT is issued by
`POST /api/login`, so the cookie/server action is irrelevant to us.

## 2. Authentication — no browser

```bash
curl -X POST https://api.sistem-partisipasi.jovasoftware.id/api/login \
     -H 'Content-Type: application/json' -H 'Accept: application/json' \
     -d '{"email":"…","password":"…"}'
# -> {"status":true,"message":"Login Successful",
#     "data":{ "id":73, …, "accessToken":"eyJ0eXAiOiJKV1Qi…" }}
```

Implementation: `partisipasi/auth.py`

* `get_token()` → cached `artifacts/.token` if the JWT has > 3 days left,
  otherwise `POST /api/login` and cache. **No browser.**
* `login_with_browser()` is kept as a fallback and as the way to seed the
  persistent `./profile` with YouTube / Instagram / TikTok sessions.
* `python -m partisipasi login` refreshes the cached token.

## 3. Endpoints we use

| Path | Returns | Notes |
|---|---|---|
| `POST /login` | `data.accessToken` | JSON `{email,password}`; 200 on success |
| `GET /profile` | user + `total_point` | `total_point` = live total of the **open quarter** (dashboard "Current Points") |
| `GET /quarter-period/my-quarters` | `{quarters[], total_all_points}` | per-quarter snapshot (`total_point`, `rank`), only for quarters already calculated (`status=2`) |
| `GET /profile/point-history` | ledger rows | **already scoped to the caller**; `type` 1 = addition, 0 = reduction |
| `GET /announcement` | list | empty for this account |
| `GET /task/user-submit-task?status=X` | own task rows + embedded `task` | the dashboard / "My Task" list |
| `GET /task/{id}` | one task, flattened, + `user_submit_tasks[]` | task detail page data |
| `GET /dashboard/totals` | aggregate cards | location-wide numbers |
| `GET /modules` | menu items for the role | `Dashboard`, `Task` |
| `GET /task` | every task of the location (1088) | admin catalogue |
| `POST /task/upload-photo` | storage path `tasks/<ts>_name.jpg` | multipart `path` + `photo`; jpg/jpeg/png ≤ 10 MB |
| `POST /task/{id}/user-submit-task` | submit result | `{"files":["tasks/…"]}` — `files` required when `include_proof=1` |
| `POST /task/{id}/user-submit-task/reason` | reason result | `{"reason":"…"}` for late tasks |

Admin/editor-only endpoints also exist (`/task/user-submit-task/approve|reject`,
`/user/{id}/add-point`, `/quarter-period/{id}/calculate`, `/analytics/*`, …) —
listed in `docs/api/collection.json`.

### `status` filter on `/task/user-submit-task`

Filter applies to the user's own submission row:

| `status` | meaning | rows for this account |
|---|---|---|
| `0` | not submitted → **pending** | **48** |
| `1` | submitted, waiting review | 0 |
| `2` | approved / done | 480 |
| `3` | rejected | 0 |
| omitted | everything | 528 |

Gotcha: single-element *array* values (`[1]`, `[2]`) silently return the pending
set; use scalars (`0`, `2`) or multi-element arrays.

### Task row shape (trimmed)

```jsonc
{
  "id": 78408,              // user_submit_task id (per-user row)
  "task_id": 1110,          // task id  <- /my-task/<taskId>
  "status": 0,              // 0 pending, 1 review, 2 approved, 3 rejected
  "reason": null, "reason_status": null, "submit_date": null,
  "task": {
    "name": "CLOUDBANK: Tolong Like & Follow (Instagram)",
    "start_date": "2026-11-18 08:00:00",
    "end_date":   "2026-11-20 08:00:00",
    "include_proof": 1,     // 1 => proof image mandatory
    "status": 0,
    "description": "<p>… <a href=\"https://www.instagram.com/p/DfnphhpCKya/…\">Berikut</a> …</p>",
    "task_day_rule": {
      "day_diff": 2,
      "task_type": { "name": "Social Media" },
      "task_hour_rules": [
        { "min_hour": 0,  "max_hour": 12, "point": 2 },
        { "min_hour": 12, "max_hour": 24, "point": 1 },
        { "min_hour": 24, "max_hour": 48, "point": 0 }
      ]
    }
  },
  "user_submit_images": []  // max 8
}
```

## 4. Point economics (the important part)

`GET /profile/point-history` for this account returns **11 420 rows**, already
filtered to `user_id=73`:

| type | points | reason | rows |
|---|---|---|---|
| reduction | 1 | `Penalty for late submission of tasks` | 11 107 |
| addition | 0/1/2 | `Successfully submitted the task on time` | 250 |
| addition | 1–5 | `Reason approved, so the previously deducted points are added back` | 48 |
| addition | big | quarter/admin resets | 3 |

So the model is:

* **Per task, per day**, as long as it is not submitted after its deadline, you
  lose **1 point**. The penalties are written in daily batches (one row per
  expired task per day); e.g. 90 rows on `2026-06-28`.
* Submitting **within the first 12 h** after `start_date` earns **+2**, within
  24 h **+1**, within 48 h **0**, after the deadline the submission still needs a
  written reason — and if that reason is **approved**, the deducted points are
  **added back**.
* Quarter boundaries are snapshotted (`Q1 -56 #27`, `Q2 -4113 #29`,
  `Q3 -2893 #33`) and totals are periodically reset by the admins
  (`Total point reset to 0`).

Measured on 2026-11-18:

```
CURRENT POINT : -967
LEDGER        : net -953 = earned +10194 + penalties -11147
BURN RATE     : -41.1 points/day (last 7 days)
PENDING       : 48 (5 open, 43 expired)
STOP LOSS     : submitting the 43 expired tasks stops ~-43/day
```

That is the business case for the automation: **the account loses ~40 points a
day while the 43 expired tasks stay unsubmitted**, and every late submission
with an approved reason gives the deductions back.

## 5. Task catalogue snapshot (2026-11-18)

* 48 pending rows: **26 YouTube**, **20 Instagram**, **2 TikTok**.
* 5 open, 43 expired, 0 scheduled in the future.
* Platform comes from the `<a href>` in `description`
  (`instagram.com/p|reel`, `youtu.be`, `youtube.com/shorts`, `tiktok.com/@…/video`).
  Titles repeat the intent: *"Tolong Like & Follow"*, *"Help View Video"*,
  *"Subscribe & Help View Video"*, *"Follow, View & Like"*.
* One task can hold **two** URLs (task 930 = two TikTok videos) → iterate all
  links.
* The copy states the required action ("like **saja** kalau sudah follow",
  "jangan unfollow") → good input for the LLM planner.

## 6. Web submission flow (kept as fallback / for the agent)

Page `https://admin.sistem-partisipasi.jovasoftware.id/my-task/<taskId>`:

| Element | Selector |
|---|---|
| detail header | text `Detail Task` |
| dropzone | `div.border-dashed` (click, drag & drop, paste) |
| hidden input | `input[type=file][accept="image/*"][multiple]` |
| action button | `button.px-12` with text `Submit` (or `Mark As Done` if `include_proof=0`) |
| late dialog | `dialog#upload_reason_modal` → `textarea[name=reason]` → `button[type=submit]` |
| feedback | `react-toastify` toast, then redirect to `/my-task` |

The UI does: upload each image immediately (`uploadProofAction`) → `Submit`
(`submitAction`) or the reason dialog (`AddReasonAction`). Uploading alone does
**not** submit (`status` stays `0`, `submit_date` stays `null` — verified).
`partisipasi/submit.py` drives this, and is only needed when we want to *see*
the page (or if the REST endpoints change).

## 7. Gotchas

1. **Timestamps are mixed.** Naive strings (`"2026-11-18 08:00:00"`) are
   **Asia/Jakarta wall clock**; ISO strings ending in `Z` are UTC. Verified via
   `last_login` (naive) vs `updated_at` (UTC) for the same event. Getting this
   wrong shifts every countdown by 7 hours (`partisipasi.models.JAKARTA`).
2. **Session cookies do not survive** a persistent-profile restart → the JWT is
   injected as a cookie by `BrowserSession`, or just don't use a browser at all.
3. **Server-action ids change per deployment** → never hardcode them.
4. **Already-submitted tasks** (`status` 1/2) have no uploader in the UI; check
   the status before acting.
5. **`files` is required** by `user-submit-task` when `include_proof=1`
   (`400 The files field is required.`).
6. **TikTok** may throw a captcha (`#captcha-verify-container-main-page`) that
   only a human can solve.
7. **Instagram reels** behave better normalised to `/p/<shortcode>/`.
8. **YouTube** tasks sometimes require watch time: seek to the end
   (`video.currentTime = duration - 0.5`, `movie_player.seekTo`) before
   Like/Subscribe.

## 8. Automation shape

```
read   : PartisipasiAPI  -> pending tasks, point ledger, burn rate   (HTTP only)
plan   : LLM             -> turn the task copy into an action plan per platform
          instagram: open post -> Like -> Follow -> screenshot
          youtube  : open video -> watch/seek -> Like -> Subscribe -> screenshot
          tiktok   : open video -> Like -> Follow (captcha => hand off to human)
act    : Playwright      -> one persistent profile, human pacing, retries
submit : POST /api/task/upload-photo -> POST /api/task/{id}/user-submit-task
         (+ POST …/reason when the deadline passed)
log    : artifacts/run-<date>/tasks.json  (plan, actions, result, proof path)
```

Priority order the agent should follow:

1. **Open tasks with `points_if_done_now > 0`** — earn +2, must beat the 12 h
   window.
2. **Expired tasks ordered by `penalty_accrued`** — every submission stops a
   -1/day bleed and can get the deduction refunded if the reason is approved.
3. Skip nothing silently: log every task with the reason it was skipped.
