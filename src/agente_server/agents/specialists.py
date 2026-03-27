from __future__ import annotations

import asyncio
import json
import re
import shlex
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from agente_server.agents.system_prompts import (
    APPLE_AGENT_SYSTEM_PROMPT,
    AUTOMATION_AGENT_SYSTEM_PROMPT,
    DOCUMENT_AGENT_SYSTEM_PROMPT,
    FILE_OPS_INTENT_PROMPT,
    FILE_OPS_NORMALIZER_PROMPT,
    GENERAL_SYSTEM_PROMPT,
    KNOWLEDGE_AGENT_SYSTEM_PROMPT,
    MONITOR_AGENT_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    RESEARCH_AGENT_SYSTEM_PROMPT,
)
from agente_server.integrations.apple import AppleIntegration
from agente_server.integrations.automation import AutomationIntegration
from agente_server.integrations.browser_automation import BrowserAutomationIntegration
from agente_server.integrations.custom_agents import CustomAgentsStore
from agente_server.integrations.documents import DocumentIntegration
from agente_server.integrations.homekit_shortcuts import HomeKitShortcutsIntegration
from agente_server.integrations.jdownloader import JDownloaderIntegration
from agente_server.integrations.knowledge import KnowledgeIntegration
from agente_server.integrations.local_fs import LocalFileManager
from agente_server.integrations.mac_control import MacControlIntegration
from agente_server.integrations.monitor import MonitorIntegration
from agente_server.integrations.notion import NotionIntegration
from agente_server.integrations.task_exec import TaskExecPolicy, TaskExecPolicyStore
from agente_server.integrations.web_search import WebSearchIntegration
from agente_server.llm.base import LLMProvider
from agente_server.models import AgentReply


class PlannerAgent:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, text: str) -> AgentReply:
        out = await self._llm.complete(PLANNER_SYSTEM_PROMPT, text)
        return AgentReply(text=out, agent_name="Assistant", actions=[])


