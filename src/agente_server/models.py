from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class UserMessage:
    channel: str
    sender_id: str
    text: str
    metadata: dict[str, Any]


@dataclass
class AgentReply:
    text: str
    agent_name: str
    actions: list[str]
