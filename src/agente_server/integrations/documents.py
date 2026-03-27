from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

try:
    from pypdf import PdfReader
except Exception:  # pragma: no cover
    PdfReader = None


class DocumentIntegration:
    TEXT_EXT = {
        ".txt",
        ".md",
        ".json",
        ".csv",
        ".py",
        ".js",
        ".ts",
        ".html",
        ".css",
        ".xml",
        ".yaml",
        ".yml",
        ".log",
    }
    IMAGE_EXT = {".png", ".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".webp"}
    PDF_EXT = {".pdf"}

    def detect_path(self, text: str) -> Path | None:
        paths = self.detect_paths(text, max_items=1)
        return paths[0] if paths else None

    def detect_paths(self, text: str, max_items: int = 3) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()

        quoted = re.findall(r'"([^"]+)"', text)
        for cand in quoted:
            p = Path(cand).expanduser()
            key = str(p)
            if p.exists() and key not in seen:
                seen.add(key)
                found.append(p)
                if len(found) >= max_items:
                    return found

        slash_path = re.findall(r"(/[^\\s]+)", text)
        for cand in slash_path:
            p = Path(cand).expanduser()
            key = str(p)
            if p.exists() and key not in seen:
                seen.add(key)
                found.append(p)
                if len(found) >= max_items:
                    return found

        return found

    def analyze_path(self, path: Path, max_chars: int = 12000) -> str:
        p = path.expanduser().resolve()
        if not p.exists():
            return f"Path not found: {p}"

        if p.is_dir():
            items = sorted(p.iterdir(), key=lambda x: x.name.lower())[:30]
            lines = [f"Folder: {p}", "Contents (max 30):"]
            lines.extend(f"- {x.name}" for x in items)
            return "\\n".join(lines)

        ext = p.suffix.lower()
        lines = [f"File: {p}", f"Dimensione: {p.stat().st_size} bytes"]

        if ext in self.TEXT_EXT:
            data = p.read_text(encoding="utf-8", errors="replace")
            preview = data[:max_chars]
            lines.append("Anteprima:")
            lines.append(preview if preview else "(vuoto)")
            return "\\n".join(lines)

        if ext in self.PDF_EXT:
            pdf_text = self._extract_pdf_text(p, max_chars=max_chars)
            if pdf_text:
                lines.append("Testo PDF:")
                lines.append(pdf_text)
                return "\n".join(lines)

            ocr_pdf = self._ocr_pdf_first_page(p, max_chars=max_chars)
            if ocr_pdf:
                lines.append("Testo OCR PDF (prima pagina):")
                lines.append(ocr_pdf)
                return "\n".join(lines)

        if ext in self.IMAGE_EXT:
            ocr = self._ocr_image(p, max_chars=max_chars)
            if ocr:
                lines.append("Testo OCR:")
                lines.append(ocr)
                return "\\n".join(lines)

        mdls = self._run(["mdls", str(p)])
        if mdls:
            lines.append("Metadata:")
            lines.append(mdls[:3000])

        strings_preview = self._run(["/bin/zsh", "-lc", f"strings -n 8 {self._sq(str(p))} | head -n 80"])
        if strings_preview:
            lines.append("Text excerpt:")
            lines.append(strings_preview[:5000])

        return "\\n".join(lines)

    def _extract_pdf_text(self, path: Path, max_chars: int = 12000) -> str:
        if PdfReader is None:
            return ""
        try:
            reader = PdfReader(str(path))
            chunks: list[str] = []
            total = 0
            for page in reader.pages:
                txt = (page.extract_text() or "").strip()
                if not txt:
                    continue
                chunks.append(txt)
                total += len(txt)
                if total >= max_chars:
                    break
            if not chunks:
                return ""
            return "\n\n".join(chunks)[:max_chars]
        except Exception:
            return ""

    def _ocr_pdf_first_page(self, path: Path, max_chars: int = 12000) -> str:
        with tempfile.NamedTemporaryFile(prefix="agente_pdf_ocr_", suffix=".png", delete=False) as tmp:
            png_path = Path(tmp.name)
        try:
            conv = subprocess.run(
                ["sips", "-s", "format", "png", str(path), "--out", str(png_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            if conv.returncode != 0 or not png_path.exists():
                return ""
            return self._ocr_image(png_path, max_chars=max_chars)
        finally:
            if png_path.exists():
                png_path.unlink(missing_ok=True)

    @staticmethod
    def _run(cmd: list[str]) -> str:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if proc.returncode != 0:
            return ""
        return proc.stdout.strip()

    @staticmethod
    def _sq(text: str) -> str:
        return "'" + text.replace("'", "'\\''") + "'"

    def _ocr_image(self, path: Path, max_chars: int = 12000) -> str:
        img_path = str(path)
        cleanup_path: Path | None = None
        ext = path.suffix.lower()
        if ext in {".heic", ".heif"}:
            with tempfile.NamedTemporaryFile(prefix="agente_ocr_", suffix=".png", delete=False) as tmp:
                cleanup_path = Path(tmp.name)
            conv = subprocess.run(
                ["sips", "-s", "format", "png", img_path, "--out", str(cleanup_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            if conv.returncode != 0:
                if cleanup_path.exists():
                    cleanup_path.unlink(missing_ok=True)
                return ""
            img_path = str(cleanup_path)

        try:
            for lang in ("ita+eng", "eng"):
                proc = subprocess.run(
                    ["tesseract", img_path, "stdout", "-l", lang, "--psm", "6"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                txt = (proc.stdout or "").strip()
                if proc.returncode == 0 and txt:
                    return txt[:max_chars]
            return ""
        finally:
            if cleanup_path is not None and cleanup_path.exists():
                cleanup_path.unlink(missing_ok=True)
