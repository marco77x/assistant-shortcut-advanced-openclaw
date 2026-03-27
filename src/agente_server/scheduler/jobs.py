from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable
from uuid import uuid4


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class AsyncJob:
    id: str
    sender_id: str
    channel: str
    prompt: str
    status: str  # queued | running | done | failed | canceled
    created_at: str
    started_at: str | None
    finished_at: str | None
    result_text: str | None
    result_route: str | None
    result_agent: str | None
    error: str | None


class JobsStore:
    def __init__(self, path: str = "data/jobs.json") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()

    @property
    def path(self) -> str:
        return str(self._path)

    async def create(self, sender_id: str, channel: str, prompt: str) -> AsyncJob:
        item = AsyncJob(
            id=uuid4().hex[:12],
            sender_id=sender_id.strip() or "job_user",
            channel=channel.strip() or "ui",
            prompt=prompt.strip(),
            status="queued",
            created_at=_utc_now_iso(),
            started_at=None,
            finished_at=None,
            result_text=None,
            result_route=None,
            result_agent=None,
            error=None,
        )
        async with self._lock:
            rows = self._read_raw()
            rows.append(asdict(item))
            self._write_raw(rows[-3000:])
        return item

    async def get(self, job_id: str) -> AsyncJob | None:
        async with self._lock:
            for row in self._read_raw():
                if str(row.get("id", "")) == job_id:
                    return self._parse_row(row)
        return None

    async def list_items(self, sender_id: str | None = None, limit: int = 20) -> list[AsyncJob]:
        safe_limit = max(1, min(200, int(limit)))
        out: list[AsyncJob] = []
        async with self._lock:
            for row in reversed(self._read_raw()):
                item = self._parse_row(row)
                if item is None:
                    continue
                if sender_id and item.sender_id != sender_id:
                    continue
                out.append(item)
                if len(out) >= safe_limit:
                    break
        return out

    async def claim_next(self) -> AsyncJob | None:
        async with self._lock:
            rows = self._read_raw()
            picked: AsyncJob | None = None
            for idx, row in enumerate(rows):
                if str(row.get("status", "")) != "queued":
                    continue
                row["status"] = "running"
                row["started_at"] = _utc_now_iso()
                row["error"] = None
                rows[idx] = row
                picked = self._parse_row(row)
                break
            if picked is not None:
                self._write_raw(rows)
            return picked

    async def complete(self, job_id: str, route: str, agent: str, result_text: str) -> AsyncJob | None:
        async with self._lock:
            rows = self._read_raw()
            out: AsyncJob | None = None
            for idx, row in enumerate(rows):
                if str(row.get("id", "")) != job_id:
                    continue
                row["status"] = "done"
                row["finished_at"] = _utc_now_iso()
                row["result_route"] = route
                row["result_agent"] = agent
                row["result_text"] = result_text
                row["error"] = None
                rows[idx] = row
                out = self._parse_row(row)
                break
            if out is not None:
                self._write_raw(rows)
            return out

    async def fail(self, job_id: str, error: str) -> AsyncJob | None:
        async with self._lock:
            rows = self._read_raw()
            out: AsyncJob | None = None
            for idx, row in enumerate(rows):
                if str(row.get("id", "")) != job_id:
                    continue
                row["status"] = "failed"
                row["finished_at"] = _utc_now_iso()
                row["error"] = error.strip()[:2000]
                rows[idx] = row
                out = self._parse_row(row)
                break
            if out is not None:
                self._write_raw(rows)
            return out

    async def cancel(self, job_id: str) -> tuple[bool, str]:
        async with self._lock:
            rows = self._read_raw()
            changed = False
            reason = "not_found"
            for idx, row in enumerate(rows):
                if str(row.get("id", "")) != job_id:
                    continue
                status = str(row.get("status", "queued"))
                if status == "queued":
                    row["status"] = "canceled"
                    row["finished_at"] = _utc_now_iso()
                    rows[idx] = row
                    changed = True
                    reason = "canceled"
                elif status == "running":
                    reason = "running_not_cancelable"
                else:
                    reason = "already_finished"
                break
            if changed:
                self._write_raw(rows)
            return changed, reason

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

    def _write_raw(self, rows: list[dict]) -> None:
        self._path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _parse_row(row: dict) -> AsyncJob | None:
        try:
            return AsyncJob(
                id=str(row.get("id", "")),
                sender_id=str(row.get("sender_id", "")),
                channel=str(row.get("channel", "")),
                prompt=str(row.get("prompt", "")),
                status=str(row.get("status", "queued")),
                created_at=str(row.get("created_at", "")),
                started_at=(str(row["started_at"]) if row.get("started_at") else None),
                finished_at=(str(row["finished_at"]) if row.get("finished_at") else None),
                result_text=(str(row["result_text"]) if row.get("result_text") else None),
                result_route=(str(row["result_route"]) if row.get("result_route") else None),
                result_agent=(str(row["result_agent"]) if row.get("result_agent") else None),
                error=(str(row["error"]) if row.get("error") else None),
            )
        except Exception:
            return None


class AsyncJobRunner:
    def __init__(
        self,
        store: JobsStore,
        execute_callback: Callable[[AsyncJob], Awaitable[dict]],
        notify_callback: Callable[[AsyncJob, bool, str], Awaitable[None]],
        tick_seconds: int = 2,
    ) -> None:
        self._store = store
        self._execute_callback = execute_callback
        self._notify_callback = notify_callback
        self._tick_seconds = max(1, int(tick_seconds))
        self._task: asyncio.Task | None = None
        self._stopping = False

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._loop(), name="async-jobs-runner")

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stopping:
            job = await self._store.claim_next()
            if job is None:
                await asyncio.sleep(self._tick_seconds)
                continue
            try:
                out = await self._execute_callback(job)
                route = str(out.get("route", "general"))
                agent = str(out.get("agent", "Assistant"))
                text = str(out.get("text", "")).strip()
                await self._store.complete(job.id, route=route, agent=agent, result_text=text)
                await self._notify_callback(job, True, text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = str(exc)
                await self._store.fail(job.id, err)
                await self._notify_callback(job, False, err)
