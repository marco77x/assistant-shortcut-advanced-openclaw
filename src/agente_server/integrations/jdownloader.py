from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


@dataclass
class JDownloaderSnapshot:
    online: bool
    device_name: str
    total_links: int
    running_links: int
    total_speed_bps: float
    finished_links: int


class JDownloaderIntegration:
    def __init__(self, email: str = "", password: str = "", device_name: str = "", app_key: str = "assistant-macmini") -> None:
        self.email = (email or "").strip()
        self.password = (password or "").strip()
        self.device_name = (device_name or "").strip()
        self.app_key = (app_key or "").strip() or "assistant-macmini"

    @property
    def enabled(self) -> bool:
        return bool(self.email and self.password)

    def _connect(self):
        if not self.enabled:
            return None, None, "JDownloader is not configured (MYJD_EMAIL/MYJD_PASSWORD)."
        try:
            from myjdapi import myjdapi as myjd
        except Exception as exc:
            return None, None, f"myjdapi module is unavailable: {exc}"

        try:
            api = myjd.Myjdapi()
            api.set_app_key(self.app_key)
            api.connect(self.email, self.password)
            devices = api.list_devices() or []
            if not devices:
                return None, None, "No MyJDownloader device online."
            target_name = self.device_name or str(devices[0].get('name', '')).strip()
            if not target_name:
                return None, None, "Device MyJDownloader without a valid name."
            try:
                device = api.get_device(target_name)
            except Exception:
                # fallback robusto: usa il primo device disponibile
                fallback_name = str(devices[0].get('name', '')).strip()
                if not fallback_name:
                    return None, None, "No valid device name in MyJDownloader."
                device = api.get_device(fallback_name)
                self.device_name = fallback_name
            return api, device, ""
        except Exception as exc:
            return None, None, f"MyJDownloader connection failed: {self._sanitize_error(exc)}"

    @staticmethod
    def _sanitize_error(exc: Exception) -> str:
        txt = str(exc)
        # The underlying client can include query strings with sensitive values.
        txt = re.sub(r"(\?[^\s'\"]+)", "?<redacted>", txt)
        txt = re.sub(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", "<redacted-email>", txt)
        return txt

    @staticmethod
    def _safe_float(v: Any) -> float:
        try:
            return float(v)
        except Exception:
            return 0.0

    @staticmethod
    def _safe_int(v: Any) -> int:
        try:
            return int(v)
        except Exception:
            return 0

    @staticmethod
    def _is_running(status: str, speed: float) -> bool:
        s = (status or "").lower()
        if speed > 0:
            return True
        keys = ["running", "download", "starting", "connecting", "queued"]
        return any(k in s for k in keys)

    def _query_download_links(self, device, limit: int = 200) -> tuple[list[dict], str]:
        fields = {
            "name": True,
            "status": True,
            "speed": True,
            "bytesLoaded": True,
            "bytesTotal": True,
            "eta": True,
            "enabled": True,
            "finished": True,
            "host": True,
        }
        try:
            out = device.action("/downloadsV2/queryLinks", [fields])
            rows = out if isinstance(out, list) else []
            return rows[: max(1, min(500, limit))], ""
        except Exception as exc:
            return [], f"downloadsV2 query error: {self._sanitize_error(exc)}"

    def _query_linkgrabber(self, device, limit: int = 200) -> tuple[list[dict], str]:
        fields = {
            "name": True,
            "status": True,
            "availability": True,
            "bytesTotal": True,
            "enabled": True,
            "host": True,
        }
        try:
            out = device.action("/linkgrabberv2/queryLinks", [fields])
            rows = out if isinstance(out, list) else []
            return rows[: max(1, min(500, limit))], ""
        except Exception as exc:
            return [], f"linkgrabber query error: {self._sanitize_error(exc)}"

    def get_status(self) -> tuple[bool, str]:
        api, device, err = self._connect()
        if err:
            return False, err

        links, qerr = self._query_download_links(device, limit=400)
        if qerr:
            return False, qerr

        total = len(links)
        running = 0
        speed = 0.0
        finished = 0
        for row in links:
            st = str(row.get("status", ""))
            sp = self._safe_float(row.get("speed", 0))
            if self._is_running(st, sp):
                running += 1
            speed += max(0.0, sp)
            if bool(row.get("finished", False)):
                finished += 1

        device_name = self.device_name or "JDownloader"
        txt = (
            f"JDownloader online: yes\n"
            f"Device: {device_name}\n"
            f"Link totali: {total}\n"
            f"Download attivi: {running}\n"
            f"Total speed: {speed/1024/1024:.2f} MB/s\n"
            f"Completati: {finished}"
        )
        return True, txt

    def list_active(self, limit: int = 10) -> tuple[bool, str]:
        api, device, err = self._connect()
        if err:
            return False, err
        links, qerr = self._query_download_links(device, limit=400)
        if qerr:
            return False, qerr

        active = []
        for row in links:
            name = str(row.get("name", "")).strip() or "(unnamed)"
            host = str(row.get("host", "")).strip()
            st = str(row.get("status", "")).strip()
            sp = self._safe_float(row.get("speed", 0))
            if not self._is_running(st, sp):
                continue
            loaded = self._safe_float(row.get("bytesLoaded", 0))
            total = self._safe_float(row.get("bytesTotal", 0))
            pct = (loaded / total * 100.0) if total > 0 else 0.0
            active.append((name, host, sp, pct, st))

        if not active:
            return True, "No active downloads at the moment."

        active = active[: max(1, min(50, limit))]
        lines = []
        for i, (name, host, sp, pct, st) in enumerate(active, start=1):
            host_part = f" | {host}" if host else ""
            lines.append(f"{i}. {name}{host_part} | {sp/1024/1024:.2f} MB/s | {pct:.1f}% | {st}")
        return True, "Download attivi:\n" + "\n".join(lines)

    def list_queue(self, limit: int = 10) -> tuple[bool, str]:
        api, device, err = self._connect()
        if err:
            return False, err

        rows, qerr = self._query_linkgrabber(device, limit=300)
        if qerr:
            return False, qerr

        if not rows:
            return True, "Coda LinkGrabber vuota."

        rows = rows[: max(1, min(50, limit))]
        lines = []
        for i, row in enumerate(rows, start=1):
            name = str(row.get("name", "")).strip() or "(unnamed)"
            host = str(row.get("host", "")).strip()
            st = str(row.get("status", "")).strip() or str(row.get("availability", "")).strip()
            total = self._safe_int(row.get("bytesTotal", 0))
            mb = total / 1024 / 1024 if total > 0 else 0
            host_part = f" | {host}" if host else ""
            size_part = f" | {mb:.1f} MB" if mb > 0 else ""
            st_part = f" | {st}" if st else ""
            lines.append(f"{i}. {name}{host_part}{size_part}{st_part}")

        return True, "Coda JDownloader (LinkGrabber):\n" + "\n".join(lines)
