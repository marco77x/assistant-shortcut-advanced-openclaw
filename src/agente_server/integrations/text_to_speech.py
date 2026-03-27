from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path


class TextToSpeechIntegration:
    def __init__(self) -> None:
        self.enabled = os.getenv("TTS_ENABLED", "true").lower() == "true"
        self.voice = os.getenv("TTS_VOICE", "Emma (Premium)").strip() or "Emma (Premium)"
        self.max_chars = int(os.getenv("TTS_MAX_CHARS", "280"))

    def synthesize_to_m4a(self, text: str) -> str | None:
        if not self.enabled:
            return None

        cleaned = self._clean_text(text)
        if not cleaned:
            return None
        if len(cleaned) > self.max_chars:
            cleaned = cleaned[: self.max_chars].rstrip() + "."

        tmp_dir = Path(tempfile.gettempdir()) / "agente_tts"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        stem = f"tts_{os.getpid()}_{abs(hash(cleaned)) % 100000000}"
        aiff = tmp_dir / f"{stem}.aiff"
        m4a = tmp_dir / f"{stem}.m4a"

        say_proc = subprocess.run(
            ["say", "-v", self.voice, "-o", str(aiff), cleaned],
            check=False,
            capture_output=True,
            text=True,
        )
        if say_proc.returncode != 0 or not aiff.exists():
            return None

        ffmpeg_proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(aiff),
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                str(m4a),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        aiff.unlink(missing_ok=True)
        if ffmpeg_proc.returncode != 0 or not m4a.exists():
            m4a.unlink(missing_ok=True)
            return None
        return str(m4a)

    @staticmethod
    def _clean_text(text: str) -> str:
        out = text.replace("[Assistant]", "").replace("**", "").replace("*", " ")
        out = re.sub(r"\s+", " ", out).strip()
        return out
