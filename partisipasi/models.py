"""Domain models + parsers for the Partisipasi API payloads.

Every parser is defensive: the API is a Laravel app that occasionally adds or
drops keys, so we never index blindly.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any
from urllib.parse import urlparse

DATE_FMT = "%Y-%m-%d %H:%M:%S"
# The API mixes two formats: naive strings ("2026-11-18 08:00:00") are Asia/Jakarta
# wall-clock time, ISO strings ending in Z are UTC. Verified against /profile
# last_login vs updated_at for the same event.
JAKARTA = timezone(timedelta(hours=7), "WIB")


class Platform(str, Enum):
    INSTAGRAM = "instagram"
    YOUTUBE = "youtube"
    TIKTOK = "tiktok"
    FACEBOOK = "facebook"
    X = "x"
    UNKNOWN = "unknown"

    @classmethod
    def from_url(cls, url: str) -> "Platform":
        host = urlparse(url).netloc.lower().removeprefix("www.")
        if "instagram.com" in host:
            return cls.INSTAGRAM
        if host in ("youtu.be", "youtube.com", "m.youtube.com", "music.youtube.com"):
            return cls.YOUTUBE
        if "tiktok.com" in host:
            return cls.TIKTOK
        if "facebook.com" in host or "fb.watch" in host:
            return cls.FACEBOOK
        if host in ("x.com", "twitter.com"):
            return cls.X
        return cls.UNKNOWN


# ---------------------------------------------------------------- primitives
def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:19], DATE_FMT).replace(tzinfo=JAKARTA)
    except ValueError:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None


def strip_tags(fragment: str | None) -> str:
    if not fragment:
        return ""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>|</p>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).replace("\u00a0", " ")
    return re.sub(r"[ \t]+", " ", text).strip()


def extract_links(fragment: str | None) -> list[str]:
    if not fragment:
        return []
    links = [html.unescape(u) for u in re.findall(r'href="([^"]+)"', fragment, flags=re.I)]
    # plain-text URLs that were not wrapped in <a>
    text = html.unescape(re.sub(r"<[^>]+>", " ", fragment))
    links += re.findall(r"https?://[^\s<>\"]+", text)
    seen: list[str] = []
    for link in links:
        link = link.rstrip(").,'\"")
        if link not in seen:
            seen.append(link)
    return seen


# ------------------------------------------------------------------- records
@dataclass
class HourRule:
    min_hour: int
    max_hour: int
    point: int


@dataclass
class Announcement:
    id: int
    title: str | None = None
    description: str | None = None
    raw: dict = field(default_factory=dict)

    def __init__(self, **kw: Any) -> None:
        self.raw = kw
        self.id = int(kw.get("id") or 0)
        self.title = kw.get("title")
        self.description = kw.get("description")


@dataclass
class Profile:
    id: int
    name: str
    email: str
    role: str
    location: str
    total_point: int
    instagram: str | None
    mobile_phone: str | None
    last_login: datetime | None
    raw: dict = field(default_factory=dict)


@dataclass
class QuarterSnapshot:
    quarter_id: int
    name: str
    start: datetime | None
    end: datetime | None
    status: int
    total_point: int | None
    rank: int | None
    raw: dict = field(default_factory=dict)


@dataclass
class QuarterInfo:
    quarters: list[QuarterSnapshot]
    total_all_points: int

    @property
    def current_quarter_name(self) -> str | None:
        """Name of the quarter we are in right now.

        /quarter-period/my-quarters only returns quarters that already have a
        snapshot, so the open quarter may be missing. We therefore derive it
        from today's date and the location suffix, falling back to the newest
        known quarter.
        """
        suffix = ""
        if self.quarters:
            match = re.search(r"\(([^)]+)\)\s*$", self.quarters[-1].name)
            suffix = f" ({match.group(1)})" if match else ""
        now = datetime.now(JAKARTA)
        expected = f"Q{(now.month - 1) // 3 + 1} {now.year}{suffix}"
        if any(q.name == expected for q in self.quarters):
            return expected
        new_quarter = [q for q in self.quarters if q.status != 2]
        if new_quarter:
            return new_quarter[-1].name
        return f"{expected} (no snapshot yet)"

    @property
    def closed(self) -> list["QuarterSnapshot"]:
        return [q for q in self.quarters if q.status == 2]


@dataclass
class TaskItem:
    """One row from GET /task/user-submit-task."""

    submission_id: int
    task_id: int
    submission_status: int
    task_status: int
    name: str
    description_html: str
    start_date: datetime | None
    end_date: datetime | None
    include_proof: bool
    task_type: str | None
    day_diff: int | None
    hour_rules: list[HourRule]
    reason: str | None
    reason_status: str | None
    submit_date: datetime | None
    proof_images: list[str]
    raw: dict = field(default_factory=dict)

    # ------------------------------------------------------------- derived
    @property
    def urls(self) -> list[str]:
        return extract_links(self.description_html)

    @property
    def platforms(self) -> list[Platform]:
        out: list[Platform] = []
        for url in self.urls:
            p = Platform.from_url(url)
            if p not in out:
                out.append(p)
        if not out:
            lowered = self.name.lower()
            for p, hints in (
                (Platform.INSTAGRAM, ("instagram", "ig")),
                (Platform.YOUTUBE, ("youtube", "video")),
                (Platform.TIKTOK, ("tiktok",)),
            ):
                if any(h in lowered for h in hints):
                    out.append(p)
        return out

    @property
    def primary_platform(self) -> Platform:
        plats = self.platforms
        return plats[0] if plats else Platform.UNKNOWN

    def hours_since_start(self, now: datetime | None = None) -> float | None:
        if not self.start_date:
            return None
        now = now or datetime.now(JAKARTA)
        return (now - self.start_date).total_seconds() / 3600

    def hours_left(self, now: datetime | None = None) -> float | None:
        if not self.end_date:
            return None
        now = now or datetime.now(JAKARTA)
        return (self.end_date - now).total_seconds() / 3600

    @property
    def is_expired(self) -> bool:
        left = self.hours_left()
        return left is not None and left < 0

    @property
    def is_open(self) -> bool:
        """Task is live: start_date <= now <= end_date."""
        if not self.start_date or not self.end_date:
            return False
        now = datetime.now(JAKARTA)
        return self.start_date <= now <= self.end_date

    def points_if_done_now(self, now: datetime | None = None) -> int | None:
        """Look up the hour-rule bucket; None when the task window already closed.

        The rules decay: e.g. 0-12h = 2 points, 12-24h = 1, 24-48h = 0. So doing
        a task the moment it opens is worth more than doing it later.
        """
        if self.is_expired:
            return None
        elapsed = self.hours_since_start(now)
        if elapsed is None or not self.hour_rules:
            return None
        for rule in self.hour_rules:
            if rule.min_hour <= elapsed < rule.max_hour:
                return rule.point
        return self.hour_rules[-1].point

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "submission_id": self.submission_id,
            "name": self.name,
            "task_type": self.task_type,
            "submission_status": self.submission_status,
            "task_status": self.task_status,
            "start_date": self.start_date.isoformat() if self.start_date else None,
            "end_date": self.end_date.isoformat() if self.end_date else None,
            "hours_left": round(self.hours_left(), 2) if self.hours_left() is not None else None,
            "is_open": self.is_open,
            "is_expired": self.is_expired,
            "points_if_done_now": self.points_if_done_now(),
            "include_proof": self.include_proof,
            "platforms": [p.value for p in self.platforms],
            "urls": self.urls,
            "description_text": strip_tags(self.description_html),
            "reason": self.reason,
            "reason_status": self.reason_status,
            "proof_images": self.proof_images,
        }


@dataclass
class TaskDetail:
    task: TaskItem
    progress_rate: float
    completed_count: int
    total_submitters: int
    task_images: list[str]
    raw: dict = field(default_factory=dict)


# ------------------------------------------------------------------- parsers
def parse_hour_rules(task_day_rule: dict | None) -> list[HourRule]:
    rules = (task_day_rule or {}).get("task_hour_rules") or []
    return [
        HourRule(
            min_hour=int(r.get("min_hour") or 0),
            max_hour=int(r.get("max_hour") or 0),
            point=int(r.get("point") or 0),
        )
        for r in rules
    ]


def parse_profile(data: dict) -> Profile:
    return Profile(
        id=int(data.get("id") or 0),
        name=data.get("name") or "",
        email=data.get("email") or "",
        role=(data.get("role") or {}).get("name") or "",
        location=(data.get("location") or {}).get("name") or "",
        total_point=int(data.get("total_point") or 0),
        instagram=data.get("instagram"),
        mobile_phone=data.get("mobile_phone"),
        last_login=parse_dt(data.get("last_login")),
        raw=data,
    )


def parse_quarters(data: dict) -> QuarterInfo:
    quarters: list[QuarterSnapshot] = []
    for q in data.get("quarters") or []:
        snaps = q.get("snapshots") or []
        snap = snaps[0] if snaps else {}
        quarters.append(
            QuarterSnapshot(
                quarter_id=int(q.get("id") or 0),
                name=q.get("name") or "",
                start=parse_dt(q.get("start_date")),
                end=parse_dt(q.get("end_date")),
                status=int(q.get("status") or 0),
                total_point=snap.get("total_point"),
                rank=snap.get("rank"),
                raw=q,
            )
        )
    return QuarterInfo(quarters=quarters, total_all_points=int(data.get("total_all_points") or 0))


def parse_task_item(row: dict) -> TaskItem:
    task = row.get("task") or {}
    rule = task.get("task_day_rule") or {}
    images = [
        (img.get("file_storage") or {}).get("link")
        for img in (row.get("user_submit_images") or [])
        if (img.get("file_storage") or {}).get("link")
    ]
    return TaskItem(
        submission_id=int(row.get("id") or 0),
        task_id=int(row.get("task_id") or task.get("id") or 0),
        submission_status=int(row.get("status") or 0),
        task_status=int(task.get("status") or 0),
        name=task.get("name") or "",
        description_html=task.get("description") or "",
        start_date=parse_dt(task.get("start_date")),
        end_date=parse_dt(task.get("end_date")),
        include_proof=bool(int(task.get("include_proof") or 0)),
        task_type=(rule.get("task_type") or {}).get("name"),
        day_diff=rule.get("day_diff"),
        hour_rules=parse_hour_rules(rule),
        reason=row.get("reason"),
        reason_status=row.get("reason_status"),
        submit_date=parse_dt(row.get("submit_date")),
        proof_images=[i for i in images if i],
        raw=row,
    )


def parse_task_list(rows: list[dict]) -> list[TaskItem]:
    return [parse_task_item(r) for r in rows]


def parse_task_detail(data: dict) -> TaskDetail:
    # detail payload flattens the task and nests the user's own submission(s)
    submissions = data.get("user_submit_tasks") or []
    first = submissions[0] if submissions else {}
    merged = dict(first)
    merged["task"] = {k: v for k, v in data.items() if k not in ("user_submit_tasks",)}
    merged.setdefault("task_id", data.get("id"))
    merged.setdefault("status", first.get("status", 0))
    return TaskDetail(
        task=parse_task_item(merged),
        progress_rate=float(data.get("progress_rate") or 0),
        completed_count=int(data.get("completed_tasks_count") or 0),
        total_submitters=int(data.get("user_submit_tasks_count") or 0),
        task_images=[
            (img.get("link") or (img.get("file_storage") or {}).get("link") or "")
            for img in (data.get("task_images") or [])
        ],
        raw=data,
    )


# ------------------------------------------------------------- point ledger
@dataclass
class LedgerEntry:
    """One row of GET /profile/point-history.

    `type` 1 = addition, 0 = reduction.  The reason string is human written by
    the backend, e.g. "Penalty for late submission of tasks" (-1 per day per
    task still not submitted) or "Reason approved, so the previously deducted
    point is returned".
    """

    id: int
    user_id: int
    task_id: int | None
    point: int
    type: int
    reason: str
    created_at: datetime | None
    task_name: str | None = None
    raw: dict = field(default_factory=dict)

    @property
    def signed(self) -> int:
        return self.point if self.type == 1 else -self.point

    @property
    def is_penalty(self) -> bool:
        return self.type == 0


@dataclass
class Ledger:
    entries: list[LedgerEntry]

    # ---------------------------------------------------------------- sums
    @property
    def net(self) -> int:
        return sum(e.signed for e in self.entries)

    @property
    def penalty_total(self) -> int:
        return sum(-e.signed for e in self.entries if e.is_penalty)

    @property
    def earned_total(self) -> int:
        return sum(e.signed for e in self.entries if not e.is_penalty)

    def penalty_by_task(self) -> dict[int, int]:
        """How many points each task has cost so far (positive number)."""
        out: dict[int, int] = {}
        for e in self.entries:
            if e.is_penalty and e.task_id:
                out[e.task_id] = out.get(e.task_id, 0) + e.point
        return out

    def burn_per_day(self, days: int = 7, now: datetime | None = None) -> float:
        """Average penalty points lost per day over the recent window."""
        now = now or datetime.now(JAKARTA)
        since = now - timedelta(days=days)
        recent = [
            e for e in self.entries if e.is_penalty and e.created_at and e.created_at >= since
        ]
        return sum(e.point for e in recent) / days



def parse_ledger(rows: list[dict]) -> Ledger:
    entries = []
    for r in rows:
        entries.append(
            LedgerEntry(
                id=int(r.get("id") or 0),
                user_id=int(r.get("user_id") or 0),
                task_id=r.get("task_id"),
                point=int(r.get("point") or 0),
                type=int(r.get("type") or 0),
                reason=r.get("reason") or "",
                created_at=parse_dt(r.get("created_at")),
                task_name=(r.get("task") or {}).get("name"),
                raw=r,
            )
        )
    entries.sort(key=lambda e: e.created_at or datetime.min.replace(tzinfo=JAKARTA), reverse=True)
    return Ledger(entries=entries)
