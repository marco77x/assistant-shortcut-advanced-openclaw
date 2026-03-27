from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class AutomationItem:
    name: str
    created_at: str
    request: str


class AutomationIntegration:
    def __init__(self, store_path: str) -> None:
        self._store = Path(store_path)
        self._store.parent.mkdir(parents=True, exist_ok=True)

    def list_items(self) -> list[AutomationItem]:
        raw = self._read_store()
        items = [AutomationItem(**x) for x in raw]
        return sorted(items, key=lambda x: x.created_at, reverse=True)

    def create_from_text(self, text: str) -> AutomationItem:
        name = self._extract_name(text)
        item = AutomationItem(
            name=name,
            created_at=datetime.utcnow().isoformat(timespec="seconds") + "Z",
            request=text.strip(),
        )
        data = self._read_store()
        data.append(item.__dict__)
        self._write_store(data)
        return item

    def delete_by_name(self, name: str) -> bool:
        target = name.strip().lower()
        if not target:
            return False
        data = self._read_store()
        new_data = [x for x in data if str(x.get("name", "")).strip().lower() != target]
        if len(new_data) == len(data):
            return False
        self._write_store(new_data)
        return True

    def _extract_name(self, text: str) -> str:
        m = re.search(r"(?:named|name)\s+([\w -]{3,40})", text, flags=re.IGNORECASE)
        if m:
            return " ".join(m.group(1).split()).strip().title()
        base = " ".join(text.strip().split())[:40]
        return base or "Automazione"

    def _read_store(self) -> list[dict]:
        if not self._store.exists():
            return []
        try:
            return json.loads(self._store.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _write_store(self, data: list[dict]) -> None:
        self._store.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
