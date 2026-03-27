from __future__ import annotations

from agente_server.config import Settings
from agente_server.llm.base import LLMProvider
from agente_server.llm.openai_compatible import OpenAICompatibleProvider


def build_provider(settings: Settings) -> LLMProvider:
    if settings.llm_backend == "openai":
        return OpenAICompatibleProvider(
            model=settings.llm_model,
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            reasoning_effort="minimal",
        )

    if settings.llm_backend == "local_openai_compatible":
        return OpenAICompatibleProvider(
            model=settings.llm_model,
            api_key=settings.local_openai_api_key,
            base_url=settings.local_openai_base_url,
            reasoning_effort=None,
        )

    raise ValueError(f"Unsupported LLM_BACKEND: {settings.llm_backend}")
