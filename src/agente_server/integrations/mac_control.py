from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess


class MacControlIntegration:
    SAFE_SHELL_COMMANDS = {
        "pwd",
        "ls",
        "whoami",
        "date",
        "uptime",
        "df",
        "du",
        "ps",
        "sw_vers",
        "uname",
        "id",
        "cat",
        "head",
        "tail",
        "wc",
        "find",
        "cp",
        "mv",
        "mkdir",
        "touch",
        "open",
        "stat",
    }

    @staticmethod
    def _run(cmd: list[str], timeout: int = 10) -> tuple[bool, str]:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            return False, (proc.stderr.strip() or proc.stdout.strip() or "command error")
        return True, proc.stdout.strip()

    def run(self, text: str, allow_side_effects: bool) -> tuple[str, str] | None:
        t = text.strip()

        if re.search(r"open\s+in\s+safari", t, re.IGNORECASE):
            return None

        m = re.search(
            r"^(?:open\s+app|open|launch)\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            app_name = self._clean(m.group(1))
            ok, out = self._run(["open", "-a", app_name])
            if not ok:
                return (f"I cannot open app {app_name}. {out}", "open_app_error")
            return (f"Done, I opened {app_name}.", "open_app")

        m = re.search(
            r"^(?:close\s+app|close\s+l'app|close\s+applicazione|close|terminate\s+app)\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            if not allow_side_effects:
                return ("Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to close apps.", "blocked_close_app")
            app_name = self._clean(m.group(1))
            script = f'tell application "{app_name}" to quit'
            ok, out = self._run(["osascript", "-e", script])
            if not ok:
                return (f"I cannot close app {app_name}. {out}", "close_app_error")
            return (f"Done, I closed {app_name}.", "close_app")

        if re.search(r"^(?:show|list|list)\s+(?:i\s+)?processes", t, re.IGNORECASE):
            ok, out = self._run(["/bin/zsh", "-lc", "ps -Ao pid,%cpu,%mem,comm | sort -k2 -nr | head -n 12"])
            if not ok:
                return (f"I cannot read processes. {out}", "list_processes_error")
            return ("Top processes (CPU):\n" + out, "list_processes")

        m = re.search(r"^(?:search|trova)\s+process\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            needle = self._clean(m.group(1)).lower()
            ok, out = self._run(["/bin/zsh", "-lc", "ps -Ao pid,comm"])
            if not ok:
                return (f"I cannot search processes. {out}", "search_process_error")
            rows = []
            for line in out.splitlines()[1:]:
                if needle in line.lower():
                    rows.append(line.strip())
            if not rows:
                return (f"No process found for `{needle}`.", "search_process_empty")
            return ("Found processes:\n" + "\n".join(rows[:40]), "search_process")

        m = re.search(r"^(?:terminate|close|kill)\s+(?:process\s+)?(?:pid\s+)?(\d+)$", t, re.IGNORECASE)
        if m:
            if not allow_side_effects:
                return ("Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to terminate processes.", "blocked_kill_process")
            pid = int(m.group(1))
            if pid <= 1 or pid == os.getpid():
                return ("PID not allowed.", "kill_process_blocked")
            try:
                os.kill(pid, signal.SIGTERM)
                return (f"Done, I sent SIGTERM to process {pid}.", "kill_process_pid")
            except Exception as exc:
                return (f"I cannot terminate process {pid}. {exc}", "kill_process_pid_error")

        m = re.search(r"^(?:terminate|close|kill)\s+process\s+(?:name\s+)?(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return ("Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to terminate processes.", "blocked_kill_process")
            name = self._clean(m.group(1))
            ok, out = self._run(["/bin/zsh", "-lc", f"pgrep -fi {shlex.quote(name)} | head -n 20"])
            if not ok or not out.strip():
                return (f"No process found with name `{name}`.", "kill_process_name_not_found")
            killed = 0
            for row in out.splitlines():
                row = row.strip()
                if not row.isdigit():
                    continue
                pid = int(row)
                if pid <= 1 or pid == os.getpid():
                    continue
                try:
                    os.kill(pid, signal.SIGTERM)
                    killed += 1
                except Exception:
                    continue
            if killed == 0:
                return (f"No process terminated for `{name}`.", "kill_process_name_none")
            return (f"Done, I terminated {killed} process(es) for `{name}`.", "kill_process_name")

        m = re.search(r"^(?:run\s+command|run|launch\s+command)\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            raw_cmd = self._clean(m.group(1))
            ok, out = self._run_safe_shell(raw_cmd)
            if not ok:
                return (f"Command not executed: {out}", "run_shell_blocked")
            return (f"Command output:\n{out or '(empty)'}", "run_shell")

        return None

    def _run_safe_shell(self, raw_cmd: str) -> tuple[bool, str]:
        if any(tok in raw_cmd for tok in [";", "&&", "||", "|", ">", "<", "$"]):
            return False, "shell operators not allowed in safe mode"

        try:
            parts = shlex.split(raw_cmd)
        except Exception:
            return False, "invalid command syntax"
        if not parts:
            return False, "comando vuoto"

        cmd = parts[0]
        if cmd not in self.SAFE_SHELL_COMMANDS:
            return False, f"command `{cmd}` not allowed"

        return self._run(parts, timeout=10)

    @staticmethod
    def _clean(value: str) -> str:
        return value.strip().strip('"').strip("'").strip("`").strip()
