from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path


class KnowledgeIntegration:
    def __init__(self, store_path: str) -> None:
        self._store = Path(store_path)
        self._store.parent.mkdir(parents=True, exist_ok=True)

    def remember(self, notes: str) -> str:
        clean = " ".join(notes.strip().split())
        if not clean:
            return "No content to save."

        data = self._read_store()
        data.append(
            {
                "text": clean,
                "created_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            }
        )
        self._write_store(data)
        return "Memory saved."

    def recent(self, limit: int = 10) -> list[dict]:
        data = self._read_store()
        return list(reversed(data[-limit:]))

    def search(self, query: str, limit: int = 10) -> list[dict]:
        tokens = [t for t in re.split(r"\\W+", query.lower()) if len(t) >= 3]
        if not tokens:
            return self.recent(limit=limit)

        matches: list[dict] = []
        for item in reversed(self._read_store()):
            text = str(item.get("text", "")).lower()
            if any(tok in text for tok in tokens):
                matches.append(item)
            if len(matches) >= limit:
                break
        return matches

    def _read_store(self) -> list[dict]:
        if not self._store.exists():
            return []
        try:
            return json.loads(self._store.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _write_store(self, data: list[dict]) -> None:
        self._store.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
