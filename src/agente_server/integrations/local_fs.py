from __future__ import annotations

import re
import shutil
from pathlib import Path


class LocalFileManager:
    def __init__(self) -> None:
        self._home = Path.home()

    @staticmethod
    def _clean_text(value: str) -> str:
        return value.strip().strip('"').strip("'").strip("`").strip()

    def _normalize_path_aliases(self, raw_path: str) -> Path:
        p = self._clean_text(raw_path)
        low = p.lower()

        if low.startswith("sul desktop"):
            rest = p[len("sul desktop") :].strip()
            return (self._home / "Desktop" / rest).expanduser().resolve()

        alias_map = {
            "desktop": self._home / "Desktop",
            "scrivania": self._home / "Desktop",
            "documents": self._home / "Documents",
            "downloads": self._home / "Downloads",
            "scaricati": self._home / "Downloads",
            "home": self._home,
            "~": self._home,
        }

        if low in alias_map:
            return alias_map[low].expanduser().resolve()

        # Prefix aliases like "desktop/file.txt", "documents/x.md", "downloads/a.zip".
        for alias, base in [("desktop/", self._home / "Desktop"), ("scrivania/", self._home / "Desktop"), ("documents/", self._home / "Documents"), ("downloads/", self._home / "Downloads"), ("scaricati/", self._home / "Downloads")]:
            if low.startswith(alias):
                rest = p[len(alias) :].strip()
                return (base / rest).expanduser().resolve()

        if p.startswith("~/"):
            return (self._home / p[2:]).expanduser().resolve()

        if p.startswith("/"):
            return Path(p).expanduser().resolve()

        # Relative path: resolve from home for predictable behavior.
        return (self._home / p).expanduser().resolve()

    def _resolve_dir_alias(self, raw: str) -> Path:
        txt = self._clean_text(raw)
        txt = re.sub(r"^(?:la\s+folder|folder|il\s+folder)\s+", "", txt, flags=re.IGNORECASE).strip()
        txt = re.sub(r"\bdownloads?\b", "downloads", txt, flags=re.IGNORECASE).strip()
        if txt.lower() == "desktop":
            txt = "sul desktop"
        return self._normalize_path_aliases(txt)

    @staticmethod
    def _block_system_path(path: Path) -> bool:
        protected = ["/System", "/bin", "/sbin", "/usr", "/private/var/root"]
        s = str(path)
        return any(s == pref or s.startswith(pref + "/") for pref in protected)

    @staticmethod
    def _display(base: Path, path: Path) -> str:
        try:
            return str(path.relative_to(base))
        except ValueError:
            return str(path)


    @staticmethod
    def _is_dangerous_mass_action(text: str) -> bool:
        t = (text or "").lower()
        # Block broad destructive intents, including typos/variants.
        danger_markers = [
            "delete all",
            "delete all",
            "remove all",
            "delete all",
            "clear",
            "rm -rf",
            "rm rf",
        ]
        danger_targets = [
            "file", "files", "filess", "folder", "folders",
            "desktop", "documents", "downloads", "home", "disk", "disk"
        ]
        return any(m in t for m in danger_markers) and any(x in t for x in danger_targets)

    def _parse_create_file_natural(self, text: str) -> tuple[Path, str] | None:
        t = (text or "").strip()
        low = t.lower()
        if "create" not in low or "file" not in low:
            return None

        # Extract textual content after common natural markers.
        m_content = re.search(
            r"(?:con\s+scritto\s+dentro|con\s+scritto|con\s+content|content|text|scrivi|mettici|metti)\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if not m_content:
            return None
        content = self._clean_text(m_content.group(1))
        if not content:
            return None

        # Try explicit "file <name.ext>" first, then any filename token.
        m_file = re.search(r"\bfile\s+([^\s]+?\.[a-zA-Z0-9]{1,8})\b", t, re.IGNORECASE)
        file_token = self._clean_text(m_file.group(1)) if m_file else ""
        if not file_token:
            m_any = re.search(r"\b([A-Za-z0-9._-]+\.[A-Za-z0-9]{1,8})\b", t)
            file_token = self._clean_text(m_any.group(1)) if m_any else ""
        if not file_token:
            return None

        # If full/relative path is already provided, use it directly.
        if "/" in file_token or file_token.startswith("~"):
            return self._normalize_path_aliases(file_token), content

        # Resolve natural location aliases.
        if "desktop" in low or "scrivania" in low:
            return self._normalize_path_aliases(f"sul desktop {file_token}"), content
        if "documents" in low:
            return self._normalize_path_aliases(f"documents/{file_token}"), content
        if "downloads" in low or "scaricati" in low:
            return self._normalize_path_aliases(f"downloads/{file_token}"), content

        # Default predictable location for voice commands.
        return self._normalize_path_aliases(f"sul desktop {file_token}"), content

    def run(self, text: str, allow_side_effects: bool, context_folder: Path | None = None) -> tuple[str, str] | None:
        t = text.strip()

        if self._is_dangerous_mass_action(t):
            return ("Sorry, I cannot execute that action.", "safety_blocked")

        # Natural create-file intent: robust to varied phrasing.
        parsed_create = self._parse_create_file_natural(t)
        if parsed_create is not None:
            path, content = parsed_create
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_create_file",
                )
            if self._block_system_path(path):
                return ("Protected path, operation not allowed.", "blocked_path")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content + "\n", encoding="utf-8")
            return (f"Done, I creato il file `{path}`.", "create_file")

        # Create file with content.
        m = re.search(
            r"create\s+(?:un\s+)?file\s+(.+?)\s+con\s+(?:scritto\s+dentro|content)\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if not m:
            # Variant: "create sul desktop il file X con scritto dentro Y"
            m2 = re.search(
                r"create\s+sul\s+desktop\s+(?:il\s+)?file\s+(.+?)\s+con\s+(?:scritto\s+dentro|content)\s+(.+)$",
                t,
                re.IGNORECASE | re.DOTALL,
            )
            if m2:
                path = self._normalize_path_aliases("sul desktop " + m2.group(1))
                if not allow_side_effects:
                    return (
                        "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                        "blocked_create_file",
                    )
                if self._block_system_path(path):
                    return ("Protected path, operation not allowed.", "blocked_path")
                content = self._clean_text(m2.group(2))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content + "\n", encoding="utf-8")
                return (f"Done, I creato il file `{path}`.", "create_file")
            # Variant: "create il file X sul desktop con scritto dentro Y"
            m3 = re.search(
                r"create\s+(?:il\s+)?file\s+(.+?)\s+sul\s+desktop\s+con\s+(?:scritto\s+dentro|content)\s+(.+)$",
                t,
                re.IGNORECASE | re.DOTALL,
            )
            if m3:
                path = self._normalize_path_aliases("sul desktop " + m3.group(1))
                if not allow_side_effects:
                    return (
                        "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                        "blocked_create_file",
                    )
                if self._block_system_path(path):
                    return ("Protected path, operation not allowed.", "blocked_path")
                content = self._clean_text(m3.group(2))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content + "\n", encoding="utf-8")
                return (f"Done, I creato il file `{path}`.", "create_file")
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_create_file",
                )
            path = self._normalize_path_aliases(m.group(1))
            if self._block_system_path(path):
                return ("Protected path, operation not allowed.", "blocked_path")
            content = self._clean_text(m.group(2))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content + "\n", encoding="utf-8")
            return (f"Done, I creato il file `{path}`.", "create_file")

        # Read file.
        m = re.search(r"(?:read|show|open)\s+(?:il\s+)?file\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            path = self._normalize_path_aliases(m.group(1))
            if not path.exists() or not path.is_file():
                return (f"File not found: `{path}`", "read_file_not_found")
            try:
                data = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                return (f"File is not textual or not UTF-8 encoded: `{path}`", "read_file_binary")
            preview = data if len(data) <= 4000 else data[:4000] + "\n...[troncato]"
            return (f"Content of `{path}`:\n\n{preview}", "read_file")

        # Append to file.
        m = re.search(r"aggiungi\s+(.+?)\s+al\s+file\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_append_file",
                )
            content = self._clean_text(m.group(1))
            path = self._normalize_path_aliases(m.group(2))
            if self._block_system_path(path):
                return ("Protected path, operation not allowed.", "blocked_path")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(content + "\n")
            return (f"Done, I aggiunto text a `{path}`.", "append_file")

        # Overwrite file.
        m = re.search(
            r"(?:overwrite|rewrite|edit)\s+(?:il\s+)?file\s+(.+?)\s+con\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_overwrite_file",
                )
            path = self._normalize_path_aliases(m.group(1))
            if self._block_system_path(path):
                return ("Protected path, operation not allowed.", "blocked_path")
            content = self._clean_text(m.group(2))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content + "\n", encoding="utf-8")
            return (f"Done, I updated `{path}`.", "overwrite_file")

        # Create folder.
        m = re.search(r"create\s+(?:una\s+)?folder\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_create_folder",
                )
            path = self._normalize_path_aliases(m.group(1))
            if self._block_system_path(path):
                return ("Protected path, operation not allowed.", "blocked_path")
            path.mkdir(parents=True, exist_ok=True)
            return (f"Done, I creato la folder `{path}`.", "create_folder")

        # List folder.
        m = re.search(
            r"(?:list|list|show)\s+(?:il\s+)?(?:content\s+di\s+)?(?:folder|directory)\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            path = self._normalize_path_aliases(m.group(1))
            if not path.exists() or not path.is_dir():
                return (f"Folder not found: `{path}`", "list_folder_not_found")
            items = sorted(path.iterdir(), key=lambda p: p.name.lower())
            if not items:
                return (f"The folder `{path}` is empty.", "list_folder_empty")
            lines = []
            for x in items[:200]:
                mark = "/" if x.is_dir() else ""
                lines.append(f"- {x.name}{mark}")
            suffix = "\n...[altri elementi omessi]" if len(items) > 200 else ""
            return (f"Content of `{path}`:\n" + "\n".join(lines) + suffix, "list_folder")

        # Contextual follow-up: "e quali folders ci sono?"
        m = re.search(
            r"(?:e\s+)?quali\s+folders\s+ci\s+sono(?:\s+(?:dentro|in)\s+(.+))?(?:\?|$)",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            raw = self._clean_text(m.group(1) or "")
            if raw:
                raw = re.sub(r"^(?:la\s+folder|folder)\s+", "", raw, flags=re.IGNORECASE).strip()
                path = self._normalize_path_aliases(raw)
            else:
                path = context_folder.resolve() if context_folder else self._home / "Desktop"
            if not path.exists() or not path.is_dir():
                return (f"Folder not found: `{path}`", "list_subfolders_not_found")
            dirs = sorted([p for p in path.iterdir() if p.is_dir()], key=lambda p: p.name.lower())
            if not dirs:
                return (f"No subfolders found in `{path}`.", "list_subfolders_empty")
            lines = [f"- {d.name}/" for d in dirs[:200]]
            suffix = "\n...[altre folders omesse]" if len(dirs) > 200 else ""
            return (f"Sottocartelle in `{path}`:\n" + "\n".join(lines) + suffix, "list_subfolders")

        m = re.search(
            r"(?:e\s+)?quali\s+files?\s+ci\s+sono(?:\s+(?:dentro|in)\s+(.+))?(?:\?|$)",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            raw = self._clean_text(m.group(1) or "")
            if raw:
                raw = re.sub(r"^(?:la\s+folder|folder)\s+", "", raw, flags=re.IGNORECASE).strip()
                path = self._normalize_path_aliases(raw)
            else:
                path = context_folder.resolve() if context_folder else self._home / "Desktop"
            if not path.exists() or not path.is_dir():
                return (f"Folder not found: `{path}`", "list_files_not_found")
            files = sorted([p for p in path.iterdir() if p.is_file()], key=lambda p: p.name.lower())
            if not files:
                return (f"No files found in `{path}`.", "list_files_empty")
            lines = [f"- {f.name}" for f in files[:200]]
            suffix = "\n...[altri file omessi]" if len(files) > 200 else ""
            return (f"File in `{path}`:\n" + "\n".join(lines) + suffix, "list_files")

        # Most recent files in folder.
        m = re.search(
            r"(?:which\s+are|show|list)\s+(?:the\s+)?(\d{1,3})\s+most\s+recent\s+files\s+(?:in|inside)\s+(.+?)(?:\?|$)",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            n = max(1, min(200, int(m.group(1))))
            raw = self._clean_text(m.group(2))
            raw = re.sub(r"^(?:la\s+folder|il\s+folder|folder)\s+", "", raw, flags=re.IGNORECASE).strip()
            raw = re.sub(r"\bdownloads?\b", "downloads", raw, flags=re.IGNORECASE).strip()
            if raw.lower().endswith("sul desktop"):
                raw = "sul desktop " + raw[: -len("sul desktop")].strip()
            path = self._normalize_path_aliases(raw)
            if not path.exists() or not path.is_dir():
                return (f"Folder not found: `{path}`", "recent_files_folder_not_found")
            files = [p for p in path.iterdir() if p.is_file()]
            files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            top = files[:n]
            if not top:
                return (f"No files in folder `{path}`.", "recent_files_empty")
            lines = [f"- {p.name}" for p in top]
            return (
                f"I {len(top)} most recent files in `{path}`:\n" + "\n".join(lines),
                "recent_files",
            )

        # Count files in folder (natural language variant).
        m = re.search(
            r"quanti\s+files?\s+ci\s+sono\s+(?:dentro|in|in\s+folder)\s+(.+?)(?:\?|$)",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            raw = self._clean_text(m.group(1))
            # Trim trailing clauses in compound questions.
            raw = re.split(r"\s+e\s+(?:quali|show|fammi)\b", raw, maxsplit=1, flags=re.IGNORECASE)[0].strip()
            raw = re.sub(r"^(?:la\s+folder|il\s+folder|folder)\s+", "", raw, flags=re.IGNORECASE).strip()
            if raw.lower().endswith("sul desktop"):
                raw = "sul desktop " + raw[: -len("sul desktop")].strip()
            raw = re.sub(r"\bdownloads?\b", "downloads", raw, flags=re.IGNORECASE).strip()
            path = self._normalize_path_aliases(raw)
            if not path.exists() or not path.is_dir():
                return (f"Folder not found: `{path}`", "count_files_folder_not_found")
            files_only = [p for p in path.iterdir() if p.is_file()]
            # Optional combined request: "... e which are i 10 most recent files"
            m_recent = re.search(r"(\d{1,3})\s+most\s+recent\s+files", t, re.IGNORECASE)
            if m_recent:
                n = max(1, min(200, int(m_recent.group(1))))
                files_only.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                top = files_only[:n]
                lines = [f"- {p.name}" for p in top]
                return (
                    f"Nella folder `{path}` ci sono {len(files_only)} file (escluse sottocartelle).\n"
                    f"I {len(top)} most recent files:\n" + ("\n".join(lines) if lines else "(no file)"),
                    "count_and_recent_files_folder",
                )
            return (f"Nella folder `{path}` ci sono {len(files_only)} file (escluse sottocartelle).", "count_files_folder")

        # Delete file.
        m = re.search(r"(?:delete|remove)\s+(?:the\s+)?file\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_delete_file",
                )
            path = self._normalize_path_aliases(m.group(1))
            if self._block_system_path(path):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not path.exists() or not path.is_file():
                return (f"File not found: `{path}`", "delete_file_not_found")
            path.unlink()
            return (f"Done, I deleted `{path}`.", "delete_file")

        # Copy file.
        m = re.search(r"copy\s+(?:il\s+)?file\s+(.+?)\s+dal\s+(.+?)\s+a\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_copy_file",
                )
            file_ref = self._clean_text(m.group(1))
            src_from = self._resolve_dir_alias(m.group(2))
            dst_to = self._resolve_dir_alias(m.group(3))
            src = self._normalize_path_aliases(file_ref) if ("/" in file_ref or file_ref.startswith("~")) else (src_from / file_ref).resolve()
            dst = dst_to
            if self._block_system_path(src) or self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_file():
                return (f"Source file not found: `{src}`", "copy_file_not_found")
            if dst.exists() and dst.is_dir():
                dst = dst / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            return (f"Done, I copiato `{src}` in `{dst}`.", "copy_file")

        m = re.search(r"copy\s+(?:il\s+)?file\s+(.+?)\s+in\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_copy_file",
                )
            src = self._normalize_path_aliases(m.group(1))
            dst = self._normalize_path_aliases(m.group(2))
            if self._block_system_path(src) or self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_file():
                return (f"Source file not found: `{src}`", "copy_file_not_found")
            if dst.exists() and dst.is_dir():
                dst = dst / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            return (f"Done, I copiato `{src}` in `{dst}`.", "copy_file")

        # Move file (natural variants):
        # - "move file prova.txt dal desktop a documents e rename it to X"
        # - "move file prova.txt that is on desktop to documents and rename it to X"
        m = re.search(
            r"move\s+(?:il\s+)?file\s+(.+?)\s+dal\s+desktop\s+a\s+(.+?)\s+e\s+rinominalo\s+in\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if not m:
            m = re.search(
                r"move\s+(?:the\s+)?file\s+(.+?)\s+that\s+is\s+on\s+desktop\s+to\s+(.+?)\s+and\s+rename\s+it\s+to\s+(.+)$",
                t,
                re.IGNORECASE | re.DOTALL,
            )
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_move_file",
                )
            file_ref = self._clean_text(m.group(1))
            src_from = self._home / "Desktop"
            dst_to = self._resolve_dir_alias(m.group(2))
            new_name = self._clean_text(m.group(3))
            src = (src_from / file_ref).resolve()
            dst = (dst_to / new_name).resolve()
            if self._block_system_path(src) or self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_file():
                return (f"Source file not found: `{src}`", "move_file_not_found")
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return (f"Done, I spostato `{src}` in `{dst}`.", "move_file")

        # Move file.
        m = re.search(
            r"move\s+(?:il\s+)?file\s+(.+?)\s+da\s+(.+?)\s+a\s+(.+?)\s+e\s+rinominalo\s+in\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_move_file",
                )
            file_ref = self._clean_text(m.group(1))
            src_from = self._resolve_dir_alias(m.group(2))
            dst_to = self._resolve_dir_alias(m.group(3))
            new_name = self._clean_text(m.group(4))
            src = self._normalize_path_aliases(file_ref) if ("/" in file_ref or file_ref.startswith("~")) else (src_from / file_ref).resolve()
            dst = (dst_to / new_name).resolve()
            if self._block_system_path(src) or self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_file():
                return (f"Source file not found: `{src}`", "move_file_not_found")
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return (f"Done, I spostato `{src}` in `{dst}`.", "move_file")

        m = re.search(
            r"move\s+(?:il\s+)?file\s+(.+?)\s+in\s+(.+?)\s+e\s+rinominalo\s+in\s+(.+)$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_move_file",
                )
            src = self._normalize_path_aliases(m.group(1))
            dst_dir = self._resolve_dir_alias(m.group(2))
            new_name = self._clean_text(m.group(3))
            dst = (dst_dir / new_name).resolve()
            if self._block_system_path(src) or self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_file():
                return (f"Source file not found: `{src}`", "move_file_not_found")
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return (f"Done, I spostato `{src}` in `{dst}`.", "move_file")

        m = re.search(r"move\s+(?:il\s+)?file\s+(.+?)\s+da\s+(.+?)\s+a\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_move_file",
                )
            file_ref = self._clean_text(m.group(1))
            src_from = self._resolve_dir_alias(m.group(2))
            dst_to = self._resolve_dir_alias(m.group(3))
            src = self._normalize_path_aliases(file_ref) if ("/" in file_ref or file_ref.startswith("~")) else (src_from / file_ref).resolve()
            dst = dst_to
            if self._block_system_path(src) or self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_file():
                return (f"Source file not found: `{src}`", "move_file_not_found")
            if dst.exists() and dst.is_dir():
                dst = dst / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return (f"Done, I spostato `{src}` in `{dst}`.", "move_file")

        m = re.search(r"move\s+(?:il\s+)?file\s+(.+?)\s+in\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_move_file",
                )
            src = self._normalize_path_aliases(m.group(1))
            dst = self._normalize_path_aliases(m.group(2))
            if self._block_system_path(src) or self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_file():
                return (f"Source file not found: `{src}`", "move_file_not_found")
            if dst.exists() and dst.is_dir():
                dst = dst / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return (f"Done, I spostato `{src}` in `{dst}`.", "move_file")

        # Rename file.
        m = re.search(r"rename\s+(?:il\s+)?file\s+(.+?)\s+in\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_rename_file",
                )
            src = self._normalize_path_aliases(m.group(1))
            dst_raw = self._clean_text(m.group(2))
            if self._block_system_path(src):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_file():
                return (f"File not found: `{src}`", "rename_file_not_found")
            dst = src.parent / dst_raw if "/" not in dst_raw and "\\" not in dst_raw else self._normalize_path_aliases(dst_raw)
            if self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return (f"Done, I rinominato `{src}` in `{dst}`.", "rename_file")

        # Rename folder.
        m = re.search(r"rename\s+(?:la\s+)?folder\s+(.+?)\s+in\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_rename_folder",
                )
            src = self._normalize_path_aliases(m.group(1))
            dst_raw = self._clean_text(m.group(2))
            if self._block_system_path(src):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not src.exists() or not src.is_dir():
                return (f"Folder not found: `{src}`", "rename_folder_not_found")
            dst = src.parent / dst_raw if "/" not in dst_raw and "\\" not in dst_raw else self._normalize_path_aliases(dst_raw)
            if self._block_system_path(dst):
                return ("Protected path, operation not allowed.", "blocked_path")
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return (f"Done, I rinominato la folder `{src}` in `{dst}`.", "rename_folder")

        # Search files by name in folder.
        m = re.search(r"(?:search|trova)\s+file\s+(?:name\s+)?(.+?)\s+in\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            needle = self._clean_text(m.group(1)).lower()
            base = self._normalize_path_aliases(m.group(2))
            if not base.exists() or not base.is_dir():
                return (f"Folder not found: `{base}`", "search_name_folder_not_found")
            hits: list[Path] = []
            for p in base.rglob("*"):
                if p.is_file() and needle in p.name.lower():
                    hits.append(p)
                    if len(hits) >= 200:
                        break
            if not hits:
                return (f"No file found with name containing `{needle}` in `{base}`.", "search_name_no_hits")
            lines = [f"- {self._display(base, p)}" for p in hits]
            return (f"Found {len(hits)} file in `{base}`:\n" + "\n".join(lines), "search_name")

        # Search text inside files in folder.
        m = re.search(r"search\s+nel\s+content\s+(.+?)\s+in\s+(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m:
            needle = self._clean_text(m.group(1))
            base = self._normalize_path_aliases(m.group(2))
            if not base.exists() or not base.is_dir():
                return (f"Folder not found: `{base}`", "search_content_folder_not_found")
            hits: list[str] = []
            needle_low = needle.lower()
            for p in base.rglob("*"):
                if not p.is_file():
                    continue
                try:
                    content = p.read_text(encoding="utf-8")
                except Exception:
                    continue
                if needle_low in content.lower():
                    hits.append(f"- {self._display(base, p)}")
                    if len(hits) >= 100:
                        break
            if not hits:
                return (f"No content match for `{needle}` in `{base}`.", "search_content_no_hits")
            return (f"Found {len(hits)} files with `{needle}` in `{base}`:\n" + "\n".join(hits), "search_content")

        # Smart replace in file.
        m = re.search(
            r"(?:nel\s+file\s+(.+?)\s+sostituisci\s+(.+?)\s+con\s+(.+)|sostituisci\s+(.+?)\s+con\s+(.+?)\s+nel\s+file\s+(.+))$",
            t,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            if not allow_side_effects:
                return (
                    "Operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to create/edit files.",
                    "blocked_replace_in_file",
                )
            if m.group(1) is not None:
                path_raw = m.group(1)
                old = self._clean_text(m.group(2))
                new = self._clean_text(m.group(3))
            else:
                old = self._clean_text(m.group(4))
                new = self._clean_text(m.group(5))
                path_raw = m.group(6)
            path = self._normalize_path_aliases(path_raw)
            if self._block_system_path(path):
                return ("Protected path, operation not allowed.", "blocked_path")
            if not path.exists() or not path.is_file():
                return (f"File not found: `{path}`", "replace_file_not_found")
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                return (f"File is not textual or not UTF-8 encoded: `{path}`", "replace_file_binary")
            count = content.count(old)
            if count == 0:
                return (f"No occurrence of `{old}` found in `{path}`.", "replace_no_match")
            updated = content.replace(old, new)
            path.write_text(updated, encoding="utf-8")
            return (f"Done, I sostituito {count} occorrenza/e in `{path}`.", "replace_in_file")

        return None
