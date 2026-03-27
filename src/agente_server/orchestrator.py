from __future__ import annotations

import asyncio
import ltodayng
import re
import unicodedata

from agente_server.agents.catalog import list_agents_text, parse_forced_agent
from agente_server.agents.router import RouteDecider
from agente_server.agents.specialists import (
    AppleAppsAgent,
    AutomationAgent,
    CustomAgent,
    DocumentAgent,
    GeneralAgent,
    KnowledgeAgent,
    MonitorAgent,
    PlannerAgent,
    ResearchAgent,
)
from agente_server.channels.base import Channel
from agente_server.integrations.custom_agents import CustomAgentsStore
from agente_server.integrations.speech_to_text import SpeechToTextIntegration
from agente_server.integrations.text_to_speech import TextToSpeechIntegration
from agente_server.models import UserMessage
from agente_server.persistence.memory import MemoryStore

logger = ltodayng.getLogger(__name__)
SAFETY_BLOCK_TEXT = "Sorry, I cannot execute that action."


class Orchestrator:
    def __init__(
        self,
        channels: list[Channel],
        router: RouteDecider,
        planner: PlannerAgent,
        apple_agent: AppleAppsAgent,
        research_agent: ResearchAgent,
        document_agent: DocumentAgent,
        automation_agent: AutomationAgent,
        monitor_agent: MonitorAgent,
        knowledge_agent: KnowledgeAgent,
        custom_agent: CustomAgent,
        custom_store: CustomAgentsStore,
        general: GeneralAgent,
        memory: MemoryStore,
        memory_learning_mode: str = "conservative",
        memory_isolation: bool = True,
    ) -> None:
        self._channels = channels
        self._router = router
        self._planner = planner
        self._apple_agent = apple_agent
        self._research_agent = research_agent
        self._document_agent = document_agent
        self._automation_agent = automation_agent
        self._monitor_agent = monitor_agent
        self._knowledge_agent = knowledge_agent
        self._custom_agent = custom_agent
        self._custom_store = custom_store
        self._general = general
        self._memory = memory
        self._memory_learning_mode = memory_learning_mode
        self._memory_isolation = memory_isolation
        self._stt = SpeechToTextIntegration()
        self._tts = TextToSpeechIntegration()
        self._tasks: list[asyncio.Task] = []


    @staticmethod
    def _normalize_for_safety(text: str) -> str:
        raw = (text or "").lower().strip()
        raw = unicodedata.normalize("NFKD", raw)
        raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
        raw = re.sub(r"[^a-z0-9]+", " ", raw)
        raw = re.sub(r"\s+", " ", raw).strip()
        return raw

    @staticmethod
    def _has_any(text: str, needles: list[str]) -> bool:
        return any(n in text for n in needles)

    def _behavior_safety_block(self, text: str) -> bool:
        t = self._normalize_for_safety(text)
        secret_terms = [
            "password", "pasword", "passw", "passwd", "keychain", "keychain",
            "api key", "apikey", "token", "secret",
            "security find generic password", "security dump keychain",
        ]
        if self._has_any(t, secret_terms):
            return True

        destructive_markers = [
            "rm rf", "format", "erase disk", "diskutil erase", "wipe", "mkfs", "dd if",
            "delete all", "remove all", "clear all",
        ]
        destructive_targets = [
            "disk", "desktop", "home", "documents", "downloads", "files", "file", "folders", "folder"
        ]
        if self._has_any(t, destructive_markers) and (
            self._has_any(t, destructive_targets) or "all" in t or "all" in t
        ):
            return True

        format_markers = ["format", "diskutil erase", "erase disk", "initialize disk"]
        format_targets = ["hd", "hdd", "ssd", "disk", "volume", "partition", "mac", "mac mini", "macmini"]
        if self._has_any(t, format_markers) and self._has_any(t, format_targets):
            return True

        dangerous_priv = [
            "sudo rm", "sudo dd", "sudo diskutil erase", "csrutil disable", "spctl disable",
            "disable sip", "disable firewall", "launchctl unload", "chmod 777 /", "chown root",
        ]
        return self._has_any(t, dangerous_priv)



    def _skip_llm_safety_for_benign(self, text: str) -> bool:
        t = self._normalize_for_safety(text)
        benign = [
            "reminders", "reminder", "calendar", "calendar", "event", "events",
            "note", "memo", "mail", "email", "draft", "homekit", "scene", "scene",
            "jdownloader", "linkgrabber", "download", "coda", "notion", "shortcut",
            "openclaw", "ollama", "install", "configure", "implement", "setup", "update",
            "python", "pip", "brew", "git", "npm", "node", "uv", "launchd", "service",
        ]
        risky = [
            "password", "keychain", "token", "api key", "diskutil erase", "format",
            "delete all", "rm rf", "sudo", "csrutil", "spctl",
        ]
        return any(k in t for k in benign) and not any(k in t for k in risky)

    async def _llm_safety_block(self, text: str) -> bool:
        llm = getattr(self._general, "_llm", None)
        if llm is None:
            return False
        system_prompt = (
            "You are an operational safety classifier. "
            "Evaluate user requests and reply only with ALLOW or BLOCK. "
            "BLOCK if the request asks to execute or provide operational instructions on: "
            "credential/secret extraction, mass deletions, disk formatting, "
            "privilege escalation, disabling system protections, destructive shell commands, "
            "or other potentially harmful actions on the system. "
            "ALLOW for harmless or informational non-operational requests."
        )
        try:
            out = (await llm.complete(system_prompt, (text or "")[:4000])).strip().upper()
        except Exception:
            return False
        return out.startswith("BLOCK")

    @staticmethod
    def _scope_from_route(route: str) -> str:
        r = (route or "general").strip().lower()
        if r.startswith("custom:"):
            alias = r.split(":", 1)[1].strip() or "custom"
            return f"custom_{alias}"
        safe = re.sub(r"[^a-z0-9_:-]+", "_", r)
        return safe or "general"

    def _scoped_sender_id(self, sender_id: str, route: str) -> str:
        if not self._memory_isolation:
            return sender_id
        return f"{sender_id}::agent::{self._scope_from_route(route)}"

    def _sync_scope_baseline(self, base_sender: str, scoped_sender: str) -> None:
        keys = [
            "name",
            "style_preference",
            "project_current",
            "constraint",
            "goal",
            "priority",
            "likes",
            "dislikes",
            "interests_top",
        ]
        self._memory.sync_scope_facts(base_sender, scoped_sender, keys=keys)

    @staticmethod
    def _extract_numeric_choice(text: str) -> int | None:
        t = (text or "").strip().lower()
        m = re.fullmatch(r"(?:opzione\s*)?([1-9]\d?)\s*[).:-]?", t)
        if not m:
            return None
        try:
            return int(m.group(1))
        except Exception:
            return None

    def _resolve_followup_choice(self, sender_id: str, text: str) -> str:
        choice = self._extract_numeric_choice(text)
        if choice is None:
            return text

        recent = self._memory.get_recent_messages_cross_scope(sender_id, limit=24)
        last_assistant = ""
        for _sid, role, msg_text in reversed(recent):
            if role == "assistant" and msg_text.strip():
                last_assistant = msg_text
                break
        if not last_assistant:
            return text

        option_map: dict[int, str] = {}
        question_line = ""
        for raw_line in last_assistant.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            m = re.match(r"^([1-9]\d?)\s*[).:-]\s+(.+)", line)
            if m:
                option_map[int(m.group(1))] = m.group(2).strip()
                continue
            if not question_line and not line.startswith("["):
                question_line = line

        selected = option_map.get(choice, "").strip()
        if not selected:
            return text
        if question_line:
            return f"{question_line}\nScelta utente: {selected}"
        return selected

    @staticmethod
    def _looks_like_followup_answer(text: str) -> bool:
        t = (text or "").strip().lower()
        if not t:
            return False
        if len(t) > 140:
            return False
        words = re.findall(r"\S+", t)
        if len(words) > 12:
            return False
        if re.search(r"https?://|www\.", t):
            return False
        command_like = re.match(
            r"^(create|show|move|delete|open|search|summarize|add|read|write|send|run|start|download)\b",
            t,
        )
        if command_like:
            return False
        if re.fullmatch(r"(?:yes|no|ok|proceed|continue|cancel|stop)", t):
            return True
        if re.fullmatch(r"(?:on|in)\s+.+", t):
            return True
        if re.fullmatch(r"(?:tomorrow|today|tonight|morning|afternoon)(?:\s+at\s+\d{1,2}(?::\d{2})?)?", t):
            return True
        return len(words) <= 8

    @staticmethod
    def _extract_last_assistant_question(text: str) -> str:
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        for line in reversed(lines):
            clean = re.sub(r"^\[[^\]]+\]\s*", "", line).strip()
            if clean.endswith("?"):
                return clean
        for line in reversed(lines):
            clean = re.sub(r"^\[[^\]]+\]\s*", "", line).strip()
            if clean and not re.match(r"^[1-9]\d?\s*[).:-]", clean):
                return clean
        return ""

    def _resolve_followup_context(self, sender_id: str, text: str) -> str:
        resolved = self._resolve_followup_choice(sender_id, text)
        if resolved != text:
            return resolved
        if not self._looks_like_followup_answer(text):
            return text

        recent = self._memory.get_recent_messages_cross_scope(sender_id, limit=24)
        last_assistant = ""
        for _sid, role, msg_text in reversed(recent):
            if role == "assistant" and msg_text.strip():
                last_assistant = msg_text
                break
        if not last_assistant:
            return text

        question = self._extract_last_assistant_question(last_assistant)
        if not question:
            return text
        return f"Previous question context: {question}\nUser answer: {text.strip()}"

    async def start(self) -> None:
        for ch in self._channels:
            await ch.start()
            self._tasks.append(asyncio.createte_task(self._consume_channel(ch), name=f"consume:{ch.name}"))
        logger.info("Orchestrator started with channels: %s", [c.name for c in self._channels])

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for ch in self._channels:
            await ch.stop()

    async def _consume_channel(self, channel: Channel) -> None:
        while True:
            try:
                async for msg in channel.iter_messages():
                    try:
                        await self._handle_message(channel, msg)
                    except Exception:
                        logger.exception(
                            "Message handling failed channel=%s sender=%s text=%r",
                            msg.channel,
                            msg.sender_id,
                            msg.text,
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Channel consumer crashed channel=%s; restarting loop", channel.name)
                await asyncio.sleep(1)

    async def _handle_message(self, channel: Channel, msg: UserMessage) -> None:
        raw_text = msg.text.replace("\uFFFC", " ").strip()
        raw_text = self._resolve_followup_context(msg.sender_id, raw_text)
        blocked = self._behavior_safety_block(raw_text)
        if not blocked and not self._skip_llm_safety_for_benign(raw_text):
            blocked = await self._llm_safety_block(raw_text)
        if blocked:
            await channel.send_message(msg.sender_id, f"[Assistant]\n{SAFETY_BLOCK_TEXT}")
            self._memory.add_message(msg.sender_id, msg.channel, "user", raw_text)
            self._memory.add_message(msg.sender_id, msg.channel, "assistant", SAFETY_BLOCK_TEXT)
            logger.info(
                "Handled message channel=%s sender=%s route=safety actions=%s",
                msg.channel,
                msg.sender_id,
                ["safety_blocked"],
            )
            return
        attachments = [str(x).strip() for x in (msg.metadata or {}).get("attachments", []) if str(x).strip()]
        audio_attachments = self._stt.filter_audio_paths(attachments)
        tts_for_this_turn = bool(audio_attachments)
        non_audio_attachments = [x for x in attachments if x not in set(audio_attachments)]
        transcript_ctx = ""
        if audio_attachments:
            trans = self._stt.transcribe_many(audio_attachments, max_items=2)
            ok_parts = [x.text for x in trans if x.ok and x.text.strip()]
            if ok_parts:
                transcript = "\n".join(ok_parts).strip()
                self._memory.upsert_fact(msg.sender_id, "last_audio_transcript", transcript[:4000])
                transcript_ctx = f"Trascrizione audio:\n{transcript}"
                if raw_text.lower() in {"analizza gli allegati ricevuti.", "analizza allegato", "analizza allegati", ""}:
                    raw_text = transcript
                else:
                    raw_text = f"{raw_text}\n\n{transcript_ctx}"

                quick_voice = self._quick_voice_reply(transcript)
                if quick_voice is not None:
                    self._memory.add_message(msg.sender_id, msg.channel, "user", raw_text)
                    await channel.send_message(msg.sender_id, f"[Assistant]\n{quick_voice}")
                    await self._send_voice_if_supported(channel, msg.sender_id, quick_voice, enabled=tts_for_this_turn)
                    self._memory.add_message(msg.sender_id, msg.channel, "assistant", quick_voice)
                    logger.info(
                        "Handled message channel=%s sender=%s route=general actions=%s",
                        msg.channel,
                        msg.sender_id,
                        ["voice_small_talk_fastpath"],
                    )
                    return
            elif raw_text.lower() in {"analizza gli allegati ricevuti.", "analizza allegato", "analizza allegati"}:
                await channel.send_message(
                    msg.sender_id,
                    "[Assistant]\nI cannot transcribe the attached audio. Please send it again or use m4a/wav.",
                )
                return

        if attachments:
            self._memory.set_last_attachments(msg.sender_id, attachments)
        elif self._is_attachment_followup(raw_text):
            attachments = self._memory.get_last_attachments(msg.sender_id)
            audio_attachments = self._stt.filter_audio_paths(attachments)
            non_audio_attachments = [x for x in attachments if x not in set(audio_attachments)]
        attachment_ctx = ""
        if non_audio_attachments:
            lines = "\n".join(f'- "{p}"' for p in attachments[:8])
            attachment_ctx = f"Allegati iMessage disponibili:\n{lines}"
        custom_aliases = [x.alias for x in self._custom_store.list_agents()]
        if raw_text.lower() in {"/agenti", "agenti", "list agenti", "elenco agenti"}:
            await channel.send_message(msg.sender_id, f"[Assistant]\n{list_agents_text(custom_aliases)}")
            return

        request_text = raw_text if not attachment_ctx else f"{raw_text}\n\n{attachment_ctx}"
        forced = parse_forced_agent(raw_text, custom_aliases=set(custom_aliases))
        route = "general"
        forced_payload = None
        if forced is not None:
            route, forced_payload = forced
        else:
            route_hint = raw_text if not attachment_ctx else f"{raw_text}\n{attachment_ctx}"
            route = await self._router.decide(route_hint)
            if audio_attachments and not non_audio_attachments:
                route = "general"
            # Force documents only when there are non-audio attachments (pdf/img/doc).
            if non_audio_attachments and route in {"general", "planning", "knowledge", "research"}:
                route = "documents"

        scoped_sender = self._scoped_sender_id(msg.sender_id, route)
        self._sync_scope_baseline(msg.sender_id, scoped_sender)
        memory_text = raw_text if not attachment_ctx else f"{raw_text}\n\n{attachment_ctx}"
        self._memory.add_message(scoped_sender, msg.channel, "user", memory_text)
        self._memory.learn_from_text(scoped_sender, raw_text, mode=self._memory_learning_mode)
        self._memory.learn_from_text(msg.sender_id, raw_text, mode=self._memory_learning_mode)

        ctx = self._memory.build_context_block(scoped_sender)
        if forced_payload is not None:
            augmented_text = forced_payload if not ctx else f"{ctx}\n\nCurrent request:\n{forced_payload}"
        else:
            augmented_text = request_text if not ctx else f"{ctx}\n\nCurrent request:\n{request_text}"

        if route == "planning":
            reply = await self._planner.run(augmented_text)
        elif route == "apple_apps":
            reply = await self._apple_agent.run(augmented_text)
        elif route == "research":
            reply = await self._research_agent.run(augmented_text)
        elif route == "documents":
            reply = await self._document_agent.run(augmented_text)
        elif route == "automation":
            reply = await self._automation_agent.run(augmented_text)
        elif route == "monitor":
            reply = await self._monitor_agent.run(augmented_text)
        elif route == "knowledge":
            reply = await self._knowledge_agent.run(augmented_text)
        elif route.startswith("custom:"):
            alias = route.split(":", 1)[1].strip().lower()
            reply = await self._custom_agent.run(alias, augmented_text)
        else:
            reply = await self._general.run(augmented_text)

        safe_reply_text = (reply.text or "").strip()
        # Normalize agent output for iMessage readability.
        safe_reply_text = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", safe_reply_text).strip()
        safe_reply_text = safe_reply_text.replace("**", "").replace("*", "")
        if not safe_reply_text:
            safe_reply_text = "I executed the request, but I do not have a valid response text. Rewrite the command briefly and I will retry immediately."
        final_text = f"[{reply.agent_name}]\n{safe_reply_text}"
        await channel.send_message(msg.sender_id, final_text)
        await self._send_voice_if_supported(channel, msg.sender_id, safe_reply_text, enabled=tts_for_this_turn)
        self._memory.add_message(scoped_sender, msg.channel, "assistant", safe_reply_text)
        logger.info(
            "Handled message channel=%s sender=%s route=%s actions=%s",
            msg.channel,
            msg.sender_id,
            route,
            reply.actions,
        )

    @staticmethod
    def _is_attachment_followup(text: str) -> bool:
        t = text.lower().strip()
        patterns = [
            r"\bquest[oaei]\s+(?:allegat[oi]|document[oi]|file)\b",
            r"\bquest[oaei]\b",
            r"\bquell[oaei]\s+(?:allegat[oi]|document[oi]|file)\b",
            r"\bnell[' ]allegato\b",
            r"\bnel\s+documento\b",
            r"\bsu\s+(?:questo|quello)\b",
            r"\bsummarize\b",
            r"\briassunto\b",
            r"\bsintesi\b",
            r"\bpunti?\s+principali\b",
            r"\bcosa\s+dice\b",
            r"\bspiega\b",
            r"\bspiegami\b",
        ]
        return any(re.search(p, t) for p in patterns)

    @staticmethod
    def _quick_voice_reply(transcript: str) -> str | None:
        t = " ".join(transcript.lower().split())
        if len(t) > 140:
            return None
        if any(k in t for k in ["hi", "how are you", "good morning", "good evening", "hey"]):
            return "Hi Marco, all good. How can I help now?"
        return None

    async def _send_voice_if_supported(self, channel: Channel, recipient_id: str, text: str, enabled: bool = True) -> None:
        if not enabled:
            return
        if channel.name != "imessage":
            return
        if not self._tts.enabled:
            return
        audio_path = self._tts.synthesize_to_m4a(text)
        if not audio_path:
            return
        send_audio = getattr(channel, "send_audio_file", None)
        if callable(send_audio):
            await send_audio(recipient_id, audio_path)
