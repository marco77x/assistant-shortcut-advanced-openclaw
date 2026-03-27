from __future__ import annotations

from abc import ABC, abstractmethod

from agente_server.models import UserMessage


class Channel(ABC):
    name: str

    @abstractmethod
    async def start(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def stop(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def send_message(self, recipient_id: str, text: str) -> None:
        raise NotImplementedError

    @abstractmethod
    async def iter_messages(self):
        raise NotImplementedError

    def mk_user_message(self, sender_id: str, text: str, metadata: dict) -> UserMessage:
        return UserMessage(channel=self.name, sender_id=sender_id, text=text, metadata=metadata)
