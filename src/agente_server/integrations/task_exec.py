from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class TaskExecPolicy:
    enabled: bool
    mode: str
    timeout_seconds: int
    max_steps: int
    allow_structured_patches: bool
    allowlist_csv: str
    allowed_roots_csv: str


class TaskExecPolicyStore:
    def __init__(self, path: str = "data/task_exec_policy.json") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> str:
        return str(self._path)

    @staticmethod
    def _default() -> TaskExecPolicy:
        return TaskExecPolicy(
            enabled=True,
            mode="execute",
            timeout_seconds=120,
            max_steps=5,
            allow_structured_patches=True,
            allowlist_csv=(
                "ollama,openclaw,clawhub,brew,pip,pip3,python,python3,uv,git,npm,node,pnpm,yarn,"
                "ls,pwd,rg,sed,awk,jq,launchctl,ps,lsof,curl,mkdir,cp,mv,touch,echo,cat"
            ),
            allowed_roots_csv="<PROJECT_DIR>,/tmp",
        )

    @staticmethod
    def _sanitize(raw: dict, default: TaskExecPolicy) -> TaskExecPolicy:
        mode_raw = str(raw.get("mode", default.mode)).strip().lower()
        mode = "dry_run" if mode_raw == "dry_run" else "execute"
        return TaskExecPolicy(
            enabled=bool(raw.get("enabled", default.enabled)),
            mode=mode,
            timeout_seconds=max(5, min(600, int(raw.get("timeout_seconds", default.timeout_seconds)))),
            max_steps=max(1, min(20, int(raw.get("max_steps", default.max_steps)))),
            allow_structured_patches=bool(raw.get("allow_structured_patches", default.allow_structured_patches)),
            allowlist_csv=str(raw.get("allowlist_csv", default.allowlist_csv)).strip() or default.allowlist_csv,
            allowed_roots_csv=str(raw.get("allowed_roots_csv", default.allowed_roots_csv)).strip()
            or default.allowed_roots_csv,
        )

    def load(self) -> TaskExecPolicy:
        default = self._default()
        if not self._path.exists():
            self.save(default)
            return default
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("invalid policy payload")
            return self._sanitize(raw, default)
        except Exception:
            self.save(default)
            return default

    def save(self, policy: TaskExecPolicy) -> None:
        normalized = self._sanitize(asdict(policy), self._default())
        self._path.write_text(json.dumps(asdict(normalized), ensure_ascii=False, indent=2), encoding="utf-8")

