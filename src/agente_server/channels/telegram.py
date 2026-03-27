from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

import httpx

from agente_server.channels.base import Channel
from agente_server.models import UserMessage


class TelegramChannel(Channel):
    name = "telegram"

    def __init__(self, bot_token: str, allowed_chat_ids: set[str]) -> None:
        self._token = bot_token
        self._allowed_chat_ids = allowed_chat_ids
        self._running = False
        self._offset = 0
        self._client = httpx.AsyncClient(timeout=20.0)

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self._running = False
        await self._client.aclose()

    async def send_message(self, recipient_id: str, text: str) -> None:
        await self._client.post(
            f"https://api.telegram.org/bot{self._token}/sendMessage",
            json={"chat_id": recipient_id, "text": text},
        )

    async def iter_messages(self) -> AsyncGenerator[UserMessage, None]:
        while self._running:
            payload = {"timeout": 20, "offset": self._offset + 1}
            resp = await self._client.post(
                f"https://api.telegram.org/bot{self._token}/getUpdates",
                json=payload,
            )
            data = resp.json()
            if not data.get("ok"):
                await asyncio.sleep(1)
                continue

            for item in data.get("result", []):
                self._offset = max(self._offset, item.get("update_id", 0))
                message = item.get("message") or {}
                chat = message.get("chat") or {}
                chat_id = str(chat.get("id"))
                if self._allowed_chat_ids and chat_id not in self._allowed_chat_ids:
                    continue

                text = message.get("text", "").strip()
                if not text:
                    continue

                yield self.mk_user_message(
                    sender_id=chat_id,
                    text=text,
                    metadata={"telegram_update_id": item.get("update_id")},
                )
