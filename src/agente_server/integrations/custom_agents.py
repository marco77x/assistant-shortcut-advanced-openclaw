from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class CustomAgentDef:
    alias: str
    name: str
    description: str
    system_prompt: str
    keywords: list[str]
    created_at: str


class CustomAgentsStore:
    def __init__(self, path: str = "data/custom_agents.json") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> str:
        return str(self._path)

    def list_agents(self) -> list[CustomAgentDef]:
        data = self._read_raw()
        out: list[CustomAgentDef] = []
        for row in data:
            try:
                out.append(
                    CustomAgentDef(
                        alias=str(row.get("alias", "")).strip().lower(),
                        name=str(row.get("name", "")).strip(),
                        description=str(row.get("description", "")).strip(),
                        system_prompt=str(row.get("system_prompt", "")).strip(),
                        keywords=[str(x).strip().lower() for x in row.get("keywords", []) if str(x).strip()],
                        created_at=str(row.get("created_at", "")),
                    )
                )
            except Exception:
                continue
        return [x for x in out if x.alias and x.system_prompt]

    def get_by_alias(self, alias: str) -> CustomAgentDef | None:
        target = alias.strip().lower()
        if not target:
            return None
        for item in self.list_agents():
            if item.alias == target:
                return item
        return None

    def create_or_update(
        self,
        alias: str,
        name: str,
        description: str,
        system_prompt: str,
        keywords: list[str],
    ) -> CustomAgentDef:
        safe_alias = self._normalize_alias(alias)
        if not safe_alias:
            raise ValueError("invalid alias")
        if not system_prompt.strip():
            raise ValueError("system_prompt vuoto")

        now = datetime.utcnow().isoformat(timespec="seconds") + "Z"
        item = CustomAgentDef(
            alias=safe_alias,
            name=name.strip() or safe_alias,
            description=description.strip(),
            system_prompt=system_prompt.strip(),
            keywords=[k.strip().lower() for k in keywords if k.strip()],
            created_at=now,
        )

        data = self.list_agents()
        updated: list[CustomAgentDef] = []
        replaced = False
        for row in data:
            if row.alias == safe_alias:
                updated.append(item)
                replaced = True
            else:
                updated.append(row)
        if not replaced:
            updated.append(item)

        self._write_defs(updated)
        return item

    def delete(self, alias: str) -> bool:
        target = alias.strip().lower()
        if not target:
            return False
        data = self.list_agents()
        new_data = [x for x in data if x.alias != target]
        if len(new_data) == len(data):
            return False
        self._write_defs(new_data)
        return True

    def match_route(self, text: str) -> str | None:
        lowered = text.lower()
        for item in self.list_agents():
            if not item.keywords:
                continue
            if any(k and k in lowered for k in item.keywords):
                return f"custom:{item.alias}"
        return None

    @staticmethod
    def _normalize_alias(alias: str) -> str:
        raw = alias.strip().lower()
        return re.sub(r"[^a-z0-9_]", "", raw)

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

    def _write_defs(self, items: list[CustomAgentDef]) -> None:
        data = [asdict(x) for x in items]
        self._path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
