from __future__ import annotations

from openai import AsyncOpenAI

from agente_server.llm.base import LLMProvider


class OpenAICompatibleProvider(LLMProvider):
    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str | None = None,
        reasoning_effort: str | None = "minimal",
    ) -> None:
        self._model = model
        self._client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self._reasoning_effort = reasoning_effort

    async def complete(self, system_prompt: str, user_prompt: str) -> str:
        prompt = user_prompt
        # Qwen "thinking" models can stall shortcut flows; force no-think unless caller already set it.
        if self._model.lower().startswith("qwen") and "/no_think" not in (user_prompt or ""):
            prompt = f"/no_think\n{user_prompt}"

        payload = {
            "model": self._model,
            "input": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
        }
        if self._reasoning_effort:
            payload["reasoning"] = {"effort": self._reasoning_effort}

        response = await self._client.responses.create(**payload)
        return response.output_text.strip()
