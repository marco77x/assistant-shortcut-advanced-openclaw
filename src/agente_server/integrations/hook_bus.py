from __future__ import annotations

import asyncio
import json
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable
from uuid import uuid4


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class HookEvent:
    id: str
    event_type: str
    created_at: str
    sender_id: str
    channel: str
    route: str
    agent: str
    status: str
    payload: dict


@dataclass
class WebhookEndpoint:
    id: str
    name: str
    event_types: list[str]
    url: str
    method: str
    headers: dict[str, str]
    timeout_seconds: int
    retries: int
    enabled: bool
    created_at: str
    last_sent_at: str | None
    last_error: str | None


class HookEventsStore:
    def __init__(self, path: str = "data/hook_events.json") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()

    @property
    def path(self) -> str:
        return str(self._path)

    async def append(self, event: HookEvent) -> None:
        async with self._lock:
            rows = self._read_raw()
            rows.append(asdict(event))
            rows = rows[-5000:]
            self._write_raw(rows)

    async def list_events(self, limit: int = 100, event_type: str | None = None) -> list[HookEvent]:
        out: list[HookEvent] = []
        safe_limit = max(1, min(1000, int(limit)))
        async with self._lock:
            rows = self._read_raw()
        for row in reversed(rows):
            if event_type and str(row.get("event_type", "")) != event_type:
                continue
            item = self._parse_event(row)
            if item is None:
                continue
            out.append(item)
            if len(out) >= safe_limit:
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

    def _write_raw(self, rows: list[dict]) -> None:
        self._path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _parse_event(row: dict) -> HookEvent | None:
        try:
            return HookEvent(
                id=str(row.get("id", "")),
                event_type=str(row.get("event_type", "")),
                created_at=str(row.get("created_at", "")),
                sender_id=str(row.get("sender_id", "")),
                channel=str(row.get("channel", "")),
                route=str(row.get("route", "")),
                agent=str(row.get("agent", "")),
                status=str(row.get("status", "")),
                payload=dict(row.get("payload", {}) or {}),
            )
        except Exception:
            return None


class WebhookStore:
    def __init__(self, path: str = "data/hook_webhooks.json") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()

    @property
    def path(self) -> str:
        return str(self._path)

    async def list_items(self) -> list[WebhookEndpoint]:
        async with self._lock:
            rows = self._read_raw()
        out: list[WebhookEndpoint] = []
        for row in rows:
            item = self._parse_item(row)
            if item is not None:
                out.append(item)
        return out

    async def upsert(
        self,
        hook_id: str | None,
        name: str,
        event_types: list[str],
        url: str,
        method: str = "POST",
        headers: dict[str, str] | None = None,
        timeout_seconds: int = 10,
        retries: int = 1,
        enabled: bool = True,
    ) -> WebhookEndpoint:
        safe_id = (hook_id or "").strip() or uuid4().hex[:12]
        now = _utc_now_iso()
        safe_headers = {str(k): str(v) for k, v in (headers or {}).items() if str(k).strip()}
        safe_events = sorted(list({str(x).strip() for x in event_types if str(x).strip()}))
        if not safe_events:
            safe_events = ["*"]

        async with self._lock:
            rows = self._read_raw()
            found = None
            for idx, row in enumerate(rows):
                if str(row.get("id", "")) == safe_id:
                    found = idx
                    break
            if found is None:
                item = WebhookEndpoint(
                    id=safe_id,
                    name=name.strip() or safe_id,
                    event_types=safe_events,
                    url=url.strip(),
                    method=(method.strip().upper() or "POST"),
                    headers=safe_headers,
                    timeout_seconds=max(2, min(60, int(timeout_seconds))),
                    retries=max(0, min(5, int(retries))),
                    enabled=bool(enabled),
                    created_at=now,
                    last_sent_at=None,
                    last_error=None,
                )
                rows.append(asdict(item))
            else:
                old = rows[found]
                item = WebhookEndpoint(
                    id=safe_id,
                    name=name.strip() or str(old.get("name", safe_id)),
                    event_types=safe_events,
                    url=url.strip(),
                    method=(method.strip().upper() or "POST"),
                    headers=safe_headers,
                    timeout_seconds=max(2, min(60, int(timeout_seconds))),
                    retries=max(0, min(5, int(retries))),
                    enabled=bool(enabled),
                    created_at=str(old.get("created_at", now)),
                    last_sent_at=(str(old["last_sent_at"]) if old.get("last_sent_at") else None),
                    last_error=(str(old["last_error"]) if old.get("last_error") else None),
                )
                rows[found] = asdict(item)
            self._write_raw(rows)
            return item

    async def delete(self, hook_id: str) -> bool:
        target = hook_id.strip()
        if not target:
            return False
        async with self._lock:
            rows = self._read_raw()
            new_rows = [x for x in rows if str(x.get("id", "")) != target]
            changed = len(new_rows) != len(rows)
            if changed:
                self._write_raw(new_rows)
            return changed

    async def set_enabled(self, hook_id: str, enabled: bool) -> WebhookEndpoint | None:
        async with self._lock:
            rows = self._read_raw()
            out = None
            for idx, row in enumerate(rows):
                if str(row.get("id", "")) != hook_id:
                    continue
                row["enabled"] = bool(enabled)
                rows[idx] = row
                out = self._parse_item(row)
                break
            if out is None:
                return None
            self._write_raw(rows)
            return out

    async def mark_result(self, hook_id: str, ok: bool, error: str | None) -> None:
        async with self._lock:
            rows = self._read_raw()
            for idx, row in enumerate(rows):
                if str(row.get("id", "")) != hook_id:
                    continue
                row["last_sent_at"] = _utc_now_iso()
                row["last_error"] = None if ok else (error or "error")
                rows[idx] = row
                break
            self._write_raw(rows)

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
    def _parse_item(row: dict) -> WebhookEndpoint | None:
        try:
            ev = row.get("event_types", [])
            events = [str(x).strip() for x in (ev if isinstance(ev, list) else []) if str(x).strip()]
            hdr = row.get("headers", {})
            headers = {str(k): str(v) for k, v in (hdr.items() if isinstance(hdr, dict) else [])}
            return WebhookEndpoint(
                id=str(row.get("id", "")),
                name=str(row.get("name", "")),
                event_types=events or ["*"],
                url=str(row.get("url", "")),
                method=str(row.get("method", "POST")).upper(),
                headers=headers,
                timeout_seconds=max(2, int(row.get("timeout_seconds", 10))),
                retries=max(0, int(row.get("retries", 1))),
                enabled=bool(row.get("enabled", True)),
                created_at=str(row.get("created_at", "")),
                last_sent_at=(str(row["last_sent_at"]) if row.get("last_sent_at") else None),
                last_error=(str(row["last_error"]) if row.get("last_error") else None),
            )
        except Exception:
            return None


