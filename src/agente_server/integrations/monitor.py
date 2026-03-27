from __future__ import annotations

import re
import subprocess


class MonitorIntegration:
    @staticmethod
    def _run(cmd: list[str]) -> str:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if proc.returncode != 0:
            return ""
        return proc.stdout.strip()

    def system_snapshot(self) -> str:
        uptime = self._run(["uptime"])
        load = self._run(["sysctl", "-n", "vm.loadavg"])
        disk = self._run(["df", "-h", "/"])
        cpu_top = self._run(["/bin/zsh", "-lc", "ps -Ao %cpu,comm | sort -nr | head -n 6"])

        pagesize_raw = self._run(["sysctl", "-n", "hw.pagesize"]) or "4096"
        try:
            pagesize = int(pagesize_raw.strip())
        except ValueError:
            pagesize = 4096

        vm = self._run(["vm_stat"])
        memory_line = self._parse_vm_stat(vm, pagesize)

        parts = [
            f"Uptime: {uptime}",
            f"Load avg: {load}",
            f"Memory: {memory_line}",
            f"Disk (/):\\n{disk}",
            f"Top CPU processes:\\n{cpu_top}",
        ]
        return "\\n\\n".join(p for p in parts if p.strip())

    @staticmethod
    def _parse_vm_stat(raw: str, pagesize: int) -> str:
        if not raw:
            return "n/d"

        values: dict[str, int] = {}
        for line in raw.splitlines():
            m = re.match(r"^Pages (.+):\\s+([0-9.]+)\\.?$", line.strip())
            if m:
                key = m.group(1)
                num = m.group(2).replace(".", "")
                if num.isdigit():
                    values[key] = int(num)
                continue

            # Locale fallback (Italian or other languages): parse '...: <number>.'
            m2 = re.match(r"^.+:\\s+([0-9.]+)\\.?$", line.strip())
            if m2 and "page" in line.lower():
                num2 = m2.group(1).replace(".", "")
                if num2.isdigit():
                    values.setdefault("free", 0)
                    values["free"] += int(num2)

        if not values:
            return "n/d"

        def gb(pages: int) -> float:
            return (pages * pagesize) / (1024**3)

        free = values.get("free", 0) + values.get("speculative", 0)
        active = values.get("active", 0)
        wired = values.get("wired down", 0)
        compressed = values.get("occupied by compressor", 0)

        if active == 0 and wired == 0 and compressed == 0 and free == 0:
            return "n/d"

        return (
            f"free={gb(free):.2f}GB, active={gb(active):.2f}GB, "
            f"wired={gb(wired):.2f}GB, compressed={gb(compressed):.2f}GB"
        )