class AppleAppsAgent:
    def __init__(
        self,
        llm: LLMProvider,
        apple: AppleIntegration,
        jdownloader: JDownloaderIntegration | None = None,
        notion: NotionIntegration | None = None,
    ) -> None:
        self._llm = llm
        self._apple = apple
        self._homekit = HomeKitShortcutsIntegration(allow_side_effects=apple.allow_side_effects, prefix="HK_")
        self._jd = jdownloader
        self._notion = notion

    @staticmethod
    def _is_error(result: str) -> bool:
        return result.startswith("ERROR:") or result.startswith("Blocked:")

    async def _normalize_apple_intent(self, text: str) -> str:
        prompt = (
            "Convert the user request into ONE canonical operational command for Apple tools. "
            "Reply ONLY with one command line or NONE. "
            "Valid examples: show me the latest 3 emails; show the latest 5 unread emails; "
            "show i reminders; create reminders chiama Luca tomorrow at 10; "
            "quali events hor tomorrow; create event tomorrow at 18 review project; show le notes; "
            "status jdownloader; download attivi jdownloader; coda jdownloader; "
            "run shortcut ShortcutName; launch shortcut ShortcutName; "
            "status notion; search notion project x; show pages notion; "
            "create pagina notion titolo Roadmap text key points."
        )
        try:
            out = (await self._llm.complete(prompt, text)).strip()
        except Exception:
            return ""
        out = re.sub(r"^```(?:text)?", "", out, flags=re.IGNORECASE).replace("```", "").strip()
        first = out.splitlines()[0].strip() if out else ""
        if not first or first.upper() == "NONE":
            return ""
        return first

    async def run(self, text: str) -> AgentReply:
        action_input = text.split("Current request:\n")[-1].strip()
        action_result = self._handle_action(action_input)
        if action_result is not None:
            msg, action = action_result
            return AgentReply(text=msg, agent_name="Assistant", actions=[action])

        normalized = await self._normalize_apple_intent(action_input)
        if normalized:
            action_result = self._handle_action(normalized)
            if action_result is not None:
                msg, action = action_result
                return AgentReply(text=msg, agent_name="Assistant", actions=[action])

        lowered = action_input.lower()
        actions: list[str] = []
        context_parts: list[str] = []

        if any(k in lowered for k in ["reminders", "reminder"]):
            reminders = self._apple.list_reminders(limit=12)
            context_parts.append(f"Reminders:\n{reminders}")
            actions.append("list_reminders")

        if any(k in lowered for k in ["calendar", "calendar", "event"]):
            events = self._apple.list_calendar_events(days_ahead=4)
            context_parts.append(f"Calendar:\n{events}")
            actions.append("list_calendar_events")

        if "notes" in lowered:
            notess = self._apple.list_notess(limit=12)
            context_parts.append(f"Note:\n{notess}")
            actions.append("list_notess")

        if "memo" in lowered:
            memos = self._apple.list_notess(limit=12)
            context_parts.append(f"Memo:\n{memos}")
            actions.append("list_memo")

        tool_context = "\n\n".join(context_parts)
        user_prompt = action_input if not tool_context else f"User request:\n{action_input}\n\nTool context:\n{tool_context}"
        out = await self._llm.complete(APPLE_AGENT_SYSTEM_PROMPT, user_prompt)
        out = (out or "").strip()
        if not out:
            out = "I cannot complete the request in this format. Rewrite it in one short line (example: show the latest 3 unread emails)."
        return AgentReply(text=out, agent_name="Assistant", actions=actions)

    def _handle_action(self, text: str) -> tuple[str, str] | None:
        lowered = ResearchAgent._current_request(text).lower()
        alias_scene = self._homekit.resolve_scene_alias(text)
        if alias_scene is not None:
            ok, out = self._homekit.run_scene(alias_scene)
            if not ok:
                return (f"I cannot attivare la scene HomeKit. {out}", "run_homekit_scene_error")
            return (self._homekit.render_confirmation(alias_scene), "run_homekit_scene")

        if re.search(r"(?:show|list)\s+(?:le\s+)?(?:scene|scorciatoie)\s+homekit", lowered):
            ok, out = self._homekit.list_shortcuts()
            if not ok:
                return (f"I cannot read le scene HomeKit. {out}", "list_homekit_scenes_error")
            return ("Scene HomeKit disponibili:\n" + out, "list_homekit_scenes")

        m_shortcut = re.search(r"(?:run|launch|launch|run)\s+shortcut\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m_shortcut:
            shortcut_name = m_shortcut.group(1).strip().strip('"').strip("'")
            ok, out = self._homekit.run_scene(shortcut_name)
            if not ok:
                return (f"I cannot run shortcut '{shortcut_name}'. {out}", "run_shortcut_error")
            return (f"Shortcut executed: {shortcut_name}", "run_shortcut")

        m = re.search(r"(?:attiva|run|launch)\s+(?:scene\s+)?homekit\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if not m:
            m = re.search(r"homekit\s+(?:scene|scene)\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            scene = m.group(1).strip()
            ok, out = self._homekit.run_scene(scene)
            if not ok:
                return (f"I cannot attivare la scene HomeKit. {out}", "run_homekit_scene_error")
            return (self._homekit.render_confirmation(scene), "run_homekit_scene")

        if re.search(r"(?:show|show me|list)\s+(?:my\s+)?reminders", lowered) or re.search(r"reminders\s+most\s+urgent", lowered):
            out = self._apple.list_reminders(limit=20)
            if self._is_error(out):
                return (f"I cannot read i reminders. {out}", "list_reminders_error")
            return ("Reminders correnti:\n" + (out or "(empty)"), "list_reminders")

        m = re.search(r"(?:create|aggiungi|inserisci)\s+(?:un\s+)?reminders(?:\s*:\s*|\s+)(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            reminder_text = m.group(1).strip()
            out = self._apple.create_reminder(reminder_text)
            if self._is_error(out):
                return (f"I cannot create  reminders. {out}", "create_reminder_error")
            return (f"Done, I created reminder: {reminder_text}", "create_reminder")

        if re.search(r"(?:quali|che)\s+events\s+ho\s+tomorrow", lowered) or re.search(r"events\s+di\s+tomorrow", lowered):
            out = self._apple.list_calendar_events(days_ahead=2)
            if self._is_error(out):
                return (f"I cannot read calendar. {out}", "list_calendar_events_error")
            return ("Events (today/tomorrow):\n" + (out or "(no event today or tomorrow)"), "list_calendar_events")

        m_nat = re.search(
            r"(?:create|aggiungi|inserisci)\s+(?:un\s+)?event(?:\s+calendar)?\s+tomorrow\s+alle\s+(\d{1,2})(?::(\d{2}))?\s*[:,-]?\s*(.+)$",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if m_nat:
            hh = int(m_nat.group(1))
            mm = int(m_nat.group(2) or "0")
            title = m_nat.group(3).strip()
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                return ("Invalid time. Use format like: tomorrow at 18:30", "create_calendar_event_invalid_time")
            start_dt = (datetime.now() + timedelta(days=1)).replace(hour=hh, minute=mm, second=0, microsecond=0)
            out = self._apple.create_calendar_event(title, start_dt=start_dt, duration_minutes=60)
            if self._is_error(out):
                return (f"I cannot create event. {out}", "create_calendar_event_error")
            return (f"Done, I created event '{title}' tomorrow at {hh:02d}:{mm:02d}.", "create_calendar_event")

        if re.search(r"(?:show|list)\s+(?:i\s+)?(?:upcoming\s+)?events", lowered) or "calendar" in lowered:
            out = self._apple.list_calendar_events(days_ahead=4)
            if self._is_error(out):
                return (f"I cannot read calendar. {out}", "list_calendar_events_error")
            return ("Events upcoming:\n" + (out or "(no event nei upcoming giorni)"), "list_calendar_events")

        m = re.search(
            r"create\s+(?:un\s+)?event(?:\s+calendar)?\s+titolo\s+(.+?)\s+(?:il\s+)?(\d{4}-\d{2}-\d{2})\s+(?:alle\s+)?(\d{1,2}:\d{2})(?:\s+per\s+(\d{1,4})\s+minuti)?$",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            title = m.group(1).strip()
            date_raw = m.group(2).strip()
            time_raw = m.group(3).strip()
            duration = int(m.group(4) or "60")
            try:
                start_dt = datetime.strptime(f"{date_raw} {time_raw}", "%Y-%m-%d %H:%M")
            except ValueError:
                return (
                    "Invalid date/time format. Use: YYYY-MM-DD HH:MM",
                    "create_calendar_event_invalid_datetime",
                )
            out = self._apple.create_calendar_event(title, start_dt=start_dt, duration_minutes=duration)
            if self._is_error(out):
                return (f"I cannot create event. {out}", "create_calendar_event_error")
            return (
                f"Done, I created event '{title}' {date_raw} at {time_raw} ({duration} min).",
                "create_calendar_event",
            )

        if re.search(r"(?:show|list)\s+(?:le\s+)?notes", lowered):
            out = self._apple.list_notess(limit=20)
            if self._is_error(out):
                return (f"I cannot read le notes. {out}", "list_notess_error")
            return ("Note recent:\n" + (out or "(no note)"), "list_notess")

        m = re.search(r"create\s+(?:una\s+)?note\s+titolo\s+(.+?)\s+text\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            title = m.group(1).strip()
            body = m.group(2).strip()
            out = self._apple.quick_notes(title, body)
            if self._is_error(out):
                return (f"I cannot create  note. {out}", "create_notes_error")
            return (f"Done, I created note '{title}'.", "create_notes")

        if self._jd is not None and re.search(r"(?:status)\s+jdownloader|jdownloader\s+(?:status)", lowered):
            ok, out = self._jd.get_status()
            if not ok:
                return (f"I cannot read JDownloader. {out}", "jd_status_error")
            return (out, "jd_status")

        if self._jd is not None and re.search(r"(?:download\s+attivi|attivi\s+jdownloader|jdownloader\s+attivi)", lowered):
            m = re.search(r"(\d{1,2})", lowered)
            lim = int(m.group(1)) if m else 10
            ok, out = self._jd.list_active(limit=lim)
            if not ok:
                return (f"I cannot read i download attivi. {out}", "jd_active_error")
            return (out, "jd_active")

        if self._jd is not None and re.search(r"(?:coda\s+jdownloader|jdownloader\s+coda|linkgrabber)", lowered):
            m = re.search(r"(\d{1,2})", lowered)
            lim = int(m.group(1)) if m else 10
            ok, out = self._jd.list_queue(limit=lim)
            if not ok:
                return (f"I cannot read la coda JDownloader. {out}", "jd_queue_error")
            return (out, "jd_queue")

        if self._notion is not None and re.search(r"(?:status)\s+notion|notion\s+(?:status)", lowered):
            ok, out = self._notion.get_status()
            if not ok:
                return (f"I cannot read Notion. {out}", "notion_status_error")
            return (out, "notion_status")

        if self._notion is not None and re.search(r"(?:show|list)\s+(?:le\s+)?(?:pages|notes)\s+notion|notion\s+(?:pages|notes)", lowered):
            m = re.search(r"(\d{1,2})", lowered)
            lim = int(m.group(1)) if m else 10
            ok, out = self._notion.list_recent(limit=lim)
            if not ok:
                return (f"I cannot read le pages Notion. {out}", "notion_list_error")
            return (out, "notion_list")

        if self._notion is not None and re.search(r"(?:search\s+notion|notion\s+search)\s+", lowered):
            m = re.search(r"(?:search\s+notion|notion\s+search)\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
            query = m.group(1).strip() if m else ""
            m_lim = re.search(r"\b(\d{1,2})\b", lowered)
            lim = int(m_lim.group(1)) if m_lim else 10
            ok, out = self._notion.search_pages(query=query, limit=lim)
            if not ok:
                return (f"I cannot cercare in Notion. {out}", "notion_search_error")
            return (out, "notion_search")

        if self._notion is not None:
            m = re.search(
                r"(?:create|aggiungi|inserisci)\s+(?:una\s+)?(?:pagina|note)\s+notion\s+titolo\s+(.+?)\s+text\s+(.+)$",
                text,
                re.IGNORECASE | re.DOTALL,
            )
            if m:
                title = m.group(1).strip()
                body = m.group(2).strip()
                ok, out = self._notion.create_page(title=title, body=body)
                if not ok:
                    return (f"I cannot create  pagina Notion. {out}", "notion_create_error")
                return (out, "notion_create")

        if re.search(r"(?:show|showmi|list|list)\s+(?:i\s+)?memo", lowered):
            out = self._apple.list_notess(limit=30)
            if self._is_error(out):
                return (f"I cannot read i memo. {out}", "list_memo_error")
            return ("Memo correnti:\n" + (out or "(no memo)"), "list_memo")

        m = re.search(r"(?:read|open|show)\s+(?:il\s+)?memo\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            title = m.group(1).strip().strip('"')
            out = self._apple.read_notes_by_title(title)
            if self._is_error(out):
                return (f"I cannot read memo '{title}'. {out}", "read_memo_error")
            return (f"Memo '{title}':\n{out or '(empty)'}", "read_memo")

        m = re.search(r"(?:create|aggiungi|inserisci)\s+(?:un\s+)?memo\s+titolo\s+(.+?)\s+text\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            title = m.group(1).strip()
            body = m.group(2).strip()
            out = self._apple.quick_notes(title, body)
            if self._is_error(out):
                return (f"I cannot create  memo. {out}", "create_memo_error")
            return (f"Done, I created memo '{title}'.", "create_memo")

        m = re.search(r"(?:update|edit)\s+(?:il\s+)?memo\s+(.+?)\s+text\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            title = m.group(1).strip()
            body = m.group(2).strip()
            out = self._apple.update_notes_by_title(title, body)
            if self._is_error(out):
                return (f"I cannot update  memo '{title}'. {out}", "update_memo_error")
            return (f"Done, I updated  memo '{title}'.", "update_memo")

        m = re.search(r"(?:delete|remove)\s+(?:il\s+)?memo\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            title = m.group(1).strip().strip('"')
            out = self._apple.delete_notes_by_title(title)
            if self._is_error(out):
                return (f"I cannot delete  memo '{title}'. {out}", "delete_memo_error")
            return (f"Done, I deleted  memo '{title}'.", "delete_memo")



        if re.search(r"(?:open|launch)\s+pages", lowered):
            out = self._apple.open_pages()
            if self._is_error(out):
                return (f"I cannot open Pages. {out}", "open_pages_error")
            return ("Done, I opened Pages.", "open_pages")

        if re.search(r"(?:open|launch)\s+numbers", lowered):
            out = self._apple.open_numbers()
            if self._is_error(out):
                return (f"I cannot open Numbers. {out}", "open_numbers_error")
            return ("Done, I opened Numbers.", "open_numbers")

        if re.search(r"(?:show|list)\s+(?:i\s+)?(?:file|documents)\s+pages", lowered):
            out = self._apple.list_pages_files(limit=30)
            if self._is_error(out):
                return (f"I cannot read files Pages. {out}", "list_pages_files_error")
            return ("File Pages/Documents recent:\n" + (out or "(no file)"), "list_pages_files")

        if re.search(r"(?:show|list)\s+(?:i\s+)?(?:file|fogli)\s+numbers", lowered):
            out = self._apple.list_numbers_files(limit=30)
            if self._is_error(out):
                return (f"I cannot read files Numbers. {out}", "list_numbers_files_error")
            return ("File Numbers/Fogli recent:\n" + (out or "(no file)"), "list_numbers_files")

        m = re.search(r"(?:create|insert)\s+(?:un\s+)?(?:document|file)\s+pages\s+titolo\s+(.+?)\s+text\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            title = m.group(1).strip()
            body = m.group(2).strip()
            out = self._apple.create_pages_document(title, body)
            if self._is_error(out):
                return (f"I cannot create  document Pages. {out}", "create_pages_document_error")
            return (f"Done, I created document Pages: {out}", "create_pages_document")

        m = re.search(r"(?:create|insert)\s+(?:un\s+)?(?:sheet|file|tabella)\s+numbers\s+titolo\s+(.+?)\s+(?:dati|text)\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            title = m.group(1).strip()
            data = m.group(2).strip()
            out = self._apple.create_numbers_sheet(title, data)
            if self._is_error(out):
                return (f"I cannot create  sheet Numbers. {out}", "create_numbers_sheet_error")
            return (f"Done, I created sheet Numbers: {out}", "create_numbers_sheet")



        if re.search(r"(?:open|launch)\s+keynotes", lowered):
            out = self._apple.open_keynotes()
            if self._is_error(out):
                return (f"I cannot open Keynotes. {out}", "open_keynotes_error")
            return ("Done, I opened Keynotes.", "open_keynotes")

        if re.search(r"(?:show|list)\s+(?:i\s+)?(?:file|presentazioni)\s+keynotes", lowered):
            out = self._apple.list_keynotes_files(limit=30)
            if self._is_error(out):
                return (f"I cannot read files Keynotes. {out}", "list_keynotes_files_error")
            return ("File Keynotes recent:\n" + (out or "(no file)"), "list_keynotes_files")

        m = re.search(r"(?:create|insert)\s+(?:una\s+)?(?:presentation|slide|file)\s+keynotes\s+titolo\s+(.+?)\s+text\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            title = m.group(1).strip()
            body = m.group(2).strip()
            out = self._apple.create_keynotes_presentation(title, body)
            if self._is_error(out):
                return (f"I cannot create  presentation Keynotes. {out}", "create_keynotes_presentation_error")
            return (f"Done, I created Keynotes presentation: {out}", "create_keynotes_presentation")



        m_recent_mail = re.search(
            r"(?:show|show me|list|give me|read)\s+(?:the\s+)?(?:latest|recent|most\s+recent)?\s*(\d{1,2})?\s*(?:e-?mail|mail)(?:\s+(unread))?",
            lowered,
        )
        if m_recent_mail:
            limit = int(m_recent_mail.group(1) or "3")
            limit = max(1, min(30, limit))
            unread_flag = bool(m_recent_mail.group(2))
            out = self._apple.list_recent_mail(limit=limit, unread_only=unread_flag)
            if self._is_error(out):
                return (f"I cannot read emails. {out}", "list_recent_mail_error")
            label = "Email unread" if unread_flag else "Email recent"
            return (f"{label} (latest {limit}):\n" + (out or "(no email found)"), "list_recent_mail")

        if re.search(r"(?:show|list)\s+(?:the\s+)?e-?mail\s+(?:unread)", lowered):
            out = self._apple.list_unread_mail(limit=20)
            if self._is_error(out):
                return (f"I cannot read unread emails. {out}", "list_unread_mail_error")
            return ("Email unread:\n" + (out or "(no unread email)"), "list_unread_mail")

        m = re.search(
            r"?:draft\s+)?email\s+to\s+([^\s]+)\s+subject\s+(.+?)\s+text\s+(.+)$",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            to_addr = m.group(1).strip()
            subject = m.group(2).strip()
            body = m.group(3).strip()
            out = self._apple.draft_mail(to_addr, subject, body)
            if self._is_error(out):
                return (f"I cannot create  draft email. {out}", "draft_mail_error")
            return (f"Done, I created a draft email for {to_addr} with subject '{subject}'.", "draft_mail")

        return None


class GeneralAgent:
    def __init__(
        self,
        llm: LLMProvider,
        allow_side_effects: bool = False,
        task_exec_store: TaskExecPolicyStore | None = None,
    ) -> None:
        self._llm = llm
        self._allow_side_effects = allow_side_effects
        self._fs = LocalFileManager()
        self._mac = MacControlIntegration()
        self._web = WebSearchIntegration()
        self._browser = BrowserAutomationIntegration()
        self._task_exec_store = task_exec_store or TaskExecPolicyStore()

    async def run(self, text: str) -> AgentReply:
        action_input = text.split("Current request:\n")[-1].strip()

        if self._looks_like_exec_task(action_input):
            task_reply = await self._run_exec_task(action_input)
            if task_reply is not None:
                return task_reply

        context_folder = self._infer_context_folder(text)
        fs_result = self._fs.run(action_input, allow_side_effects=self._allow_side_effects, context_folder=context_folder)
        if fs_result is not None:
            msg, action = fs_result
            return AgentReply(text=msg, agent_name="Assistant", actions=[action])

        mac_result = self._mac.run(action_input, allow_side_effects=self._allow_side_effects)
        if mac_result is not None:
            msg, action = mac_result
            return AgentReply(text=msg, agent_name="Assistant", actions=[action])

        browser_result = await self._browser.run(action_input, allow_side_effects=self._allow_side_effects)
        if browser_result is not None:
            msg, action = browser_result
            return AgentReply(text=msg, agent_name="Assistant", actions=[action])

        if self._looks_like_fs_request(action_input):
            intent_canonical, intent_conf = await self._intent_to_canonical(action_input)
            if intent_canonical and intent_conf >= 0.45:
                fs_result0 = self._fs.run(intent_canonical, allow_side_effects=self._allow_side_effects, context_folder=context_folder)
                if fs_result0 is not None:
                    msg, action = fs_result0
                    conf_tag = f"fs_intent_conf_{int(round(intent_conf * 100))}"
                    return AgentReply(text=msg, agent_name="Assistant", actions=[action, "fs_intent", conf_tag])

            canonical = await self._normalize_fs_command(action_input)
            if canonical:
                fs_result2 = self._fs.run(canonical, allow_side_effects=self._allow_side_effects, context_folder=context_folder)
                if fs_result2 is not None:
                    msg, action = fs_result2
                    return AgentReply(text=msg, agent_name="Assistant", actions=[action, "fs_natural_normalized"])
            return AgentReply(
                text="I did not execute the action because clear operational details are missing. Rewrite it in one line including source and destination file/folder.",
                agent_name="Assistant",
                actions=["fs_needs_details"],
            )

        web_result = await self._maybe_answer_with_web(action_input)
        if web_result is not None:
            return web_result

        out = await self._llm.complete(GENERAL_SYSTEM_PROMPT, text)
        return AgentReply(text=self._strip_asterisks(out), agent_name="Assistant", actions=[])

    @staticmethod
    def _looks_like_fs_request(text: str) -> bool:
        lowered = text.lower()
        keys = [
            "file",
            "folder",
            "desktop",
            "documents",
            "downloads",
            "download",
            "copy",
            "move",
            "rename",
            "delete",
            "read",
            "content",
            "quantfiless",
            "quantfiles",
        ]
        return any(k in lowered for k in keys)

    @staticmethod
    def _looks_like_exec_task(text: str) -> bool:
        t = (text or "").strip().lower()
        if not t:
            return False
        if (
            t.startswith("run task:")
            or t.startswith("task:")
            or t.startswith("task plan:")
            or t.startswith("dev:")
            or t.startswith("dev run:")
            or t.startswith("dev plan:")
        ):
            return True
        home_automation = [
            "turn on la light",
            "turn off la light",
            "too dark",
            "too dark",
            "too much light",
            "homekit",
            "scene",
            "bedroom",
            "kitchen",
            "studio",
        ]
        if any(k in t for k in home_automation):
            return False

        verb_patterns = [
            r"\binstall\w*\b",
            r"\bconfigur\w*\b",
            r"\bimplement\w*\b",
            r"\bsetup\b",
            r"\baggiorn\w*\b",
            r"\bfix\w*\b",
            r"\bsistem\w*\b",
            r"\brisolv\w*\b",
            r"\bdeploy\w*\b",
            r"\bintegr\w*\b",
            r"\bcolleg\w*\b",
        ]
        technical_cues = [
            "openclaw",
            "ollama",
            "server",
            "repo",
            "repository",
            "git",
            "python",
            "pip",
            "brew",
            "npm",
            "node",
            "uv",
            "launchd",
            "service",
            "endpoint",
            "api",
            "bug",
            "error",
            "test",
            "script",
            "dashboard",
            "config",
            "branch",
            "commit",
        ]
        has_verb = any(re.search(p, t) for p in verb_patterns)
        if not has_verb:
            return False
        has_technical_cue = any(c in t for c in technical_cues)
        has_code_like_target = bool(
            re.search(r"\b[a-zA-Z0-9_.-]+\.(py|js|ts|json|md|yaml|yml|sh|txt|toml|ini)\b", t)
            or re.search(r"/[a-zA-Z0-9._/\-]+", t)
        )
        return has_technical_cue or has_code_like_target

    @staticmethod
    def _extract_first_json_object(raw: str) -> str | None:
        if not raw:
            return None
        start = raw.find("{")
        if start < 0:
            return None
        depth = 0
        for i in range(start, len(raw)):
            ch = raw[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return raw[start : i + 1]
        return None

    @staticmethod
    def _is_safe_exec_command(cmd: str, allowed_first: set[str]) -> tuple[bool, str]:
        c = (cmd or "").strip()
        if not c:
            return False, "comando empty"
        low = c.lower()
        blocked_tokens = [
            "rm -rf",
            "sudo",
            "diskutil erase",
            "mkfs",
            "dd if=",
            "chmod 777 /",
            "csrutil",
            "spctl --master-disable",
            "shutdown",
            "reboot",
            "killall -9",
            ">:",
        ]
        if any(tok in low for tok in blocked_tokens):
            return False, "command blocked by safety policy"
        if re.search(r"[|;&`]", c):
            return False, "pipe/shell operators not allowed in task executor"
        try:
            parts = shlex.split(c)
        except Exception:
            return False, "parsing comando failed"
        if not parts:
            return False, "comando empty"
        first = parts[0]
        first_key = Path(first).name if "/" in first else first
        if first not in allowed_first and first_key not in allowed_first:
            return False, f"command not allowed: {first}"
        return True, ""

    @staticmethod
    def _trim_exec_output(out: str, limit: int = 1200) -> str:
        txt = (out or "").strip()
        if len(txt) <= limit:
            return txt
        return txt[:limit].rstrip() + "\n...[troncato]"

    @staticmethod
    def _clean_exec_preview(stdout: str, stderr: str, returncode: int) -> str:
        raw = (stdout or "").strip() or (stderr or "").strip()
        if not raw:
            return "ok" if returncode == 0 else "error senza output"
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if not lines:
            return "ok" if returncode == 0 else "error senza output"
        compact = "; ".join(lines[:4])
        if len(compact) > 260:
            compact = compact[:257].rstrip() + "..."
        return compact

    @staticmethod
    def _suggest_retry_command(cmd: str, stderr: str, stdout: str) -> str | None:
        err = f"{stderr or ''}\n{stdout or ''}".lower()
        if not err.strip():
            return None
        try:
            parts = shlex.split(cmd)
        except Exception:
            return None
        if not parts:
            return None

        first = parts[0]
        if ("command not found" in err or "not found" in err) and first == "pip":
            parts[0] = "pip3"
            return shlex.join(parts)
        if ("command not found" in err or "not found" in err) and first == "python":
            parts[0] = "python3"
            return shlex.join(parts)
        if ("command not found" in err or "not found" in err) and first in {"openclaw", "clawhub", "ollama"}:
            parts[0] = f"/opt/homebrew/bin/{first}"
            return shlex.join(parts)
        if "permission denied" in err and first.endswith(".sh"):
            return shlex.join(["bash", *parts])
        return None

    @staticmethod
    def _policy_allowlist(policy: TaskExecPolicy) -> set[str]:
        out: set[str] = set()
        for raw in (policy.allowlist_csv or "").split(","):
            item = raw.strip()
            if item:
                out.add(item)
        return out

    @staticmethod
    def _policy_allowed_roots(policy: TaskExecPolicy) -> list[Path]:
        out: list[Path] = []
        for raw in (policy.allowed_roots_csv or "").split(","):
            item = raw.strip()
            if not item:
                continue
            try:
                out.append(Path(item).expanduser().resolve())
            except Exception:
                continue
        return out

    @staticmethod
    def _resolve_task_path(path_raw: str, allowed_roots: list[Path]) -> tuple[Path | None, str]:
        path_in = (path_raw or "").strip()
        if not path_in:
            return None, "path empty"
        p = Path(path_in).expanduser()
        if not p.is_absolute():
            p = (Path.cwd() / p).resolve()
        else:
            p = p.resolve()

        if not allowed_roots:
            return None, "allowed_roots empty in policy"
        for root in allowed_roots:
            try:
                p.relative_to(root)
                return p, ""
            except Exception:
                continue
        return None, "path fuori dalle root consentite"

    @staticmethod
    def _replace_in_text(source: str, find: str, repl: str, replace_all: bool) -> tuple[str, int]:
        if find == "":
            return source, 0
        if replace_all:
            count = source.count(find)
            return source.replace(find, repl), count
        count = 1 if find in source else 0
        return source.replace(find, repl, 1), count

    async def _build_exec_plan(self, user_text: str, policy: TaskExecPolicy) -> tuple[list[dict], str]:
        project_root = str(Path.cwd())
        prompt = (
            "Sei un orchestratore tecnico. "
            "Given a user goal, generate an executable plan on macOS.\n"
            "Reply ONLY with JSON: "
            "{\"summary\":\"...\",\"steps\":["
            "{\"type\":\"cmd\",\"cmd\":\"...\",\"why\":\"...\"} oppure "
            "{\"type\":\"write_file\",\"path\":\"...\",\"content\":\"...\",\"mode\":\"overwrite|append|create_if_missing\",\"why\":\"...\"} oppure "
            "{\"type\":\"replace_in_file\",\"path\":\"...\",\"find\":\"...\",\"replace\":\"...\",\"all\":true,\"why\":\"...\"}]}\n"
            f"Rules: maximum {policy.max_steps} step, nothing destructive commands, nothing sudo, nothing pipe. "
            "Use structured patches (write_file/replace_in_file) quando chiedono modifiche file. "
            "If you cannot execute safely, return an empty steps list.\n"
            "Integration constraints (mandatory):\n"
            f"- Current project root: {project_root}\n"
            "- If the user asks to integrate/configure something in the Assistant server, you must modify the EXISTING server in this project.\n"
            "- Never create a separate new server (e.g. Flask on a different port) unless the user explicitly asks for it.\n"
            "- Prefer existing project files (e.g. src/agente_server/main.py, src/agente_server/agents/*, src/agente_server/integrations/*).\n"
            "- If you need to add integrations, place them under src/agente_server/integrations/ and wire them into existing routing/orchestration.\n"
            "- Avoid unnecessary new dependencies; use what is already in the project first.\n"
            "- If the external target (e.g. Photoshop/Blender) requires a bridge, create a local Assistant server integration, not a parallel architecture."
        )
        raw = await self._llm.complete(prompt, user_text)
        cleaned = (raw or "").strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned).strip()
        try:
            parsed = json.loads(cleaned)
        except Exception:
            j = self._extract_first_json_object(cleaned)
            if not j:
                return [], ""
            try:
                parsed = json.loads(j)
            except Exception:
                return [], ""
        steps = parsed.get("steps") if isinstance(parsed, dict) else []
        summary = str(parsed.get("summary", "")).strip() if isinstance(parsed, dict) else ""
        if not isinstance(steps, list):
            return [], summary
        out_steps: list[dict] = []
        for item in steps[: policy.max_steps]:
            if not isinstance(item, dict):
                continue
            step_type = str(item.get("type", "cmd")).strip().lower() or "cmd"
            why = str(item.get("why", "")).strip()
            if step_type == "cmd":
                cmd = str(item.get("cmd", "")).strip()
                if not cmd:
                    continue
                out_steps.append({"type": "cmd", "cmd": cmd, "why": why})
                continue
            if step_type == "write_file":
                path = str(item.get("path", "")).strip()
                content = str(item.get("content", ""))
                mode = str(item.get("mode", "overwrite")).strip().lower() or "overwrite"
                if not path:
                    continue
                out_steps.append(
                    {
                        "type": "write_file",
                        "path": path,
                        "content": content,
                        "mode": mode,
                        "why": why,
                    }
                )
                continue
            if step_type == "replace_in_file":
                path = str(item.get("path", "")).strip()
                find = str(item.get("find", ""))
                repl = str(item.get("replace", ""))
                replace_all = bool(item.get("all", True))
                if not path or not find:
                    continue
                out_steps.append(
                    {
                        "type": "replace_in_file",
                        "path": path,
                        "find": find,
                        "replace": repl,
                        "all": replace_all,
                        "why": why,
                    }
                )
        return out_steps, summary

    async def _run_exec_task(self, user_text: str) -> AgentReply | None:
        raw = (user_text or "").strip().lower()
        explicit_execute = (
            raw.startswith("run task:")
            or raw.startswith("dev run:")
            or raw.startswith("task:")
            or raw.startswith("dev:")
        )
        plan_only = (
            (not explicit_execute)
            or raw.startswith("task plan:")
            or raw.startswith("dev plan:")
            or "plan only" in raw
            or "plan " in raw
            or "show plan" in raw
        )

        if not self._allow_side_effects:
            return AgentReply(
                text="Task executor blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true to execute configurations/installations.",
                agent_name="Assistant",
                actions=["task_exec_blocked"],
            )

        policy = self._task_exec_store.load()
        if not policy.enabled:
            return AgentReply(
                text="Task executor disabled by UI policy.",
                agent_name="Assistant",
                actions=["task_exec_disabled"],
            )

        steps, summary = await self._build_exec_plan(user_text, policy=policy)
        if not steps:
            return AgentReply(
                text="I cannot find a safely executable plan. Rewrite the request with a technical goal and tools (e.g. 'install openclaw and check version').",
                agent_name="Assistant",
                actions=["task_exec_needs_details"],
            )

        allowed_first = self._policy_allowlist(policy)
        allowed_roots = self._policy_allowed_roots(policy)
        lines: list[str] = []
        lines.append("[task] status: in_planning")
        if summary:
            lines.append(f"[task] goal: {summary}")
        lines.append(f"[task] mode: {policy.mode}")
        lines.append(f"[task] step pianificati: {len(steps)}")
        lines.append("[task] status: plan_ready")
        lines.append("Piano:")
        for idx, s in enumerate(steps[: policy.max_steps], start=1):
            step_type = str(s.get("type", "cmd"))
            why = str(s.get("why", "")).strip()
            if step_type == "cmd":
                lines.append(f"{idx}. [cmd] {s.get('cmd', '')}".rstrip())
            elif step_type == "write_file":
                lines.append(
                    f"{idx}. [write_file] path={s.get('path','')} mode={s.get('mode','overwrite')}".rstrip()
                )
            elif step_type == "replace_in_file":
                lines.append(f"{idx}. [replace_in_file] path={s.get('path','')}".rstrip())
            else:
                lines.append(f"{idx}. [unknown] {step_type}")
            if why:
                lines.append(f"   motivo: {why}")

        if plan_only:
            lines.append("[task] status: waiting_confirmation")
            lines.append("Execution confirmation: send lo stesso comando iniziando con 'run task:'")
            return AgentReply(
                text="\n".join(lines),
                agent_name="Assistant",
                actions=["task_exec", "task_exec_plan_only", "task_exec_waiting_confirmation"],
            )

        lines.append("[task] status: running")
        ran = 0
        failed = False
        used_retry = False
        for idx, s in enumerate(steps[: policy.max_steps], start=1):
            step_type = str(s.get("type", "cmd"))

            if step_type == "cmd":
                cmd = str(s.get("cmd", "")).strip()
                safe, reason = self._is_safe_exec_command(cmd, allowed_first=allowed_first)
                if not safe:
                    lines.append(f"{idx}. SKIP `{cmd}` -> {reason}")
                    continue
                if policy.mode == "dry_run":
                    ran += 1
                    lines.append(f"{idx}. DRY-RUN `{cmd}`")
                    continue
                try:
                    parts = shlex.split(cmd)
                    proc = await asyncio.to_thread(
                        subprocess.run,
                        parts,
                        check=False,
                        capture_output=True,
                        text=True,
                        timeout=policy.timeout_seconds,
                    )
                    ran += 1
                    status = "OK" if proc.returncode == 0 else f"FAIL({proc.returncode})"
                    lines.append(f"{idx}. {status} `{cmd}`")
                    lines.append(f"   output: {self._clean_exec_preview(proc.stdout or '', proc.stderr or '', proc.returncode)}")
                    if proc.returncode != 0:
                        retry_cmd = self._suggest_retry_command(cmd, proc.stderr or "", proc.stdout or "")
                        if retry_cmd:
                            retry_safe, retry_reason = self._is_safe_exec_command(retry_cmd, allowed_first=allowed_first)
                            if retry_safe:
                                used_retry = True
                                lines.append(f"   retry automatico: `{retry_cmd}`")
                                retry_parts = shlex.split(retry_cmd)
                                proc2 = await asyncio.to_thread(
                                    subprocess.run,
                                    retry_parts,
                                    check=False,
                                    capture_output=True,
                                    text=True,
                                    timeout=policy.timeout_seconds,
                                )
                                lines.append(
                                    f"   retry esito: {'OK' if proc2.returncode == 0 else f'FAIL({proc2.returncode})'}"
                                )
                                lines.append(
                                    f"   retry output: {self._clean_exec_preview(proc2.stdout or '', proc2.stderr or '', proc2.returncode)}"
                                )
                                if proc2.returncode == 0:
                                    continue
                            else:
                                lines.append(f"   retry saltato: {retry_reason}")
                        failed = True
                        break
                except subprocess.TimeoutExpired:
                    lines.append(f"{idx}. TIMEOUT `{cmd}`")
                    failed = True
                    break
                except Exception as exc:
                    lines.append(f"{idx}. ERROR `{cmd}` -> {exc}")
                    failed = True
                    break
                continue

            if step_type == "write_file":
                if not policy.allow_structured_patches:
                    lines.append(f"{idx}. SKIP write_file -> structured patch disabled by policy")
                    continue
                path, reason = self._resolve_task_path(str(s.get("path", "")), allowed_roots=allowed_roots)
                if path is None:
                    lines.append(f"{idx}. SKIP write_file -> {reason}")
                    continue
                content = str(s.get("content", ""))
                mode = str(s.get("mode", "overwrite")).strip().lower() or "overwrite"
                if policy.mode == "dry_run":
                    ran += 1
                    lines.append(f"{idx}. DRY-RUN write_file `{path}` mode={mode}")
                    continue
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if mode == "append":
                        with path.open("a", encoding="utf-8") as fh:
                            fh.write(content)
                    elif mode == "create_if_missing":
                        if not path.exists():
                            path.write_text(content, encoding="utf-8")
                    else:
                        path.write_text(content, encoding="utf-8")
                    ran += 1
                    lines.append(f"{idx}. OK write_file `{path}` mode={mode}")
                except Exception as exc:
                    lines.append(f"{idx}. ERROR write_file `{path}` -> {exc}")
                    failed = True
                    break
                continue

            if step_type == "replace_in_file":
                if not policy.allow_structured_patches:
                    lines.append(f"{idx}. SKIP replace_in_file -> structured patch disabled by policy")
                    continue
                path, reason = self._resolve_task_path(str(s.get("path", "")), allowed_roots=allowed_roots)
                if path is None:
                    lines.append(f"{idx}. SKIP replace_in_file -> {reason}")
                    continue
                find = str(s.get("find", ""))
                repl = str(s.get("replace", ""))
                replace_all = bool(s.get("all", True))
                if policy.mode == "dry_run":
                    ran += 1
                    lines.append(f"{idx}. DRY-RUN replace_in_file `{path}`")
                    continue
                if not path.exists():
                    lines.append(f"{idx}. SKIP replace_in_file `{path}` -> file not found")
                    continue
                try:
                    src = path.read_text(encoding="utf-8", errors="replace")
                    dst, count = self._replace_in_text(src, find, repl, replace_all=replace_all)
                    if count == 0:
                        lines.append(f"{idx}. SKIP replace_in_file `{path}` -> pattern not found")
                        continue
                    path.write_text(dst, encoding="utf-8")
                    ran += 1
                    lines.append(f"{idx}. OK replace_in_file `{path}` replacements={count}")
                except Exception as exc:
                    lines.append(f"{idx}. ERROR replace_in_file `{path}` -> {exc}")
                    failed = True
                    break
                continue

            lines.append(f"{idx}. SKIP unsupported step type: {step_type}")

        if ran == 0:
            lines.append("No step executed (safety policy).")
        if failed:
            lines.append("[task] status: error")
        elif ran > 0:
            lines.append("[task] status: completed")
        else:
            lines.append("[task] status: no_execution")
        mode_action = "task_exec_dry_run" if policy.mode == "dry_run" else "task_exec_execute"
        actions = ["task_exec", mode_action]
        if used_retry:
            actions.append("task_exec_retry")
        return AgentReply(text="\n".join(lines), agent_name="Assistant", actions=actions)

    async def _normalize_fs_command(self, user_text: str) -> str | None:
        raw = await self._llm.complete(FILE_OPS_NORMALIZER_PROMPT, user_text)
        try:
            parsed = json.loads(raw)
            canonical = parsed.get("canonical")
            if canonical is None:
                return None
            out = str(canonical).strip()
            return out if out else None
        except Exception:
            return None

    async def _intent_to_canonical(self, user_text: str) -> tuple[str | None, float]:
        raw = await self._llm.complete(FILE_OPS_INTENT_PROMPT, user_text)
        cleaned = (raw or "").strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned).strip()
        try:
            parsed = json.loads(cleaned)
        except Exception:
            j = self._extract_first_json_object(cleaned)
            if not j:
                return None, 0.0
            try:
                parsed = json.loads(j)
            except Exception:
                return None, 0.0

        op = parsed.get("operation")
        args = parsed.get("args", {})
        confidence_raw = parsed.get("confidence", 0.0)
        if not isinstance(op, str) or not isinstance(args, dict):
            return None, 0.0

        try:
            confidence = max(0.0, min(1.0, float(confidence_raw)))
        except Exception:
            confidence = 0.0

        op = op.strip().lower()
        a = {str(k): str(v).strip() for k, v in args.items() if v is not None}

        def loc(x: str) -> str:
            return x.strip()

        if op == "create_file" and a.get("path") and a.get("content"):
            return f"create un file {loc(a['path'])} con scritto dentro {a['content']}", confidence or 0.7
        if op == "read_file" and a.get("path"):
            return f"read file {loc(a['path'])}", confidence or 0.7
        if op == "append_file" and a.get("path") and a.get("content"):
            return f"aggiungi {a['content']} al file {loc(a['path'])}", confidence or 0.7
        if op == "overwrite_file" and a.get("path") and a.get("content"):
            return f"overwrite file {loc(a['path'])} con {a['content']}", confidence or 0.7
        if op == "create_folder" and a.get("path"):
            return f"create una folder {loc(a['path'])}", confidence or 0.7
        if op == "list_folder" and a.get("path"):
            return f"list content della folder {loc(a['path'])}", confidence or 0.7
        if op == "delete_file" and a.get("path"):
            return f"delete file {loc(a['path'])}", confidence or 0.7
        if op == "rename_file" and a.get("path") and a.get("new_name"):
            return f"rename file {loc(a['path'])} in {a['new_name']}", confidence or 0.7
        if op == "copy_file" and a.get("file") and a.get("source") and a.get("destination"):
            return f"copy file {a['file']} dal {loc(a['source'])} a {loc(a['destination'])}", confidence or 0.7
        if op == "move_file" and a.get("file") and a.get("source") and a.get("destination"):
            if a.get("new_name"):
                return (
                    f"move file {a['file']} da {loc(a['source'])} a {loc(a['destination'])} "
                    f"e rinominalo in {a['new_name']}"
                ), confidence or 0.7
            return f"move file {a['file']} da {loc(a['source'])} a {loc(a['destination'])}", confidence or 0.7
        if op == "search_name" and a.get("needle") and a.get("folder"):
            return f"search file name {a['needle']} in {loc(a['folder'])}", confidence or 0.7
        if op == "search_content" and a.get("needle") and a.get("folder"):
            return f"search nel content {a['needle']} in {loc(a['folder'])}", confidence or 0.7
        if op == "count_files" and a.get("folder"):
            return f"quantfiless ci sono dentro la folder {loc(a['folder'])}?", confidence or 0.7
        if op == "recent_files" and a.get("folder"):
            limit = a.get("limit", "10")
            return f"which are the {limit} most recent files nella folder {loc(a['folder'])}?", confidence or 0.7
        if op == "count_and_recent" and a.get("folder"):
            limit = a.get("limit", "10")
            return (
                f"quantfiless ci sono dentro la folder {loc(a['folder'])} "
                f"e which are the {limit} most recent files?"
            ), confidence or 0.7
        return None, confidence

    @staticmethod
    def _infer_context_folder(full_text: str) -> Path | None:
        # Try recent absolute paths from context/history first.
        candidates = re.findall(r"(/Users/[^\s`\"']+)", full_text)
        for raw in reversed(candidates):
            p = Path(raw)
            if p.exists():
                return p if p.is_dir() else p.parent

        # Try natural mention like "folder X sul desktop" in recent context.
        m = re.findall(r"folder\s+([a-zA-Z0-9._-]+)\s+sul\s+desktop", full_text, flags=re.IGNORECASE)
        if m:
            p2 = Path.home() / "Desktop" / m[-1]
            if p2.exists() and p2.is_dir():
                return p2
        return None

    @staticmethod
    def _needs_web(text: str) -> bool:
        lowered = text.lower()
        normalized = " ".join(lowered.split())
        greetings = ["hi", "how are you", "how is it going", "good morning", "good evening", "salve", "hey", "ehi"]
        if any(g in normalized for g in greetings):
            return False

        explicit_web = [
            "updates",
            "news",
            "search sul web",
            "sul web",
            "internet",
            "sources",
            "price",
            "quote",
            "weather",
            "result",
            "score",
            "who is",
            "who is",
        ]
        if any(k in lowered for k in explicit_web):
            return True

        # Temporal request can trigger web only when tied to factual domains.
        time_words = ["today", "now", "current", "latest", "latest"]
        factual_domains = ["updates", "price", "quote", "weather", "result", "score"]
        return any(w in lowered for w in time_words) and any(d in lowered for d in factual_domains)

    async def _maybe_answer_with_web(self, user_text: str) -> AgentReply | None:
        if not self._needs_web(user_text):
            return None

        open_safari = "open su safari" in user_text.lower()
        ok, payload = self._web.search(user_text, max_results=5)
        if not ok:
            return AgentReply(
                text=f"I cannot cercare sul web in questo momento. {payload}",
                agent_name="Assistant",
                actions=["web_search_error"],
            )
        results = payload  # type: ignore[assignment]
        assert isinstance(results, list)
        if not results:
            return None

        top = results[0]
        self._web.maybe_open_in_safari(top.url, open_requested=open_safari)

        ctx_lines = []
        for i, r in enumerate(results, start=1):
            snippet = r.snippet if r.snippet else "(no excerpt)"
            ctx_lines.append(f"{i}. {r.title}\nURL: {r.url}\nExcerpt: {snippet}")
        web_context = "\n\n".join(ctx_lines)

        prompt = (
            "Domanda utente:\n"
            f"{user_text}\n\n"
            "Risultati web affidabili:\n"
            f"{web_context}\n\n"
            "Instructions: reply in English in modo pratico. "
            "Usa solo informazioni presenti nei risultati forniti qui sopra, senza inventare dati o date. "
            "If the data is insufficient, say so explicitly. "
            "At the end, add 'Sources:' with 2-5 URLs used."
        )
        out = await self._llm.complete(GENERAL_SYSTEM_PROMPT, prompt)
        return AgentReply(text=self._strip_asterisks(out), agent_name="Assistant", actions=["web_search"])

    @staticmethod
    def _strip_asterisks(text: str) -> str:
        return text.replace("**", "").replace("*", "")


class ResearchAgent:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm
        self._web = WebSearchIntegration()

    async def run(self, text: str) -> AgentReply:
        query = self._extract_query(text)
        if self._is_news_brief_request(text):
            ok, payload = self._web.search(query, max_results=6)
            if not ok:
                return AgentReply(
                    text=f"Web search unavailable now. {payload}",
                    agent_name="Assistant",
                    actions=["research_error"],
                )
            results = payload  # type: ignore[assignment]
            assert isinstance(results, list)
            if not results:
                return AgentReply(
                    text="I could not find useful results for this research.",
                    agent_name="Assistant",
                    actions=["research_empty"],
                )
            return AgentReply(
                text=self._render_news_brief(results[:5]),
                agent_name="Assistant",
                actions=["research_quick_news"],
            )
        if self._is_deep_search_request(text):
            return await self._run_deep_search(text, query)
        ok, payload = self._web.search(query, max_results=8)
        if not ok:
            return AgentReply(
                text=f"Web search unavailable now. {payload}",
                agent_name="Assistant",
                actions=["research_error"],
            )

        results = payload  # type: ignore[assignment]
        assert isinstance(results, list)
        if not results:
            return AgentReply(
                text="I could not find useful results for this research.",
                agent_name="Assistant",
                actions=["research_empty"],
            )

        lines = []
        for i, r in enumerate(results, start=1):
            lines.append(f"{i}. {r.title}\nURL: {r.url}\nExcerpt: {r.snippet or '(no excerpt)'}")
        prompt = (
            f"User request:\n{text}\n\n"
            f"Query usata:\n{query}\n\n"
            "Risultati web:\n"
            + "\n\n".join(lines)
        )
        out = await self._llm.complete(RESEARCH_AGENT_SYSTEM_PROMPT, prompt)
        return AgentReply(text=self._strip_asterisks(out), agent_name="Assistant", actions=["research"])

    async def _run_deep_search(self, text: str, base_query: str) -> AgentReply:
        queries = await self._build_deep_queries(text=text, base_query=base_query)
        if not queries:
            queries = [base_query]

        collected: list[tuple[str, object]] = []
        by_url: dict[str, tuple[str, object]] = {}
        for q in queries[:7]:
            ok, payload = self._web.search(q, max_results=6)
            if not ok:
                continue
            assert isinstance(payload, list)
            for item in payload:
                if item.url in by_url:
                    continue
                by_url[item.url] = (q, item)
                collected.append((q, item))
            if len(collected) >= 30:
                break

        if not collected:
            return AgentReply(
                text="Deep search unavailable right now: no useful web sources were collected.",
                agent_name="Assistant",
                actions=["deep_research_empty"],
            )

        enriched_blocks: list[str] = []
        domain_seen: dict[str, int] = {}
        for idx, (q, item_any) in enumerate(collected[:20], start=1):
            item = item_any
            domain = self._web.domain_of(item.url)
            domain_seen[domain] = domain_seen.get(domain, 0) + 1
            okx, excerpt = self._web.fetch_page_excerpt(item.url, max_chars=1600)
            excerpt_safe = excerpt if okx else f"(excerpt unavailable: {excerpt})"
            enriched_blocks.append(
                f"[Source {idx}] query={q}\n"
                f"title={item.title}\n"
                f"url={item.url}\n"
                f"domain={domain or '(sconosciuto)'}\n"
                f"snippet={item.snippet or '(no)'}\n"
                f"page_excerpt={excerpt_safe}"
            )

        domains_line = ", ".join(f"{d}:{c}" for d, c in sorted(domain_seen.items(), key=lambda x: (-x[1], x[0])) if d)
        analysis_prompt = (
            "Produce a deep-research synthesis based only on the provided material.\n"
            "Goal: produce a complete and self-contained report with evidence and verifiable sources.\n\n"
            f"User request:\n{text}\n\n"
            f"Query base: {base_query}\n"
            f"Explored queries ({len(queries)}): " + " | ".join(queries[:7]) + "\n"
            f"Domain distribution: {domains_line or '(n/d)'}\n\n"
            "Source dataset:\n"
            + "\n\n".join(enriched_blocks)
            + "\n\nOutput instructions:\n"
            "- English, long and structured response.\n"
            "- Sections: Executive summary; Confirmed facts; Disagreements/controversies; Trends; Risks; Opportunities; What to monitor in the next 30 days.\n"
            "- Use ONLY information present in the dataset; if insufficient, state that clearly.\n"
            "- Always include dates/time ranges when available.\n"
            "- End with a 'Sources' section in bullet list format with URLs (8-15 unique links).\n"
        )
        out = await self._llm.complete(RESEARCH_AGENT_SYSTEM_PROMPT, analysis_prompt)
        return AgentReply(text=self._strip_asterisks(out), agent_name="Assistant", actions=["deep_research"])

    @staticmethod
    def _current_request(text: str) -> str:
        return text.split("Current request:\n")[-1].strip()

    @staticmethod
    def _extract_query(text: str) -> str:
        cleaned = ResearchAgent._current_request(text)
        prefixes = [
            "search sul web",
            "research",
            "trova online",
            "fammi una research su",
            "search",
            "deep search su",
            "research approfondita su",
        ]
        lowered = cleaned.lower()
        for p in prefixes:
            if lowered.startswith(p):
                return cleaned[len(p) :].strip(" :,-") or cleaned
        return cleaned

    @staticmethod
    def _is_deep_search_request(text: str) -> bool:
        lowered = ResearchAgent._current_request(text).lower()
        return any(
            k in lowered
            for k in [
                "deep search",
                "research approfondita",
                "research completa",
                "analisi approfondita con sources",
            ]
        )

    @staticmethod
    def _is_news_brief_request(text: str) -> bool:
        lowered = ResearchAgent._current_request(text).lower()
        return (
            ("updates" in lowered or "updates" in lowered or "updates" in lowered or "news" in lowered)
            and ("today" in lowered or "latest" in lowered or "current" in lowered)
            and ("deep search" not in lowered and "research approfondita" not in lowered and "research completa" not in lowered)
        )

    @staticmethod
    def _render_news_brief(results: list) -> str:
        lines: list[str] = [
            "Here is a quick update on today's AI news:",
            "",
        ]
        for i, r in enumerate(results, start=1):
            title = (getattr(r, "title", "") or "").strip()
            url = (getattr(r, "url", "") or "").strip()
            if not title or not url:
                continue
            lines.append(f"{i}. {title}")
            lines.append(f"Source: {url}")
            lines.append("")
        if len(lines) <= 2:
            return "I found too few reliable sources right now. Please try again shortly."
        return "\n".join(lines).strip()

    async def _build_deep_queries(self, text: str, base_query: str) -> list[str]:
        planner_prompt = (
            "Genera massimo 7 query web per una deep research.\n"
            "Cover: primary query, English variants, comparisons/opinions, and recent data.\n"
            "Reply ONLY with JSON: {\"queries\":[\"...\",\"...\"]}\n\n"
            f"Request:\n{text}\n\nQuery base:\n{base_query}"
        )
        raw = await self._llm.complete(RESEARCH_AGENT_SYSTEM_PROMPT, planner_prompt)
        queries: list[str] = []
        try:
            parsed = json.loads(raw)
            arr = parsed.get("queries", [])
            if isinstance(arr, list):
                for x in arr:
                    q = str(x).strip()
                    if q and q not in queries:
                        queries.append(q)
        except Exception:
            pass
        if not queries:
            queries = [
                base_query,
                f"{base_query} latest updates",
                f"{base_query} analysis",
                f"{base_query} report 2026",
                f"{base_query} risks opportunities",
            ]
        return queries[:7]

    @staticmethod
    def _strip_asterisks(text: str) -> str:
        return text.replace("**", "").replace("*", "")


class DocumentAgent:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm
        self._docs = DocumentIntegration()

    async def run(self, text: str) -> AgentReply:
        targets = self._docs.detect_paths(text, max_items=3)
        actions: list[str] = []
        if not targets:
            targets = [Path.home()]
            actions.append("fallback_home_scan")

        sections: list[str] = []
        for t in targets:
            sections.append(self._docs.analyze_path(t))
            actions.append("analyze_path")
        analysis = "\n\n---\n\n".join(sections)
        target_label = ", ".join(str(x) for x in targets)
        prompt = (
            f"User request:\n{text}\n\n"
            f"Percorso/i analizzato/i:\n{target_label}\n\n"
            f"Dati estratti:\n{analysis}"
        )
        out = await self._llm.complete(DOCUMENT_AGENT_SYSTEM_PROMPT, prompt)
        return AgentReply(text=self._strip_asterisks(out), agent_name="Assistant", actions=actions)

    @staticmethod
    def _strip_asterisks(text: str) -> str:
        return text.replace("**", "").replace("*", "")


class AutomationAgent:
    def __init__(self, llm: LLMProvider, automations: AutomationIntegration) -> None:
        self._llm = llm
        self._automations = automations

    async def run(self, text: str) -> AgentReply:
        lowered = text.lower()
        actions: list[str] = []

        if any(k in lowered for k in ["list automations", "show automations", "list automations"]):
            items = self._automations.list_items()
            actions.append("list_automations")
            if not items:
                return AgentReply(text="No automation saved at the moment.", agent_name="Assistant", actions=actions)
            lines = [f"- {x.name} ({x.created_at})" for x in items[:20]]
            return AgentReply(text="Current automations:\n" + "\n".join(lines), agent_name="Assistant", actions=actions)

        delete_name = self._extract_delete_target(text)
        if delete_name:
            ok = self._automations.delete_by_name(delete_name)
            actions.append("delete_automation")
            if ok:
                return AgentReply(text=f"Automazione rimossa: {delete_name}.", agent_name="Assistant", actions=actions)
            return AgentReply(text=f"I cannot find an automation named {delete_name}.", agent_name="Assistant", actions=actions)

        item = self._automations.create_from_text(text)
        actions.append("create_automation")
        prompt = (
            f"User request:\n{text}\n\n"
            f"Saved automation:\n- name: {item.name}\n- created_at: {item.created_at}\n"
        )
        out = await self._llm.complete(AUTOMATION_AGENT_SYSTEM_PROMPT, prompt)
        return AgentReply(text=self._strip_asterisks(out), agent_name="Assistant", actions=actions)

    @staticmethod
    def _extract_delete_target(text: str) -> str | None:
        m = re.search(r"(?:remove|delete) automation(?: named)?[:\\s]+(.+)$", text, flags=re.IGNORECASE)
        if not m:
            return None
        return " ".join(m.group(1).strip().split())

    @staticmethod
    def _strip_asterisks(text: str) -> str:
        return text.replace("**", "").replace("*", "")


class MonitorAgent:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm
        self._monitor = MonitorIntegration()

    async def run(self, text: str) -> AgentReply:
        snapshot = self._monitor.system_snapshot()
        prompt = f"User request:\n{text}\n\nMetriche sistema:\n{snapshot}"
        out = await self._llm.complete(MONITOR_AGENT_SYSTEM_PROMPT, prompt)
        return AgentReply(text=self._strip_asterisks(out), agent_name="Assistant", actions=["system_snapshot"])

    @staticmethod
    def _strip_asterisks(text: str) -> str:
        return text.replace("**", "").replace("*", "")


class KnowledgeAgent:
    def __init__(self, llm: LLMProvider, knowledge: KnowledgeIntegration) -> None:
        self._llm = llm
        self._knowledge = knowledge

    async def run(self, text: str) -> AgentReply:
        lowered = text.lower()
        actions: list[str] = []

        if any(k in lowered for k in ["list memorie", "show memorie", "elenco memorie"]):
            items = self._knowledge.recent(limit=20)
            actions.append("list_memories")
            if not items:
                return AgentReply(text="Memory is currently empty.", agent_name="Assistant", actions=actions)
            lines = [f"- {x.get('text', '')} ({x.get('created_at', '')})" for x in items]
            return AgentReply(text="Memorie recent:\n" + "\n".join(lines), agent_name="Assistant", actions=actions)

        if any(k in lowered for k in ["ricorda", "ricordati", "save in memory"]):
            notes = self._extract_memory_notes(text)
            result = self._knowledge.remember(notes)
            actions.append("remember")
            return AgentReply(text=result, agent_name="Assistant", actions=actions)

        matches = self._knowledge.search(text, limit=10)
        actions.append("search_memories")
        if not matches:
            return AgentReply(text="I cannot find relevant items in memory.", agent_name="Assistant", actions=actions)

        memory_context = "\n".join(f"- {x.get('text', '')} ({x.get('created_at', '')})" for x in matches)
        prompt = f"Domanda utente:\n{text}\n\nMemorie rilevanti:\n{memory_context}"
        out = await self._llm.complete(KNOWLEDGE_AGENT_SYSTEM_PROMPT, prompt)
        return AgentReply(text=self._strip_asterisks(out), agent_name="Assistant", actions=actions)

    @staticmethod
    def _extract_memory_notes(text: str) -> str:
        out = re.sub(r"(?i)^(ricorda|ricordati|save in memory)[:\\s-]*", "", text).strip()
        return out or text.strip()

    @staticmethod
    def _strip_asterisks(text: str) -> str:
        return text.replace("**", "").replace("*", "")


class CustomAgent:
    def __init__(self, llm: LLMProvider, store: CustomAgentsStore) -> None:
        self._llm = llm
        self._store = store

    async def run(self, alias: str, text: str) -> AgentReply:
        item = self._store.get_by_alias(alias)
        if item is None:
            return AgentReply(
                text=f"I cannot find custom agent '{alias}'.",
                agent_name="Assistant",
                actions=["custom_missing"],
            )

        user_input = text.split("Current request:\n")[-1].strip()
        composed_prompt = (
            f"Custom agent profile:\n"
            f"- alias: {item.alias}\n"
            f"- name: {item.name}\n"
            f"- descrizione: {item.description}\n\n"
            f"User request:\n{user_input}"
        )
        out = await self._llm.complete(item.system_prompt, composed_prompt)
        return AgentReply(
            text=self._strip_asterisks(out),
            agent_name="Assistant",
            actions=[f"custom:{item.alias}"],
        )

    @staticmethod
    def _strip_asterisks(text: str) -> str:
        return text.replace("**", "").replace("*", "")
