from __future__ import annotations

import asyncio
import logging
import sqlite3
import re
from collections.abc import AsyncGenerator
from pathlib import Path
from urllib.parse import unquote, urlparse

from agente_server.channels.base import Channel
from agente_server.models import UserMessage

logger = logging.getLogger(__name__)


class IMessageChannel(Channel):
    name = "imessage"

    def __init__(self, allowed_buddies: set[str], poll_seconds: int = 8) -> None:
        self._allowed_buddies = allowed_buddies
        self._poll_seconds = poll_seconds
        self._running = False
        self._last_rowid = 0
        self._chat_db = Path.home() / "Library" / "Messages" / "chat.db"

    async def start(self) -> None:
        self._running = True
        # Avoid replaying historical messages at startup.
        try:
            conn = sqlite3.connect(self._chat_db)
            cur = conn.cursor()
            cur.execute("SELECT COALESCE(MAX(ROWID), 0) FROM message")
            val = cur.fetchone()
            self._last_rowid = int(val[0] or 0)
            conn.close()
        except sqlite3.Error as exc:
            logger.warning("iMessage startup ROWID probe failed: %s", exc)

    async def stop(self) -> None:
        self._running = False

    async def send_message(self, recipient_id: str, text: str) -> None:
        # Uses Messages app to send a direct iMessage to a buddy handle.
        import subprocess

        script = """
        on run argv
          set recipientId to item 1 of argv
          set messageText to item 2 of argv
          tell application "Messages"
            set targetService to 1st service whose service type = iMessage
            set targetBuddy to buddy recipientId of targetService
            send messageText to targetBuddy
          end tell
        end run
        """

        for chunk in self._split_for_imessage(text, max_len=900):
            proc = subprocess.run(["osascript", "-e", script, recipient_id, chunk], check=False, capture_output=True, text=True)
            if proc.returncode != 0:
                logger.warning("iMessage send failed recipient=%s err=%s", recipient_id, (proc.stderr or "").strip())
                return
            # Keep chunks ordered and avoid flooding Messages scripting bridge.
            await asyncio.sleep(0.12)

    @staticmethod
    def _split_for_imessage(text: str, max_len: int = 900) -> list[str]:
        raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
        # Remove control chars except newline/tab.
        raw = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw).strip()
        if not raw:
            return ["..."]
        if len(raw) <= max_len:
            return [raw]

        parts: list[str] = []
        current = ""
        for para in raw.split("\n"):
            para = para.strip()
            if not para:
                continue
            candidate = para if not current else (current + "\n" + para)
            if len(candidate) <= max_len:
                current = candidate
                continue
            if current:
                parts.append(current)
                current = ""
            # hard split long paragraph
            while len(para) > max_len:
                cut = para.rfind(" ", 0, max_len)
                if cut < max_len // 2:
                    cut = max_len
                parts.append(para[:cut].rstrip())
                para = para[cut:].lstrip()
            current = para
        if current:
            parts.append(current)
        return parts or [raw[:max_len]]

    async def send_audio_file(self, recipient_id: str, file_path: str) -> None:
        import subprocess

        p = Path(file_path).expanduser()
        if not p.exists():
            logger.warning("iMessage audio send skipped, file not found: %s", p)
            return

        script = """
        on run argv
          set recipientId to item 1 of argv
          set mediaPath to item 2 of argv
          set mediaFile to POSIX file mediaPath
          tell application "Messages"
            set targetService to 1st service whose service type = iMessage
            set targetBuddy to buddy recipientId of targetService
            send mediaFile to targetBuddy
          end tell
        end run
        """
        proc = subprocess.run(
            ["osascript", "-e", script, recipient_id, str(p)],
            check=False,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            logger.warning("iMessage audio send failed recipient=%s err=%s", recipient_id, (proc.stderr or "").strip())

    async def iter_messages(self) -> AsyncGenerator[UserMessage, None]:
        while self._running:
            if not self._chat_db.exists():
                await asyncio.sleep(self._poll_seconds)
                continue

            try:
                conn = sqlite3.connect(self._chat_db)
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT
                      m.ROWID,
                      h.id,
                      COALESCE(m.text, ''),
                      m.is_from_me,
                      COALESCE(GROUP_CONCAT(a.filename, '||'), '')
                    FROM message m
                    JOIN handle h ON h.ROWID = m.handle_id
                    LEFT JOIN message_attachment_join maj ON maj.message_id = m.ROWID
                    LEFT JOIN attachment a ON a.ROWID = maj.attachment_id
                    WHERE m.ROWID > ?
                    GROUP BY m.ROWID, h.id, m.text, m.is_from_me
                    ORDER BY m.ROWID ASC
                    """,
                    (self._last_rowid,),
                )
                rows = cur.fetchall()
                conn.close()
            except sqlite3.Error as exc:
                logger.warning("iMessage chat.db read failed: %s", exc)
                rows = []

            for rowid, handle_id, text, is_from_me, attachment_blob in rows:
                self._last_rowid = max(self._last_rowid, int(rowid))
                sender = str(handle_id)
                if self._allowed_buddies and sender not in self._allowed_buddies:
                    continue
                clean_text = (text or "").strip()
                attachments = self._parse_attachments(attachment_blob)
                if not clean_text and not attachments:
                    continue
                # Prevent self-chat loops:
                # - skip outbound assistant text messages ([Assistant]...)
                # - skip outbound media-only messages (e.g. TTS audio attachments)
                if int(is_from_me) == 1 and (clean_text.startswith("[") or (not clean_text and attachments)):
                    continue
                if not clean_text and attachments:
                    clean_text = "Analizza gli allegati ricevuti."
                yield self.mk_user_message(
                    sender_id=sender,
                    text=clean_text,
                    metadata={"rowid": rowid, "attachments": attachments},
                )

            await asyncio.sleep(self._poll_seconds)

    @staticmethod
    def _parse_attachments(raw: str) -> list[str]:
        if not raw:
            return []
        items: list[str] = []
        seen: set[str] = set()
        for part in raw.split("||"):
            p = IMessageChannel._normalize_attachment_path(part.strip())
            if not p:
                continue
            if p in seen:
                continue
            seen.add(p)
            items.append(p)
        return items

    @staticmethod
    def _normalize_attachment_path(value: str) -> str | None:
        if not value:
            return None
        out = value
        if out.startswith("file://"):
            parsed = urlparse(out)
            out = unquote(parsed.path or "")
        if out.startswith("~"):
            out = str(Path(out).expanduser())
        return out.strip() or None
