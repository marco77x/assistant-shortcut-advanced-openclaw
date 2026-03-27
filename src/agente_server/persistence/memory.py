from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path


class MemoryStore:
    def __init__(self, db_path: str | Path = "data/memory.db") -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @property
    def db_path(self) -> str:
        return str(self._db_path)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path)

    def _init_schema(self) -> None:
        conn = self._connect()
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              sender_id TEXT NOT NULL,
              channel TEXT NOT NULL,
              role TEXT NOT NULL,
              text TEXT NOT NULL,
              created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS facts (
              sender_id TEXT NOT NULL,
              key TEXT NOT NULL,
              value TEXT NOT NULL,
              updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
              PRIMARY KEY (sender_id, key)
            )
            """
        )
        conn.commit()
        conn.close()

    def add_message(self, sender_id: str, channel: str, role: str, text: str) -> None:
        conn = self._connect()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO messages(sender_id, channel, role, text) VALUES(?, ?, ?, ?)",
            (sender_id, channel, role, text.strip()),
        )
        conn.commit()
        conn.close()

    def upsert_fact(self, sender_id: str, key: str, value: str) -> None:
        conn = self._connect()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO facts(sender_id, key, value, updated_at)
            VALUES(?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(sender_id, key)
            DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
            """,
            (sender_id, key, value.strip()),
        )
        conn.commit()
        conn.close()

    def set_last_attachments(self, sender_id: str, attachments: list[str]) -> None:
        cleaned = [str(x).strip() for x in attachments if str(x).strip()]
        if not cleaned:
            return
        self.upsert_fact(sender_id, "last_attachments", json.dumps(cleaned[:8], ensure_ascii=False))

    def get_last_attachments(self, sender_id: str) -> list[str]:
        facts = self.get_facts(sender_id)
        raw = facts.get("last_attachments", "").strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(parsed, list):
            return []
        out: list[str] = []
        for item in parsed:
            s = str(item).strip()
            if s:
                out.append(s)
        return out[:8]

    def learn_from_text(self, sender_id: str, text: str, mode: str = "conservative") -> None:
        lowered = text.lower()

        # Simple profile extraction from message patterns.
        name_match = re.search(r"\\bmy name is\\s+([A-Za-z'`-]{2,30})", text, re.IGNORECASE)
        if name_match:
            self.upsert_fact(sender_id, "name", name_match.group(1).strip())

        if "i do not want" in lowered or "do not mention" in lowered:
            self.upsert_fact(sender_id, "style_preference", text.strip())
        elif "preferisco" in lowered:
            self.upsert_fact(sender_id, "style_preference", text.strip())

        if mode.lower().strip() == "aggressive":
            self._learn_aggressive(sender_id, text)

    def _learn_aggressive(self, sender_id: str, text: str) -> None:
        clean = " ".join((text or "").split()).strip()
        low = clean.lower()
        if not clean:
            return

        # Capture direct constraints and goals.
        self._capture_pattern(sender_id, "constraint", clean, [r"\bi do not want\b", r"\bavoid\b", r"\bnever\b"])
        self._capture_pattern(sender_id, "goal", clean, [r"\bwould like\b", r"\bgoal\b", r"\bi need\b"])
        self._capture_pattern(sender_id, "priority", clean, [r"\bpriority\b", r"\burgent\b", r"\bimportant\b"])

        # Capture project/topic cues.
        project_match = re.search(
            r"\bproject(?:\s+priority)?(?:\s+priority)?\s*(?:[=:]|e['’]|=)?\s*([A-Za-z0-9._-]{2,60})",
            clean,
            re.IGNORECASE,
        )
        if project_match:
            self.upsert_fact(sender_id, "project_current", project_match.group(1).strip())

        # Capture preference polarity.
        likes = re.findall(r"\b(?:mi piace|preferisco)\s+([A-Za-z0-9._ -]{2,60})", clean, flags=re.IGNORECASE)
        dislikes = re.findall(r"\b(?:i do not like|hate|avoid)\s+([A-Za-z0-9._ -]{2,60})", clean, flags=re.IGNORECASE)
        if likes:
            self._merge_list_fact(sender_id, "likes", likes)
        if dislikes:
            self._merge_list_fact(sender_id, "dislikes", dislikes)

        # Build/update top interests from language usage.
        tokens = re.findall(r"[A-Za-z0-9._-]{3,}", low)
        stop = {
            "hi", "how", "are", "today", "tomorrow", "then", "so", "because", "why",
            "assistant", "marco", "questo", "quello", "quella", "della", "delle", "degli",
            "nella", "nelle", "sono", "faccio", "facciamo", "voglio", "would like", "serve",
            "also", "only", "do", "done", "proceed", "now", "after", "before",
            "mac", "mini", "server", "file", "folder",
        }
        signal = [t for t in tokens if t not in stop and not t.isdigit()]
        if signal:
            self._merge_interest_counts(sender_id, signal)

    def _capture_pattern(self, sender_id: str, key: str, text: str, patterns: list[str]) -> None:
        low = text.lower()
        if not any(re.search(p, low) for p in patterns):
            return
        # Keep latest 6 lines per bucket.
        existing = self.get_facts(sender_id).get(key, "").strip()
        items = [x.strip() for x in existing.split(" || ") if x.strip()]
        if text not in items:
            items.append(text)
        self.upsert_fact(sender_id, key, " || ".join(items[-6:]))

    def _merge_list_fact(self, sender_id: str, key: str, values: list[str]) -> None:
        existing = self.get_facts(sender_id).get(key, "").strip()
        current = [x.strip().lower() for x in existing.split(",") if x.strip()]
        for raw in values:
            val = " ".join(raw.split()).strip().lower()
            if not val:
                continue
            if val not in current:
                current.append(val)
        self.upsert_fact(sender_id, key, ", ".join(current[-20:]))

    def _merge_interest_counts(self, sender_id: str, tokens: list[str]) -> None:
        facts = self.get_facts(sender_id)
        raw = facts.get("interests_counter_json", "").strip()
        data: dict[str, int] = {}
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        try:
                            data[str(k)] = int(v)
                        except Exception:
                            continue
            except Exception:
                pass

        counts = Counter(tokens)
        for k, v in counts.items():
            if len(k) < 3:
                continue
            data[k] = max(0, int(data.get(k, 0))) + int(v)

        # Keep compact top N for prompt use.
        top = sorted(data.items(), key=lambda x: (-x[1], x[0]))[:80]
        top_dict = {k: v for k, v in top}
        top_terms = [k for k, _ in top[:12]]
        self.upsert_fact(sender_id, "interests_counter_json", json.dumps(top_dict, ensure_ascii=False))
        self.upsert_fact(sender_id, "interests_top", ", ".join(top_terms))

    def get_facts(self, sender_id: str) -> dict[str, str]:
        conn = self._connect()
        cur = conn.cursor()
        cur.execute(
            "SELECT key, value FROM facts WHERE sender_id = ? ORDER BY key ASC",
            (sender_id,),
        )
        rows = cur.fetchall()
        conn.close()
        return {str(k): str(v) for k, v in rows}

    def get_recent_messages(self, sender_id: str, limit: int = 6) -> list[tuple[str, str]]:
        conn = self._connect()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT role, text
            FROM messages
            WHERE sender_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (sender_id, limit),
        )
        rows = cur.fetchall()
        conn.close()
        rows.reverse()
        return [(str(role), str(text)) for role, text in rows]

    def get_recent_messages_cross_scope(
        self,
        base_sender_id: str,
        limit: int = 20,
    ) -> list[tuple[str, str, str]]:
        conn = self._connect()
        cur = conn.cursor()
        like = f"{base_sender_id}::agent::%"
        cur.execute(
            """
            SELECT sender_id, role, text
            FROM messages
            WHERE sender_id = ? OR sender_id LIKE ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (base_sender_id, like, max(1, int(limit))),
        )
        rows = cur.fetchall()
        conn.close()
        rows.reverse()
        return [(str(sender_id), str(role), str(text)) for sender_id, role, text in rows]

    def get_recent_messages_cross_scope_verbose(
        self,
        base_sender_id: str,
        limit: int = 40,
    ) -> list[dict[str, str]]:
        conn = self._connect()
        cur = conn.cursor()
        like = f"{base_sender_id}::agent::%"
        cur.execute(
            """
            SELECT sender_id, channel, role, text, created_at
            FROM messages
            WHERE sender_id = ? OR sender_id LIKE ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (base_sender_id, like, max(1, int(limit))),
        )
        rows = cur.fetchall()
        conn.close()
        rows.reverse()
        out: list[dict[str, str]] = []
        for sender_id, channel, role, text, created_at in rows:
            out.append(
                {
                    "sender_id": str(sender_id),
                    "channel": str(channel),
                    "role": str(role),
                    "text": str(text),
                    "created_at": str(created_at),
                }
            )
        return out

    def sync_scope_facts(self, base_sender_id: str, scoped_sender_id: str, keys: list[str]) -> None:
        if not base_sender_id or not scoped_sender_id or base_sender_id == scoped_sender_id:
            return
        base = self.get_facts(base_sender_id)
        if not base:
            return
        scoped = self.get_facts(scoped_sender_id)
        for key in keys:
            value = (base.get(key) or "").strip()
            if not value:
                continue
            if (scoped.get(key) or "").strip() == value:
                continue
            self.upsert_fact(scoped_sender_id, key, value)

    def list_scoped_sender_ids(self, base_sender_id: str, limit: int = 60) -> list[str]:
        conn = self._connect()
        cur = conn.cursor()
        like = f"{base_sender_id}::agent::%"
        cur.execute(
            """
            SELECT DISTINCT sender_id
            FROM messages
            WHERE sender_id = ? OR sender_id LIKE ?
            ORDER BY sender_id ASC
            LIMIT ?
            """,
            (base_sender_id, like, max(1, int(limit))),
        )
        rows = [str(x[0]) for x in cur.fetchall() if x and x[0]]
        conn.close()
        return rows

    def build_context_block(self, sender_id: str) -> str:
        facts = self.get_facts(sender_id)
        recent = self.get_recent_messages(sender_id, limit=6)

        parts: list[str] = []
        if facts:
            facts_lines = [f"- {k}: {v}" for k, v in facts.items()]
            parts.append("Fatti utente noti:\n" + "\n".join(facts_lines))

        if recent:
            rec_lines = [f"- {role}: {text}" for role, text in recent]
            parts.append("Cronologia recente:\n" + "\n".join(rec_lines))

        if not parts:
            return ""

        return "\n\n".join(parts)
