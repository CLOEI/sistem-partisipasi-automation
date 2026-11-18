"""Proof upload + submission through the web UI.

Why the UI and not the API: submitting is implemented as Next.js **server
actions** (`uploadProofAction`, `submitAction`, `AddReasonAction`) whose ids are
build hashes that change on every deployment.  Driving the real form is the only
stable option - and it is also what the LLM browser agent will do later.

Verified DOM contract (task detail page `/my-task/<taskId>`):

    input[type=file][accept="image/*"][multiple]   hidden dropzone input
    div.border-dashed                               dropzone (click / drag / paste)
    button.px-12 (text "Submit" | "Mark As Done")   action button (bottom right)
    dialog#upload_reason_modal                      late-submission dialog
        textarea[name=reason]                       explanation field
        button (text "Submit")                      dialog confirm (type=submit)
    .react-toastify / toast text                    result feedback

Rules observed in the client bundle:
  * `task.include_proof == 1` -> at least one image is required ("Please upload a proof")
  * max 8 images per submission
  * if `end_date < now` the click opens `#upload_reason_modal` instead of submitting;
    the reason is sent through `AddReasonAction`
  * submission status 1/2 hides the uploader entirely (already submitted/reviewed)
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from playwright.sync_api import Page

from .config import WEB_BASE

MAX_IMAGES = 8
UPLOAD_TIMEOUT_MS = 120_000
SUBMIT_TIMEOUT_MS = 60_000

FILE_INPUT = 'input[type="file"][accept="image/*"]'
DROPZONE = "div.border-dashed"
ACTION_BUTTON = "button.px-12:visible"
REASON_DIALOG = "#upload_reason_modal"
REASON_TEXTAREA = "#upload_reason_modal textarea[name='reason']"
TOAST = ".Toastify__toast"


@dataclass
class SubmitResult:
    ok: bool
    message: str
    expired_dialog: bool = False
    uploaded: int = 0


def open_task(page: Page, task_id: int, timeout: int = 60_000) -> None:
    page.goto(f"{WEB_BASE}/my-task/{task_id}", wait_until="domcontentloaded", timeout=timeout)
    page.wait_for_selector("text=Detail Task", timeout=timeout)
    # the page fetches /task/{id} client-side; the uploader only renders afterwards
    page.wait_for_timeout(1200)


def _thumbnail_count(page: Page) -> int:
    return page.locator(f"{DROPZONE} ~ div img, img[alt='img']").count()


def _wait_uploads_settled(page: Page, timeout_ms: int = UPLOAD_TIMEOUT_MS) -> None:
    """Wait until no upload spinner (bg-white/60 overlay) is left."""
    page.wait_for_function(
        """() => !document.querySelector('div.absolute.top-0.left-0.w-full.h-full.bg-white\\\\/60, .animate-spin.h-6')""",
        timeout=timeout_ms,
    )


def upload_proofs(page: Page, files: Sequence[Path | str]) -> int:
    """Attach proof image(s) through the hidden dropzone input. Returns count attached."""
    files = [Path(f) for f in files]
    missing = [f for f in files if not f.exists()]
    if missing:
        raise FileNotFoundError(f"proof file(s) not found: {missing}")
    if len(files) > MAX_IMAGES:
        files = files[:MAX_IMAGES]

    before = _thumbnail_count(page)
    page.set_input_files(FILE_INPUT, [str(f) for f in files])

    # each image is uploaded immediately via uploadProofAction -> wait for thumbnails
    page.wait_for_function(
        f"() => document.querySelectorAll(\"img[alt='img']\").length >= {before + len(files)}",
        timeout=UPLOAD_TIMEOUT_MS,
    )
    _wait_uploads_settled(page)
    return len(files)


def _toast_text(page: Page, timeout_ms: int = 15_000) -> str | None:
    try:
        page.wait_for_selector(TOAST, timeout=timeout_ms)
        return (page.locator(TOAST).last.inner_text() or "").strip()
    except Exception:
        return None


def submit(
    page: Page,
    *,
    reason: str | None = None,
    dry_run: bool = False,
) -> SubmitResult:
    """Click the submit action of an already-open task page.

    With ``dry_run`` we stop right after the click decision, i.e. never press the
    final submit - useful to validate the flow without touching account state.
    """
    button = page.locator(ACTION_BUTTON).last
    label = (button.inner_text() or "").strip()

    if dry_run:
        return SubmitResult(
            ok=True,
            message=f"dry-run: found action button '{label}'",
            uploaded=_thumbnail_count(page),
        )

    button.click()

    # late submissions route through the "Task Expired" dialog
    expired = False
    try:
        page.wait_for_selector(f"{REASON_DIALOG}[open]", timeout=5_000)
        expired = True
    except Exception:
        expired = False

    if expired:
        page.fill(REASON_TEXTAREA, reason or "-")
        page.locator(f"{REASON_DIALOG} button[type=submit]").first.click()

    # success = toast + redirect back to /my-task
    message = None
    try:
        page.wait_for_url("**/my-task", timeout=SUBMIT_TIMEOUT_MS)
    except Exception:
        message = _toast_text(page, timeout_ms=5_000)
        return SubmitResult(False, message or "no redirect after submit", expired)

    message = _toast_text(page, timeout_ms=5_000) or "submitted"
    return SubmitResult(True, message, expired)


def submit_task(
    page: Page,
    task_id: int,
    proofs: Sequence[Path | str] = (),
    *,
    reason: str | None = None,
    dry_run: bool = False,
) -> SubmitResult:
    open_task(page, task_id)
    uploaded = 0
    if proofs:
        uploaded = upload_proofs(page, proofs)
    result = submit(page, reason=reason, dry_run=dry_run)
    result.uploaded = max(result.uploaded, uploaded)
    return result
