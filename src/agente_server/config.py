from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_name: str
    host: str
    port: int
    llm_backend: str
    llm_model: str
    openai_api_key: str
    openai_base_url: str | None
    local_openai_base_url: str
    local_openai_api_key: str
    telegram_bot_token: str | None
    telegram_allowed_chat_ids: set[str]
    imessage_allowed_buddies: set[str]
    imessage_poll_seconds: int
    allow_apple_side_effects: bool
    memory_learning_mode: str
    agent_memory_isolation: bool
    automation_store_path: str
    knowledge_store_path: str
    jobs_store_path: str
    myjd_email: str
    myjd_password: str
    myjd_device_name: str
    notion_token: str
    notion_version: str
    notion_default_database_id: str
    search_provider: str
    perplexity_api_key: str
    perplexity_model: str
    homekit_reply_mode: str

    @staticmethod
    def _split_csv(raw: str | None) -> set[str]:
        if not raw:
            return set()
        return {x.strip() for x in raw.split(",") if x.strip()}

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            app_name=os.getenv("APP_NAME", "agente-macmini"),
            host=os.getenv("HOST", "0.0.0.0"),
            port=int(os.getenv("PORT", "8787")),
            llm_backend=os.getenv("LLM_BACKEND", "local_openai_compatible"),
            llm_model=os.getenv("LLM_MODEL", "gpt-oss:20b"),
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            openai_base_url=os.getenv("OPENAI_BASE_URL") or None,
            local_openai_base_url=os.getenv("LOCAL_OPENAI_BASE_URL", "http://127.0.0.1:11434/v1"),
            local_openai_api_key=os.getenv("LOCAL_OPENAI_API_KEY", "local"),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN") or None,
            telegram_allowed_chat_ids=cls._split_csv(os.getenv("TELEGRAM_ALLOWED_CHAT_IDS")),
            imessage_allowed_buddies=cls._split_csv(os.getenv("IMESSAGE_ALLOWED_BUDDIES")),
            imessage_poll_seconds=int(os.getenv("IMESSAGE_POLL_SECONDS", "8")),
            allow_apple_side_effects=(os.getenv("ALLOW_APPLE_SIDE_EFFECTS", "false").lower() == "true"),
            memory_learning_mode=os.getenv("MEMORY_LEARNING_MODE", "conservative"),
            agent_memory_isolation=(os.getenv("AGENT_MEMORY_ISOLATION", "true").lower() == "true"),
            automation_store_path=os.getenv("AUTOMATION_STORE_PATH", "data/automations.json"),
            knowledge_store_path=os.getenv("KNOWLEDGE_STORE_PATH", "data/knowledge.json"),
            jobs_store_path=os.getenv("JOBS_STORE_PATH", "data/jobs.json"),
            myjd_email=os.getenv("MYJD_EMAIL", ""),
            myjd_password=os.getenv("MYJD_PASSWORD", ""),
            myjd_device_name=os.getenv("MYJD_DEVICE_NAME", ""),
            notion_token=os.getenv("NOTION_TOKEN", ""),
            notion_version=os.getenv("NOTION_VERSION", "2022-06-28"),
            notion_default_database_id=os.getenv("NOTION_DEFAULT_DATABASE_ID", ""),
            search_provider=os.getenv("SEARCH_PROVIDER", "local_web").strip().lower(),
            perplexity_api_key=os.getenv("PERPLEXITY_API_KEY", "").strip(),
            perplexity_model=os.getenv("PERPLEXITY_MODEL", "sonar").strip(),
            homekit_reply_mode=os.getenv("HOMEKIT_REPLY_MODE", "openclaw").strip().lower(),
        )
