from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class SkillDef:
    id: str
    name: str
    description: str
    entrypoint: str
    permissions: list[str]


@dataclass
class InstalledSkill:
    id: str
    enabled: bool
    installed_at: str


class SkillsRegistry:
    def __init__(
        self,
        catalog_path: str = "data/skills_catalog.json",
        installed_path: str = "data/skills_installed.json",
    ) -> None:
        self._catalog_path = Path(catalog_path)
        self._installed_path = Path(installed_path)
        self._catalog_path.parent.mkdir(parents=True, exist_ok=True)
        self._installed_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def catalog_path(self) -> str:
        return str(self._catalog_path)

    @property
    def installed_path(self) -> str:
        return str(self._installed_path)

    def list_catalog(self) -> list[SkillDef]:
        rows = self._read_json(self._catalog_path)
        out: list[SkillDef] = []
        for row in rows:
            try:
                out.append(
                    SkillDef(
                        id=str(row.get("id", "")).strip(),
                        name=str(row.get("name", "")).strip(),
                        description=str(row.get("description", "")).strip(),
                        entrypoint=str(row.get("entrypoint", "")).strip(),
                        permissions=[str(x).strip() for x in row.get("permissions", []) if str(x).strip()],
                    )
                )
            except Exception:
                continue
        return [x for x in out if x.id and x.name]

    def list_installed(self) -> list[InstalledSkill]:
        rows = self._read_json(self._installed_path)
        out: list[InstalledSkill] = []
        for row in rows:
            try:
                out.append(
                    InstalledSkill(
                        id=str(row.get("id", "")).strip(),
                        enabled=bool(row.get("enabled", True)),
                        installed_at=str(row.get("installed_at", "")),
                    )
                )
            except Exception:
                continue
        return [x for x in out if x.id]

    def add_to_catalog(self, skill: SkillDef) -> SkillDef:
        catalog = self.list_catalog()
        replaced = False
        for i, row in enumerate(catalog):
            if row.id == skill.id:
                catalog[i] = skill
                replaced = True
                break
        if not replaced:
            catalog.append(skill)
        self._write_json(self._catalog_path, [asdict(x) for x in catalog])
        return skill

    def install(self, skill_id: str) -> InstalledSkill:
        target = skill_id.strip()
        if not target:
            raise ValueError("skill_id mancante")
        if not any(x.id == target for x in self.list_catalog()):
            raise ValueError("skill not found in catalog")

        installed = self.list_installed()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for row in installed:
            if row.id == target:
                row.enabled = True
                self._write_json(self._installed_path, [asdict(x) for x in installed])
                return row

        item = InstalledSkill(id=target, enabled=True, installed_at=now)
        installed.append(item)
        self._write_json(self._installed_path, [asdict(x) for x in installed])
        return item

    def uninstall(self, skill_id: str) -> bool:
        target = skill_id.strip()
        installed = self.list_installed()
        new_rows = [x for x in installed if x.id != target]
        if len(new_rows) == len(installed):
            return False
        self._write_json(self._installed_path, [asdict(x) for x in new_rows])
        return True

    def set_enabled(self, skill_id: str, enabled: bool) -> InstalledSkill | None:
        target = skill_id.strip()
        installed = self.list_installed()
        found: InstalledSkill | None = None
        for row in installed:
            if row.id == target:
                row.enabled = enabled
                found = row
                break
        if found is None:
            return None
        self._write_json(self._installed_path, [asdict(x) for x in installed])
        return found

    @staticmethod
    def _read_json(path: Path) -> list[dict]:
        if not path.exists():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                return [x for x in payload if isinstance(x, dict)]
        except Exception:
            return []
        return []

    @staticmethod
    def _write_json(path: Path, payload: list[dict]) -> None:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
