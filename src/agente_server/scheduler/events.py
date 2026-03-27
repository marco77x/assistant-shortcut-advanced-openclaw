from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable
from uuid import uuid4
from zoneinfo import ZoneInfo


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _fmt_dt(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _safe_zone(name: str | None) -> ZoneInfo:
    raw = (name or "").strip() or "UTC"
    try:
        return ZoneInfo(raw)
    except Exception:
        return ZoneInfo("UTC")


@dataclass
class EventJob:
    id: str
    name: str
    schedule_type: str  # interval | daily
    every_minutes: int | None
    daily_time: str | None  # HH:MM
    weekdays: list[int] | None  # 0=Mon ... 6=Sun
    timezone: str
    prompt: str
    sender_id: str
    channel: str
    enabled: bool
    created_at: str
    last_run_at: str | None
    next_run_at: str


@dataclass
class EventRun:
    id: str
    event_id: str
    event_name: str
    started_at: str
    finished_at: str
    status: str  # success | failed
    error: str | None


class EventStore:
    def __init__(self, path: str = "data/events.json") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> str:
        return str(self._path)

    def list_jobs(self) -> list[EventJob]:
        data = self._read_raw()
        out: list[EventJob] = []
        for row in data:
            try:
                weekdays_raw = row.get("weekdays")
                weekdays = None
                if isinstance(weekdays_raw, list):
                    weekdays = [int(x) for x in weekdays_raw if str(x).isdigit() and 0 <= int(x) <= 6]
                    weekdays = sorted(list(set(weekdays))) if weekdays else None

                out.append(
                    EventJob(
                        id=str(row.get("id", "")),
                        name=str(row.get("name", "")),
                        schedule_type=str(row.get("schedule_type", "interval")),
                        every_minutes=(int(row["every_minutes"]) if row.get("every_minutes") is not None else None),
                        daily_time=(str(row["daily_time"]) if row.get("daily_time") else None),
                        weekdays=weekdays,
                        timezone=str(row.get("timezone", "UTC") or "UTC"),
                        prompt=str(row.get("prompt", "")),
                        sender_id=str(row.get("sender_id", "event_user")),
                        channel=str(row.get("channel", "event")),
                        enabled=bool(row.get("enabled", True)),
                        created_at=str(row.get("created_at", "")),
                        last_run_at=(str(row["last_run_at"]) if row.get("last_run_at") else None),
                        next_run_at=str(row.get("next_run_at", "")),
                    )
                )
            except Exception:
                continue
        return [x for x in out if x.id and x.prompt and x.next_run_at]

    def create_job(
        self,
        name: str,
        schedule_type: str,
        every_minutes: int | None,
        daily_time: str | None,
        weekdays: list[int] | None,
        timezone_name: str,
        prompt: str,
        sender_id: str,
        channel: str,
    ) -> EventJob:
        now_utc = _utc_now()
        schedule_type = schedule_type.strip().lower()
        if schedule_type not in {"interval", "daily"}:
            raise ValueError("invalid schedule_type")
        if not prompt.strip():
            raise ValueError("prompt mancante")

        zone = _safe_zone(timezone_name)
        now_local = now_utc.astimezone(zone)
        zone_name = getattr(zone, "key", "UTC")

        wd = None
        if weekdays:
            wd = sorted(list(set(int(x) for x in weekdays if 0 <= int(x) <= 6)))
            if not wd:
                wd = None

        if schedule_type == "interval":
            if every_minutes is None or every_minutes < 1:
                raise ValueError("invalid every_minutes")
            next_local = now_local + timedelta(minutes=every_minutes)
        else:
            if not daily_time or len(daily_time.split(":")) != 2:
                raise ValueError("invalid daily_time (HH:MM)")
            hh, mm = daily_time.split(":", 1)
            next_local = self._next_daily_occurrence(now_local, int(hh), int(mm), wd)

        item = EventJob(
            id=uuid4().hex[:10],
            name=name.strip() or "Event",
            schedule_type=schedule_type,
            every_minutes=every_minutes,
            daily_time=daily_time,
            weekdays=wd,
            timezone=zone_name,
            prompt=prompt.strip(),
            sender_id=sender_id.strip() or "event_user",
            channel=channel.strip() or "event",
            enabled=True,
            created_at=_fmt_dt(now_utc),
            last_run_at=None,
            next_run_at=_fmt_dt(next_local.astimezone(timezone.utc)),
        )

        jobs = self.list_jobs()
        jobs.append(item)
        self._write_jobs(jobs)
        return item

    def delete_job(self, job_id: str) -> bool:
        target = job_id.strip()
        if not target:
            return False
        jobs = self.list_jobs()
        new_jobs = [x for x in jobs if x.id != target]
        if len(new_jobs) == len(jobs):
            return False
        self._write_jobs(new_jobs)
        return True

    def toggle_job(self, job_id: str, enabled: bool) -> EventJob | None:
        jobs = self.list_jobs()
        out: list[EventJob] = []
        found: EventJob | None = None
        now_utc = _utc_now()
        for j in jobs:
            if j.id == job_id:
                j.enabled = enabled
                if enabled:
                    j.next_run_at = _fmt_dt(self._compute_next_run(j, now_utc))
                found = j
            out.append(j)
        if found is None:
            return None
        self._write_jobs(out)
        return found

    def mark_run(self, job_id: str, when_utc: datetime) -> EventJob | None:
        jobs = self.list_jobs()
        out: list[EventJob] = []
        found: EventJob | None = None
        for j in jobs:
            if j.id == job_id:
                j.last_run_at = _fmt_dt(when_utc)
                j.next_run_at = _fmt_dt(self._compute_next_run(j, when_utc))
                found = j
            out.append(j)
        if found is None:
            return None
        self._write_jobs(out)
        return found

    def due_jobs(self, when_utc: datetime | None = None) -> list[EventJob]:
        now = when_utc or _utc_now()
        out: list[EventJob] = []
        for j in self.list_jobs():
            if not j.enabled:
                continue
            try:
                due_at = _parse_dt(j.next_run_at)
            except Exception:
                continue
            if due_at <= now:
                out.append(j)
        return out

    def _compute_next_run(self, job: EventJob, base_utc: datetime) -> datetime:
        zone = _safe_zone(job.timezone)
        base_local = base_utc.astimezone(zone)

        if job.schedule_type == "interval":
            step = max(1, int(job.every_minutes or 1))
            next_local = base_local + timedelta(minutes=step)
            return next_local.astimezone(timezone.utc)

        hh, mm = (job.daily_time or "09:00").split(":", 1)
        next_local = self._next_daily_occurrence(base_local, int(hh), int(mm), job.weekdays)
        return next_local.astimezone(timezone.utc)

    @staticmethod
    def _next_daily_occurrence(base_local: datetime, hh: int, mm: int, weekdays: list[int] | None) -> datetime:
        target = base_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        allowed = set(weekdays or [])

        for day_shift in range(0, 8):
            candidate = target + timedelta(days=day_shift)
            if day_shift == 0 and candidate <= base_local:
                continue
            if allowed and candidate.weekday() not in allowed:
                continue
            return candidate

        # Fallback unreachable in practice.
        return target + timedelta(days=1)

    def _read_raw(self) -> list[dict]:
        if not self._path.exists():
            return []
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                return [x for x in payload if isinstance(x, dict)]
        except Exception:
            return []
        return []

    def _write_jobs(self, jobs: list[EventJob]) -> None:
        self._path.write_text(json.dumps([asdict(x) for x in jobs], ensure_ascii=False, indent=2), encoding="utf-8")


class EventRunsStore:
    def __init__(self, path: str = "data/events_runs.json") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> str:
        return str(self._path)

    def append(self, run: EventRun) -> None:
        rows = self._read_raw()
        rows.append(asdict(run))
        # Keep tail to avoid unlimited growth.
        rows = rows[-2000:]
        self._path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_runs(self, limit: int = 100, event_id: str | None = None) -> list[EventRun]:
        rows = self._read_raw()
        out: list[EventRun] = []
        for row in reversed(rows):
            if event_id and str(row.get("event_id", "")) != event_id:
                continue
            try:
                out.append(
                    EventRun(
                        id=str(row.get("id", "")),
                        event_id=str(row.get("event_id", "")),
                        event_name=str(row.get("event_name", "")),
                        started_at=str(row.get("started_at", "")),
                        finished_at=str(row.get("finished_at", "")),
                        status=str(row.get("status", "failed")),
                        error=(str(row["error"]) if row.get("error") else None),
                    )
                )
            except Exception:
                continue
            if len(out) >= max(1, limit):
                break
        return out

    def _read_raw(self) -> list[dict]:
        if not self._path.exists():
            return []
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                return [x for x in payload if isinstance(x, dict)]
        except Exception:
            return []
        return []


class EventScheduler:
    def __init__(
        self,
        store: EventStore,
        runs_store: EventRunsStore,
        callback: Callable[[EventJob], Awaitable[None]],
        tick_seconds: int = 20,
    ) -> None:
        self._store = store
        self._runs_store = runs_store
        self._callback = callback
        self._tick_seconds = max(5, int(tick_seconds))
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop(), name="event-scheduler")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass

    async def run_now(self, job_id: str) -> tuple[bool, str | None]:
        target = next((x for x in self._store.list_jobs() if x.id == job_id), None)
        if target is None:
            return False, "event not found"
        ok, err = await self._execute_job(target)
        self._store.mark_run(target.id, _utc_now())
        return ok, err

    async def _loop(self) -> None:
        while True:
            due = self._store.due_jobs(_utc_now())
            for job in due:
                try:
                    await self._execute_job(job)
                finally:
                    self._store.mark_run(job.id, _utc_now())
            await asyncio.sleep(self._tick_seconds)

    async def _execute_job(self, job: EventJob) -> tuple[bool, str | None]:
        started = _utc_now()
        status = "success"
        error = None
        try:
            await self._callback(job)
        except Exception as exc:
            status = "failed"
            error = str(exc)

        finished = _utc_now()
        run = EventRun(
            id=uuid4().hex[:12],
            event_id=job.id,
            event_name=job.name,
            started_at=_fmt_dt(started),
            finished_at=_fmt_dt(finished),
            status=status,
            error=error,
        )
        self._runs_store.append(run)
        return status == "success", error
