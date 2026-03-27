from __future__ import annotations

import json
import re

from agente_server.agents.system_prompts import ROUTER_SYSTEM_PROMPT
from agente_server.integrations.custom_agents import CustomAgentsStore
from agente_server.llm.base import LLMProvider


class RouteDecider:
    def __init__(self, llm: LLMProvider, custom_agents: CustomAgentsStore | None = None) -> None:
        self._llm = llm
        self._custom_agents = custom_agents

    async def decide(self, text: str) -> str:
        # LLM-first routing: model decides primary route, local heuristics only as fallback.
        lowered = (text or "").lower()
        # Deterministic override for explicit operational integrations.
        if (
            "jdownloader" in lowered
            or "linkgrabber" in lowered
            or "notion" in lowered
            or "shortcut" in lowered
            or self._looks_like_homekit_request(lowered)
        ):
            return "apple_apps"
        if self._looks_like_exec_task(lowered):
            return "general"
        if self._looks_like_filesystem_request(lowered):
            return "general"

        raw = ""
        try:
            raw = await self._llm.complete(ROUTER_SYSTEM_PROMPT, text)
        except Exception:
            raw = ""

        route = self._normalize_llm_route(raw)
        if route is not None:
            return route

        return self._fallback_route(text)

    def _normalize_llm_route(self, raw: str) -> str | None:
        allowed = {"planning", "apple_apps", "research", "documents", "automation", "monitor", "knowledge", "general"}
        s = (raw or "").strip()
        if not s:
            return None

        route = ""
        try:
            parsed = json.loads(s)
            route = str(parsed.get("route", "")).strip().lower()
        except Exception:
            m = re.search(r'"route"\s*:\s*"([a-zA-Z0-9_:-]+)"', s)
            if m:
                route = m.group(1).strip().lower()
            else:
                route = s.splitlines()[0].strip().lower().replace('`', '').replace('"', '')

        if route.startswith("custom:"):
            return route
        if route in allowed:
            return route
        return None

    def _fallback_route(self, text: str) -> str:
        lowered = (text or "").lower()

        if self._custom_agents is not None:
            custom_route = self._custom_agents.match_route(text)
            if custom_route:
                return custom_route

        if self._looks_like_homekit_request(lowered):
            return "apple_apps"
        if self._looks_like_exec_task(lowered):
            return "general"
        if self._looks_like_filesystem_request(lowered):
            return "general"

        # Keep critical operational fallbacks.
        if self._looks_like_browser_request(lowered):
            return "general"

        if any(k in lowered for k in ["reminders", "calendar", "mail", "email", "draft", "notes", "note", "memo", "pages", "numbers", "keynotes", "homekit", "scene", "scene", "jdownloader", "linkgrabber", "notion", "shortcut"]):
            return "apple_apps"

        if any(k in lowered for k in ["research", "notizie", "sources", "internet", "deep search", "research approfondita"]):
            return "research"

        if any(k in lowered for k in ["analizza file", "analizza documento", "documento", "pdf"]):
            return "documents"

        if any(k in lowered for k in ["automazione", "routine", "schedula", "ogni giorno", "ogni settimana"]):
            return "automation"

        if any(k in lowered for k in ["mac status", "monitoring", "cpu", "ram", "disk", "uptime"]):
            return "monitor"

        if any(k in lowered for k in ["ricorda", "ricordati", "memory", "memorie", "list memorie", "cosa sai", "cosa ti ricordi"]):
            return "knowledge"

        if any(k in lowered for k in ["piano", "roadmap", "todo", "organizza"]):
            return "planning"

        return "general"

    @staticmethod
    def _looks_like_homekit_request(lowered: str) -> bool:
        # Robust match for natural HomeKit/Shortcut phrases from iMessage dictation.
        if any(k in lowered for k in ["homekit", "scene", "scene", "light status", "light status"]):
            return True

        room_markers = [
            "studio",
            "bedroom",
            "bedroom",
            "bedroom",
            "bedroom",
            "kitchen",
            "living room",
            "cabina armadi",
            "cabinaarmadi",
        ]
        action_markers = [
            "turn on",
            "turn off",
            "light",
            "lights",
            "troppo buio",
            "troppo buia",
            "troppa light",
            "troppo luminos",
            "troppa buia",
            "e troppo buio",
            "e troppo luminos",
            "buio",
            "buia",
        ]
        has_room = any(k in lowered for k in room_markers)
        has_action = any(k in lowered for k in action_markers)
        return has_room and has_action

    @staticmethod
    def _looks_like_browser_request(lowered: str) -> bool:
        has_url = bool(
            re.search(
                r"(https?://[^\s]+|www\.[^\s]+|(?<!@)\b[a-z0-9-]+\.(?:it|com|net|org|io|ai|dev)\b)",
                lowered,
            )
        )
        has_browser_verb = any(
            k in lowered
            for k in [
                "browser",
                "sito",
                "pagina",
                "titolo",
                "open",
                "vai su",
                "search",
                "clicca",
                "scrivi",
                "close browser",
                "browser status",
                "fai screenshot",
                "read titolo",
                "read pagina",
            ]
        )
        explicit_natural = any(
            k in lowered
            for k in [
                "search su google ",
                "search nel browser ",
                "clicca il primo risultato",
                "close browser",
                "browser status",
                "fai screenshot",
            ]
        )
        return (has_url and has_browser_verb) or explicit_natural

    @staticmethod
    def _looks_like_filesystem_request(lowered: str) -> bool:
        fs_keys = [
            "file",
            "files",
            "folder",
            "folders",
            "desktop",
            "documents",
            "downloads",
            "download",
            "copy",
            "move",
            "rename",
            "delete",
            "read file",
            "file content",
            "overwrite",
            "append to file",
            "create file",
        ]
        return any(k in lowered for k in fs_keys)

    @staticmethod
    def _looks_like_exec_task(lowered: str) -> bool:
        if (
            lowered.startswith("run task:")
            or lowered.startswith("task:")
            or lowered.startswith("piano task:")
            or lowered.startswith("dev:")
            or lowered.startswith("dev run:")
            or lowered.startswith("dev piano:")
        ):
            return True
        home_automation = [
            "turn on la light",
            "turn off la light",
            "troppo buio",
            "troppo buia",
            "troppa light",
            "homekit",
            "scene",
            "bedroom",
            "kitchen",
            "studio",
        ]
        if any(k in lowered for k in home_automation):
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
        has_verb = any(re.search(p, lowered) for p in verb_patterns)
        if not has_verb:
            return False
        has_technical_cue = any(d in lowered for d in technical_cues)
        has_code_like_target = bool(
            re.search(r"\b[a-zA-Z0-9_.-]+\.(py|js|ts|json|md|yaml|yml|sh|txt|toml|ini)\b", lowered)
            or re.search(r"/[a-zA-Z0-9._/\-]+", lowered)
        )
        return has_technical_cue or has_code_like_target