class WebhookDispatcher:
    def __init__(self, store: WebhookStore) -> None:
        self._store = store

    async def handle(self, event: HookEvent) -> None:
        items = await self._store.list_items()
        for item in items:
            if not item.enabled or not item.url.strip():
                continue
            if "*" not in item.event_types and event.event_type not in item.event_types:
                continue
            ok, err = await self._deliver(item, event)
            await self._store.mark_result(item.id, ok=ok, error=err)

    async def _deliver(self, item: WebhookEndpoint, event: HookEvent) -> tuple[bool, str | None]:
        body = json.dumps({"event": asdict(event)}, ensure_ascii=False).encode("utf-8")
        headers = {"content-type": "application/json", **item.headers}
        attempts = max(1, item.retries + 1)
        last_err = None
        for _ in range(attempts):
            ok, err = await asyncio.to_thread(
                self._send_once,
                item.url,
                item.method,
                headers,
                body,
                item.timeout_seconds,
            )
            if ok:
                return True, None
            last_err = err
        return False, last_err

    @staticmethod
    def _send_once(url: str, method: str, headers: dict[str, str], body: bytes, timeout_seconds: int) -> tuple[bool, str | None]:
        try:
            req = urllib.request.Request(url=url, data=body, headers=headers, method=method.upper())
            with urllib.request.urlopen(req, timeout=max(2, int(timeout_seconds))) as resp:
                code = int(getattr(resp, "status", 200))
                if 200 <= code < 300:
                    return True, None
                return False, f"HTTP {code}"
        except Exception as exc:
            return False, str(exc)


class HookBus:
    def __init__(self, events_store: HookEventsStore, handlers: list[Callable[[HookEvent], Awaitable[None]]] | None = None) -> None:
        self._events_store = events_store
        self._handlers = handlers or []

    async def publish(
        self,
        event_type: str,
        sender_id: str = "",
        channel: str = "",
        route: str = "",
        agent: str = "",
        status: str = "ok",
        payload: dict | None = None,
    ) -> HookEvent:
        event = HookEvent(
            id=uuid4().hex[:12],
            event_type=event_type.strip(),
            created_at=_utc_now_iso(),
            sender_id=sender_id.strip(),
            channel=channel.strip(),
            route=route.strip(),
            agent=agent.strip(),
            status=status.strip() or "ok",
            payload=dict(payload or {}),
        )
        await self._events_store.append(event)
        for handler in self._handlers:
            asyncio.create_task(handler(event))
        return event
