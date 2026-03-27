from __future__ import annotations

import re

AGENT_ALIASES: dict[str, str] = {
    "assistant": "general",
    "general": "general",
    "planner": "planning",
    "planning": "planning",
    "apple": "apple_apps",
    "appleapps": "apple_apps",
    "mail": "apple_apps",
    "calendar": "apple_apps",
    "reminders": "apple_apps",
    "notess": "apple_apps",
    "file": "general",
    "fileops": "general",
    "filesystem": "general",
    "research": "research",
    "research": "research",
    "documents": "documents",
    "documents": "documents",
    "automation": "automation",
    "automations": "automation",
    "monitor": "monitor",
    "knowledge": "knowledge",
    "memory": "knowledge",
}


def list_agents_text(custom_aliases: list[str] | None = None) -> str:
    base = (
        "Available sub-agents:\n"
        "- Assistant (`general`): conversation and file/folder operations on Mac.\n"
        "- Planner (`planning`): plans, roadmaps, sequential tasks.\n"
        "- Apple Ops (`apple_apps`): Mail, Calendar, Notes, Reminders, HomeKit.\n"
        "- Research (`research`): web research with synthesis and sources.\n"
        "- Document (`documents`): file/folder/PDF analysis.\n"
        "- Automation (`automation`): operational automation registry.\n"
        "- Monitor (`monitor`): Mac status and metrics.\n"
        "- Knowledge (`knowledge`): extra persistent memory.\n\n"
        "Quick commands:\n"
        "- `/agents` to list agents\n"
        "- `/use research <text>`\n"
        "- `/use documents <text>`\n"
        "- `/use automation <text>`\n"
        "- `/use monitor <text>`\n"
        "- `/use knowledge <text>`\n"
        "- `/use assistant <text>`"
    )
    extras = [x.strip().lower() for x in (custom_aliases or []) if x and x.strip()]
    if not extras:
        return base

    lines = [f"- `{x}` (`custom:{x}`)" for x in extras]
    return (
        base
        + "\n\nCustom agents:\n"
        + "\n".join(lines)
        + "\n\nUsage: `/use <custom_alias> <text>`"
    )


def parse_forced_agent(text: str, custom_aliases: set[str] | None = None) -> tuple[str, str] | None:
    t = text.strip()
    m = re.match(r"^/(?:use|agent|usa|agente)\s+([a-zA-Z0-9_]+)\s+(.+)$", t, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        m = re.match(r"^(?:usa\s+agente|agente)\s+([a-zA-Z0-9_]+)\s*[:\-]?\s+(.+)$", t, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return None

    alias = m.group(1).strip().lower()
    payload = m.group(2).strip()
    route = AGENT_ALIASES.get(alias)
    if route is None and custom_aliases and alias in custom_aliases:
        route = f"custom:{alias}"
    if not route or not payload:
        return None
    return route, payload
