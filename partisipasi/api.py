"""Client for the Partisipasi REST API.

Everything (auth, task list, points, proof upload, submission) is plain HTTP -
no browser required.  Endpoints were taken from the live SPA traffic and then
confirmed against the Scribe reference at
`https://api.sistem-partisipasi.jovasoftware.id/docs` (`docs/openapi.yaml`).

Auth: `Authorization: Bearer <access_token>` (JWT, ~1 year, see auth.py).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import requests

from .auth import get_token
from .config import API_BASE
from .models import (
    Announcement,
    Ledger,
    Profile,
    QuarterInfo,
    TaskDetail,
    TaskItem,
    parse_ledger,
    parse_profile,
    parse_quarters,
    parse_task_detail,
    parse_task_list,
)

# upload-photo `path` value; the API also accepts "task-examples" (admin) and
# "penalties" (point reduction evidence) but members only need "tasks".
UPLOAD_DIR_TASK_SUBMIT = "tasks"


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str, path: str, payload: Any = None) -> None:
        super().__init__(f"{status} {path}: {message}")
        self.status = status
        self.message = message
        self.path = path
        self.payload = payload


@dataclass
class PartisipasiAPI:
    token: str | None = None
    timeout: int = 90
    _ledger: Ledger | None = field(default=None, init=False, repr=False)
    _session: requests.Session = field(default_factory=requests.Session, repr=False)

    def __post_init__(self) -> None:
        if not self.token:
            self.token = get_token()
        self._session.headers.update(
            {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        )

    # ------------------------------------------------------------------ http
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        files: Any = None,
        data: Any = None,
    ) -> Any:
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        for attempt in (1, 2):
            resp = self._session.request(
                method,
                f"{API_BASE}{path}",
                params=clean or None,
                json=json_body,
                files=files,
                data=data,
                timeout=self.timeout,
            )
            if resp.status_code in (401, 403) and attempt == 1:
                # token expired/revoked -> log in again once and replay
                self.token = get_token(force_login=True)
                self._session.headers["Authorization"] = f"Bearer {self.token}"
                continue
            return self._parse(resp, path)
        raise ApiError(0, "unreachable", path)

    @staticmethod
    def _parse(resp: requests.Response, path: str) -> Any:
        try:
            payload = resp.json() if resp.content else None
        except ValueError:
            payload = {"message": resp.text[:300]}
        if resp.status_code >= 400:
            message = ""
            if isinstance(payload, dict):
                message = payload.get("message") or payload.get("error") or ""
                errors = payload.get("errors")
                if errors:
                    message = f"{message} {json.dumps(errors, ensure_ascii=False)[:400]}"
            raise ApiError(resp.status_code, message or resp.text[:300], path, payload)
        if isinstance(payload, dict) and payload.get("status") is False:
            raise ApiError(resp.status_code, str(payload.get("message")), path, payload)
        return payload

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._request("GET", path, params=params)

    def _post(self, path: str, json_body: Any = None, files=None, data=None) -> Any:
        return self._request("POST", path, json_body=json_body, files=files, data=data)

    def _data(self, path: str, params: dict[str, Any] | None = None) -> Any:
        payload = self._get(path, params)
        return payload.get("data") if isinstance(payload, dict) else payload

    # ------------------------------------------------------------------ read
    def profile(self) -> Profile:
        """GET /profile - `total_point` is the live total for the open quarter."""
        return parse_profile(self._data("/profile"))

    def quarters(self) -> QuarterInfo:
        """GET /quarter-period/my-quarters"""
        return parse_quarters(self._data("/quarter-period/my-quarters"))

    def announcements(self) -> list[Announcement]:
        return [Announcement(**a) for a in (self._data("/announcement") or [])]

    def point_history(self) -> list[dict]:
        """GET /profile/point-history - the signed point ledger (already user-scoped)."""
        return self._data("/profile/point-history") or []

    def ledger(self) -> Ledger:
        """GET /profile/point-history -> the signed point ledger (penalties + rewards)."""
        if self._ledger is None:
            self._ledger = parse_ledger(self.point_history())
        return self._ledger

    def my_tasks(self, status: str | int | None = 0) -> list[TaskItem]:
        """GET /task/user-submit-task?status=...

        Filter semantics (verified live) apply to the *user's own submission*:
            0 pending · 1 waiting review · 2 approved · 3 rejected
        `None` returns every row (pending + history).
        """
        rows = self._data("/task/user-submit-task", {"status": status})
        return parse_task_list(rows or [])

    def pending_tasks(self) -> list[TaskItem]:
        return self.my_tasks(0)

    def task_detail(self, task_id: int) -> TaskDetail:
        return parse_task_detail(self._data(f"/task/{task_id}"))

    # ----------------------------------------------------------------- write
    def upload_photo(
        self, photo: Path | str, directory: str = UPLOAD_DIR_TASK_SUBMIT
    ) -> str:
        """POST /task/upload-photo (multipart) -> storage path like "tasks/1721_x.jpg".

        `directory` must be one of "tasks" (submit proof), "task-examples",
        "penalties".  jpg/jpeg/png, max 10MB.
        """
        photo = Path(photo)
        if not photo.exists():
            raise FileNotFoundError(photo)
        if photo.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            raise ValueError(f"unsupported proof format: {photo.suffix} (jpg/jpeg/png only)")
        if photo.stat().st_size > 10 * 1024 * 1024:
            raise ValueError(f"proof larger than 10MB: {photo}")

        payload = self._post(
            "/task/upload-photo",
            data={"path": directory},
            files={"photo": (photo.name, photo.read_bytes(), "image/" + photo.suffix.lstrip(".").replace("jpg", "jpeg"))},
        )
        data = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(data, dict):
            for key in ("path", "file", "link", "url"):
                if data.get(key):
                    return str(data[key])
        if isinstance(data, str):
            return data
        raise ApiError(200, f"unexpected upload response: {payload}", "/task/upload-photo", payload)

    def upload_photos(
        self, photos: Sequence[Path | str], directory: str = UPLOAD_DIR_TASK_SUBMIT
    ) -> list[str]:
        return [self.upload_photo(p, directory) for p in photos]

    def submit_task(self, task_id: int, files: Sequence[str] | None = None) -> dict:
        """POST /task/{id}/user-submit-task -> marks the task as submitted.

        `files` are the storage paths returned by :meth:`upload_photo`.
        """
        body: dict[str, Any] = {}
        if files:
            body["files"] = list(files)
        payload = self._post(f"/task/{task_id}/user-submit-task", json_body=body)
        return payload if isinstance(payload, dict) else {"status": True, "data": payload}

    def submit_reason(self, task_id: int, reason: str) -> dict:
        """POST /task/{id}/user-submit-task/reason - required for late submissions."""
        payload = self._post(
            f"/task/{task_id}/user-submit-task/reason", json_body={"reason": reason}
        )
        return payload if isinstance(payload, dict) else {"status": True, "data": payload}

    def submit_with_proof(
        self,
        task_id: int,
        proofs: Sequence[Path | str] = (),
        *,
        reason: str | None = None,
    ) -> dict:
        """Full submit flow: upload proofs, submit, and handle the late-task reason.

        Returns a small report dict (also handy for the run log).
        """
        report: dict[str, Any] = {"task_id": task_id, "uploaded": [], "submitted": False}
        if proofs:
            report["uploaded"] = self.upload_photos(proofs)

        try:
            report["submit_response"] = self.submit_task(task_id, report["uploaded"])
            report["submitted"] = True
        except ApiError as e:
            report["submit_error"] = str(e)
            # late tasks: the API refuses the submission until a reason is provided
            if reason is None:
                return report
            report["reason_response"] = self.submit_reason(task_id, reason)
            report["submit_response"] = self.submit_task(task_id, report["uploaded"])
            report["submitted"] = True

        return report
