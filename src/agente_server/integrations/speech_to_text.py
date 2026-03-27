from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class TranscriptionResult:
    ok: bool
    path: str
    text: str
    error: str = ""


class SpeechToTextIntegration:
    AUDIO_EXT = {".m4a", ".mp3", ".wav", ".caf", ".aac", ".amr", ".aif", ".aiff", ".ogg", ".flac", ".mp4", ".m4v"}

    def __init__(self) -> None:
        self.model = os.getenv("STT_WHISPER_MODEL", "tiny").strip() or "tiny"
        self.language = os.getenv("STT_WHISPER_LANGUAGE", "it").strip() or "it"
        self.timeout_seconds = int(os.getenv("STT_TIMEOUT_SECONDS", "90"))
        self.device = os.getenv("STT_WHISPER_DEVICE", "mps").strip() or "mps"

    def filter_audio_paths(self, paths: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in paths:
            p = Path(raw).expanduser()
            if not p.exists() or not p.is_file():
                continue
            if p.suffix.lower() not in self.AUDIO_EXT:
                continue
            s = str(p)
            if s in seen:
                continue
            seen.add(s)
            out.append(s)
        return out

    def transcribe_many(self, paths: list[str], max_items: int = 2) -> list[TranscriptionResult]:
        results: list[TranscriptionResult] = []
        for p in paths[: max(1, max_items)]:
            results.append(self.transcribe_file(p))
        return results

    def transcribe_file(self, path: str) -> TranscriptionResult:
        src = Path(path).expanduser()
        if not src.exists():
            return TranscriptionResult(ok=False, path=str(src), text="", error="audio file not found")

        with tempfile.TemporaryDirectory(prefix="agente_stt_") as out_dir:
            base_cmd = [
                "whisper",
                str(src),
                "--model",
                self.model,
                "--language",
                self.language,
                "--task",
                "transcribe",
                "--output_dir",
                out_dir,
                "--output_format",
                "txt",
                "--verbose",
                "False",
                "--fp16",
                "False",
            ]
            out_file = Path(out_dir) / f"{src.stem}.txt"
            run_errors: list[str] = []
            for device in [self.device, "cpu"]:
                cmd = [*base_cmd, "--device", device]
                try:
                    proc = subprocess.run(
                        cmd,
                        check=False,
                        capture_output=True,
                        text=True,
                        timeout=self.timeout_seconds,
                    )
                except subprocess.TimeoutExpired:
                    run_errors.append(f"timeout trascrizione audio ({device})")
                    continue
                except Exception as exc:
                    run_errors.append(f"error STT ({device}): {exc}")
                    continue

                if proc.returncode == 0 and out_file.exists():
                    break
                err = (proc.stderr or proc.stdout or "").strip()
                run_errors.append((err or f"whisper produced no output ({device})")[:300])
            else:
                return TranscriptionResult(ok=False, path=str(src), text="", error="; ".join(run_errors)[:500])

            text = out_file.read_text(encoding="utf-8", errors="replace").strip()
            if not text:
                return TranscriptionResult(ok=False, path=str(src), text="", error="audio senza text riconosciuto")
            return TranscriptionResult(ok=True, path=str(src), text=text)
