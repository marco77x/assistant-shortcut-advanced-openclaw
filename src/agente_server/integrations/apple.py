from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path


class AppleIntegration:
    def __init__(self, allow_side_effects: bool = False) -> None:
        self.allow_side_effects = allow_side_effects

    @staticmethod
    def _escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"')

    @staticmethod
    def _run(script: str) -> str:
        try:
            proc = subprocess.run(
                ["osascript", "-e", script],
                check=False,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            return "ERROR: timeout AppleScript"
        if proc.returncode != 0:
            return f"ERROR: {proc.stderr.strip()}"
        return proc.stdout.strip()

    def list_reminders(self, limit: int = 10) -> str:
        script = f'''
        tell application "Reminders"
          set allRem to reminders of default list
          set outText to ""
          set maxItems to {limit}
          set n to (count of allRem)
          if n > maxItems then set n to maxItems
          repeat with i from 1 to n
            set outText to outText & name of item i of allRem & "\\n"
          end repeat
          return outText
        end tell
        '''
        return self._run(script)

    def create_reminder(self, text: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to create Reminders"
        safe_text = self._escape(text)
        script = f'''
        tell application "Reminders"
          tell default list
            make new reminder with properties {{name:"{safe_text}"}}
          end tell
          return "OK"
        end tell
        '''
        return self._run(script)

    def list_calendar_events(self, days_ahead: int = 3) -> str:
        script = f'''
        tell application "Calendar"
          set startDate to current date
          set endDate to startDate + ({days_ahead} * days)
          set outText to ""
          repeat with c in calendars
            set eventsList to (every event of c whose start date >= startDate and start date <= endDate)
            repeat with e in eventsList
              set outText to outText & (summary of e) & " @ " & ((start date of e) as text) & "\\n"
            end repeat
          end repeat
          return outText
        end tell
        '''
        return self._run(script)

    def create_calendar_event(self, title: str, start_dt: datetime, duration_minutes: int = 60) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to create Calendar events"

        safe_title = self._escape(title)
        year = start_dt.year
        month = start_dt.month
        day = start_dt.day
        hour = start_dt.hour
        minute = start_dt.minute

        script = f'''
        tell application "Calendar"
          set eventStart to current date
          set year of eventStart to {year}
          set month of eventStart to {month}
          set day of eventStart to {day}
          set hours of eventStart to {hour}
          set minutes of eventStart to {minute}
          set seconds of eventStart to 0
          set eventEnd to eventStart + ({duration_minutes} * minutes)
          set targetCalendar to first calendar
          tell targetCalendar
            make new event with properties {{summary:"{safe_title}", start date:eventStart, end date:eventEnd}}
          end tell
          return "OK"
        end tell
        '''
        return self._run(script)

    def list_notess(self, limit: int = 12) -> str:
        script = f'''
        tell application "Notes"
          set outText to ""
          set maxItems to {limit}
          set n to 0
          repeat with a in accounts
            repeat with f in folders of a
              repeat with notesItem in notess of f
                set n to n + 1
                set outText to outText & name of notesItem & "\\n"
                if n >= maxItems then return outText
              end repeat
            end repeat
          end repeat
          return outText
        end tell
        '''
        return self._run(script)

    def quick_notes(self, title: str, body: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to create Notes"

        safe_title = self._escape(title)
        safe_body = self._escape(body)
        script = f'''
        tell application "Notes"
          tell account "iCloud"
            make new notes with properties {{name:"{safe_title}", body:"{safe_body}"}}
          end tell
        end tell
        return "OK"
        '''
        return self._run(script)



    def list_stickies(self, limit: int = 20) -> str:
        script = f"""
        tell application "Stickies"
          set notessList to every notes
          set outText to ""
          set maxItems to {limit}
          set n to (count of notessList)
          if n > maxItems then set n to maxItems
          repeat with i from 1 to n
            set d to item i of notessList
            set outText to outText & (name of d as text) & " | " & (modification date of d as text) & "\n"
          end repeat
          return outText
        end tell
        """
        return self._run(script)

    def read_sticky(self, title: str) -> str:
        safe_title = self._escape(title)
        script = f"""
        tell application "Stickies"
          try
            set targetNote to first notes whose name is "{safe_title}"
            return text of targetNote as text
          on error errMsg
            return "ERROR: " & errMsg
          end try
        end tell
        """
        return self._run(script)

    def create_sticky(self, title: str, body: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to create Memo"

        safe_title = self._escape(title)
        safe_body = self._escape(body)
        script = f"""
        tell application "Stickies"
          try
            set n to make new notes with properties {{name:"{safe_title}", text:"{safe_body}"}}
            return "OK"
          on error
            set n to make new notes
            set name of n to "{safe_title}"
            set text of n to "{safe_body}"
            return "OK"
          end try
        end tell
        """
        return self._run(script)

    def update_sticky(self, title: str, body: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to update Memo"

        safe_title = self._escape(title)
        safe_body = self._escape(body)
        script = f"""
        tell application "Stickies"
          try
            set targetNote to first notes whose name is "{safe_title}"
            set text of targetNote to "{safe_body}"
            return "OK"
          on error errMsg
            return "ERROR: " & errMsg
          end try
        end tell
        """
        return self._run(script)

    def delete_sticky(self, title: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to delete Memo"

        safe_title = self._escape(title)
        script = f"""
        tell application "Stickies"
          try
            set targetNote to first notes whose name is "{safe_title}"
            delete targetNote
            return "OK"
          on error errMsg
            return "ERROR: " & errMsg
          end try
        end tell
        """
        return self._run(script)



    def read_notes_by_title(self, title: str) -> str:
        safe_title = self._escape(title)
        script = f"""
        tell application "Notes"
          repeat with a in accounts
            repeat with f in folders of a
              repeat with n in notess of f
                if name of n is "{safe_title}" then
                  return body of n
                end if
              end repeat
            end repeat
          end repeat
          return "ERROR: note not found"
        end tell
        """
        return self._run(script)

    def update_notes_by_title(self, title: str, body: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to update Notes"
        safe_title = self._escape(title)
        safe_body = self._escape(body)
        script = f"""
        tell application "Notes"
          repeat with a in accounts
            repeat with f in folders of a
              repeat with n in notess of f
                if name of n is "{safe_title}" then
                  set body of n to "{safe_body}"
                  return "OK"
                end if
              end repeat
            end repeat
          end repeat
          return "ERROR: note not found"
        end tell
        """
        return self._run(script)

    def delete_notes_by_title(self, title: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to delete Notes"
        safe_title = self._escape(title)
        script = f"""
        tell application "Notes"
          repeat with a in accounts
            repeat with f in folders of a
              repeat with n in notess of f
                if name of n is "{safe_title}" then
                  delete n
                  return "OK"
                end if
              end repeat
            end repeat
          end repeat
          return "ERROR: note not found"
        end tell
        """
        return self._run(script)



    @staticmethod
    def _safe_filename(value: str, fallback: str = "documento") -> str:
        cleaned = "".join(ch if ch.isalnum() or ch in {" ", "-", "_"} else " " for ch in (value or "")).strip()
        cleaned = "_".join(cleaned.split())
        return cleaned[:80] or fallback

    @staticmethod
    def _run_cmd(args: list[str]) -> str:
        try:
            proc = subprocess.run(args, check=False, capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            return "ERROR: timeout command"
        if proc.returncode != 0:
            return f"ERROR: {(proc.stderr or proc.stdout).strip()}"
        return "OK"

    @staticmethod
    def _documents_dir() -> Path:
        return Path.home() / "Documents"

    def open_pages(self) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to open Pages"
        return self._run_cmd(["open", "-a", "Pages"])

    def open_numbers(self) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to open Numbers"
        return self._run_cmd(["open", "-a", "Numbers"])

    def create_pages_document(self, title: str, body: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to create Pages document"
        docs = self._documents_dir()
        docs.mkdir(parents=True, exist_ok=True)
        stem = self._safe_filename(title, fallback="pages_documento")
        path = docs / f"{stem}.txt"
        path.write_text(body or "", encoding="utf-8")
        out = self._run_cmd(["open", "-a", "Pages", str(path)])
        if out.startswith("ERROR:"):
            return out
        return str(path)

    def create_numbers_sheet(self, title: str, data_text: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to create Numbers sheet"
        docs = self._documents_dir()
        docs.mkdir(parents=True, exist_ok=True)
        stem = self._safe_filename(title, fallback="numbers_foglio")
        path = docs / f"{stem}.csv"
        normalized = (data_text or "").replace(";", "\n")
        path.write_text(normalized, encoding="utf-8")
        out = self._run_cmd(["open", "-a", "Numbers", str(path)])
        if out.startswith("ERROR:"):
            return out
        return str(path)

    def list_pages_files(self, limit: int = 20) -> str:
        docs = self._documents_dir()
        if not docs.exists():
            return ""
        candidates: list[Path] = []
        for ext in ("*.pages", "*.txt", "*.rtf", "*.docx"):
            candidates.extend(docs.glob(ext))
        items = sorted({p for p in candidates if p.is_file()}, key=lambda x: x.stat().st_mtime, reverse=True)[:limit]
        lines = []
        for f in items:
            dt = datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            lines.append(f"{f.name} | {dt}")
        return "\n".join(lines)

    def list_numbers_files(self, limit: int = 20) -> str:
        docs = self._documents_dir()
        if not docs.exists():
            return ""
        candidates: list[Path] = []
        for ext in ("*.numbers", "*.csv", "*.tsv"):
            candidates.extend(docs.glob(ext))
        items = sorted({p for p in candidates if p.is_file()}, key=lambda x: x.stat().st_mtime, reverse=True)[:limit]
        lines = []
        for f in items:
            dt = datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            lines.append(f"{f.name} | {dt}")
        return "\n".join(lines)



    def open_keynotes(self) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to open Keynotes"
        return self._run_cmd(["open", "-a", "Keynotes"])

    def create_keynotes_presentation(self, title: str, body: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to create Keynotes presentation"
        docs = self._documents_dir()
        docs.mkdir(parents=True, exist_ok=True)
        stem = self._safe_filename(title, fallback="presentazione")
        outline_path = docs / f"{stem}_outline.txt"
        outline_path.write_text(f"Titolo: {title}\n\nContenuto:\n{body}\n", encoding="utf-8")

        safe_title = self._escape(title)
        safe_body = self._escape(body)
        script = f"""
        tell application "Keynotes"
          activate
          set d to make new document
          try
            tell slide 1 of d
              set object text of default title item to "{safe_title}"
              set object text of default body item to "{safe_body}"
            end tell
          end try
          return "OK"
        end tell
        """
        out = self._run(script)
        if out.startswith("ERROR:"):
            self._run_cmd(["open", "-a", "Keynotes"])
            return f"Outline creato: {outline_path}"
        return f"Presentazione avviata in Keynotes. Outline: {outline_path}"

    def list_keynotes_files(self, limit: int = 20) -> str:
        docs = self._documents_dir()
        if not docs.exists():
            return ""
        candidates: list[Path] = []
        for ext in ("*.key", "*.pptx"):
            candidates.extend(docs.glob(ext))
        items = sorted({p for p in candidates if p.is_file()}, key=lambda x: x.stat().st_mtime, reverse=True)[:limit]
        lines = []
        for f in items:
            dt = datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            lines.append(f"{f.name} | {dt}")
        return "\n".join(lines)

    def draft_mail(self, to_addr: str, subject: str, content: str) -> str:
        if not self.allow_side_effects:
            return "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to draft Mail"

        to_addr = self._escape(to_addr)
        subject = self._escape(subject)
        content = self._escape(content)
        script = f'''
        tell application "Mail"
          set newMessage to make new outgoing message with properties {{subject:"{subject}", content:"{content}"}}
          tell newMessage
            make new to recipient at end of to recipients with properties {{address:"{to_addr}"}}
          end tell
          return "OK"
        end tell
        '''
        return self._run(script)

    def list_unread_mail(self, limit: int = 20) -> str:
        script = f'''
        tell application "Mail"
          set outText to ""
          set maxItems to {limit}
          set n to 0
          repeat with acc in accounts
            try
              set boxRef to mailbox "INBOX" of acc
              set msgs to (every message of boxRef whose read status is false)
              repeat with m in msgs
                set n to n + 1
                set s1 to sender of m
                set s2 to subject of m
                set s3 to (date received of m as text)
                set outText to outText & s1 & " | " & s2 & " | " & s3 & "\\n"
                if n >= maxItems then return outText
              end repeat
            end try
          end repeat
          return outText
        end tell
        '''
        return self._run(script)

    def list_recent_mail(self, limit: int = 20, unread_only: bool = False) -> str:
        unread_filter = ' whose read status is false' if unread_only else ''
        script = f'''
        tell application "Mail"
          set outText to ""
          set maxItems to {limit}
          set n to 0
          repeat with acc in accounts
            try
              set boxRef to mailbox "INBOX" of acc
              set msgs to (every message of boxRef{unread_filter})
              repeat with m in msgs
                set n to n + 1
                set s1 to sender of m
                set s2 to subject of m
                set s3 to (date received of m as text)
                set outText to outText & s1 & " | " & s2 & " | " & s3 & "\\n"
                if n >= maxItems then return outText
              end repeat
            end try
          end repeat
          return outText
        end tell
        '''
        return self._run(script)
