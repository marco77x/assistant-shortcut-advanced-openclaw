from __future__ import annotations

import asyncio
import json
import ltodayng
import os
import re
import subprocess
import shutil
import time
import unicodedata
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import httpx

from dotenv import load_dotenv
from fastapi import FastAPI
from openai import AsyncOpenAI, BadRequestError

from agente_server.agents.specialists import GeneralAgent
from agente_server.config import Settings
from agente_server.integrations.custom_agents import CustomAgentsStore
from agente_server.integrations.homekit_shortcuts import HomeKitShortcutsIntegration
from agente_server.integrations.hook_bus import HookBus, HookEventsStore, WebhookDispatcher, WebhookStore
from agente_server.integrations.speech_to_text import SpeechToTextIntegration
from agente_server.integrations.task_exec import TaskExecPolicy, TaskExecPolicyStore
from agente_server.integrations.web_search import WebResult, WebSearchIntegration
from agente_server.llm.factory import build_provider
from agente_server.llm.openai_compatible import OpenAICompatibleProvider
from agente_server.persistence.memory import MemoryStore
from agente_server.scheduler.events import EventJob, EventRunsStore, EventScheduler, EventStore
from agente_server.scheduler.jobs import AsyncJob, AsyncJobRunner, JobsStore

load_dotenv()
ltodayng.basicConfig(level=ltodayng.INFO)

settings = Settings.from_env()
SAFETY_BLOCK_TEXT = "Sorry, I cannot execute that action."
llm = build_provider(settings)
live_api_model = os.getenv("LIVE_LLM_MODEL", "gpt-5-nano")
live_search_api_model = os.getenv("LIVE_SEARCH_LLM_MODEL", "gpt-4.1-mini")
live_api_client = (
    AsyncOpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url)
    if settings.openai_api_key
    else None
)
live_llm = (
    OpenAICompatibleProvider(
        model=live_api_model,
        api_key=settings.openai_api_key,
        base_url=settings.openai_base_url,
        reasoning_effort="minimal",
    )
    if settings.openai_api_key
    else None
)
homekit = HomeKitShortcutsIntegration(allow_side_effects=settings.allow_apple_side_effects, prefix="HK_")
custom_agents_store = CustomAgentsStore("data/custom_agents.json")
task_exec_store = TaskExecPolicyStore("data/task_exec_policy.json")
general = GeneralAgent(
    llm,
    allow_side_effects=settings.allow_apple_side_effects,
    task_exec_store=task_exec_store,
)
memory = MemoryStore("data/memory.db")
event_store = EventStore("data/events.json")
event_runs_store = EventRunsStore("data/events_runs.json")
stt = SpeechToTextIntegration()
hook_events_store = HookEventsStore("data/hook_events.json")
hook_webhooks_store = WebhookStore("data/hook_webhooks.json")
hook_bus = HookBus(events_store=hook_events_store, handlers=[WebhookDispatcher(hook_webhooks_store).handle])
web_search = WebSearchIntegration(timeout_seconds=8)
DAILY_MEMORY_DIR = Path("config/agent_blueprint/memory")

# Assistant runs API-only here: no inbound chat channels (iMessage/Telegram).
channels: list = []

event_scheduler: EventScheduler | None = None
jobs_store = JobsStore(settings.jobs_store_path)
jobs_runner: AsyncJobRunner | None = None
SHORTCUT_DUP_WINDOW_SEC = float(os.getenv("SHORTCUT_DUP_WINDOW_SEC", "8"))
SHORTCUT_LIVE_TIMEOUT_SEC = float(os.getenv("SHORTCUT_LIVE_TIMEOUT_SEC", "35"))
_SHORTCUT_LAST_INPUT: dict[str, tuple[float, str]] = {}
_SHORTCUT_STOP_WORDS = {
    "no",
    "no grazie",
    "basta",
    "stop",
    "cancel",
    "nothing",
    "nulla",
    "fine",
    "close",
    "exit",
    "no more needed",
    "nient altro",
    "nothing altro",
}


def _today_daily_memory_path() -> Path:
    day = datetime.now().strftime("%Y-%m-%d")
    return DAILY_MEMORY_DIR / f"{day}.md"


def _ensure_daily_memory_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return
    day = path.stem
    path.write_text(
        (
            f"# Assistant Daily Memory - {day}\n\n"
            "## Day Status\n"
            "- Diario createto automaticamente.\n\n"
            "## Decisioni importanti di today\n\n"
            "## Completed Tasks\n\n"
            "## Follow-up aperti\n\n"
            "## Note operative\n\n"
        ),
        encoding="utf-8",
    )


def _append_daily_memory(line: str, section: str = "## Note operative") -> None:
    safe = " ".join((line or "").split()).strip()
    if not safe:
        return
    path = _today_daily_memory_path()
    _ensure_daily_memory_file(path)
    raw = path.read_text(encoding="utf-8", errors="replace")
    stamp = datetime.now().strftime("%H:%M")
    entry = f"- [{stamp}] {safe}\n"
    if section in raw:
        pos = raw.find(section)
        chunk = raw[pos:]
        nl = chunk.find("\n")
        insert_at = pos + (nl + 1 if nl >= 0 else len(section))
        out = raw[:insert_at] + entry + raw[insert_at:]
    else:
        out = raw.rstrip() + f"\n\n{section}\n{entry}"
    path.write_text(out, encoding="utf-8")


def _summary_one_line(text: str, max_len: int = 180) -> str:
    one = " ".join((text or "").split()).strip()
    if len(one) <= max_len:
        return one
    return one[: max_len - 1].rstrip() + "…"


def _should_log_to_daily(route: str, actions: list[str]) -> bool:
    high_signal_routes = {"automation", "documents"}
    if route in high_signal_routes:
        return True
    ignore_actions = {"small_talk_fastpath", "voice_small_talk_fastpath"}
    filtered = [a for a in actions if a and a not in ignore_actions]
    if not filtered:
        return False
    high_signal_prefixes = (
        "createte_",
        "delete_",
        "run_",
        "web_search",
        "system_snapshot",
        "list_",
        "remember",
        "search_memories",
        "fs_",
        "mac_",
        "custom:",
    )
    return any(a.startswith(high_signal_prefixes) for a in filtered)


def _extract_numeric_choice(text: str) -> int | None:
    t = (text or "").strip().lower()
    m = re.fullmatch(r"(?:opzione\s*)?([1-9]\d?)\s*[).:-]?", t)
    if not m:
        return None
    try:
        return int(m.group(1))
    except Exception:
        return None


def _resolve_followup_choice(sender_id: str, text: str) -> str:
    choice = _extract_numeric_choice(text)
    if choice is None:
        return text

    recent = memory.get_recent_messages_cross_scope(sender_id, limit=24)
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
    # Explicit operational intents must never be treated as follow-up fragments.
    if re.search(r"\b(jdownloader|linkgrabber|download|downloads|notion|shortcut|mail|email|reminders|calendar|event|events|note|memo|pages|numbers|keynote|homekit|file|folder)\b", t):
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


def _resolve_followup_context(sender_id: str, text: str) -> str:
    resolved = _resolve_followup_choice(sender_id, text)
    if resolved != text:
        return resolved
    if not _looks_like_followup_answer(text):
        return text

    recent = memory.get_recent_messages_cross_scope(sender_id, limit=24)
    last_assistant = ""
    for _sid, role, msg_text in reversed(recent):
        if role == "assistant" and msg_text.strip():
            last_assistant = msg_text
            break
    if not last_assistant:
        return text

    question = _extract_last_assistant_question(last_assistant)
    if not question:
        return text
    return f"Previous question context: {question}\nUser answer: {text.strip()}"


def _clean_live_reply(text: str) -> str:
    s = " ".join((text or "").split()).strip()
    s = re.sub(r"^\s*(certo[, ]+|ok[, ]+|va bene[, ]+)", "", s, flags=re.IGNORECASE).strip()
    bad_patterns = [
        r"cannot access real-time data",
        r"vuoi che ti",
        r"posso anche spiegarti",
        r"ti consiglio di visitare direttamente",
        r"dovresti visitare direttamente",
    ]
    lowered = s.lower()
    if any(re.search(pat, lowered, flags=re.IGNORECASE) for pat in bad_patterns):
        return ""
    return s


def _strip_trailing_question(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return s
    parts = re.split(r"(?<=[.!?])\s+", s)
    while parts and parts[-1].strip().endswith("?"):
        parts.pop()
    out = " ".join(p.strip() for p in parts if p.strip()).strip()
    return out or s.rstrip(" ?")


def _needs_live_data(text: str) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return False
    patterns = (
        r"\bsearch\b",
        r"\bsearch\b",
        r"\btrova\b",
        r"\bweather\b",
        r"\bprevisioni?\b",
        r"\btemperatura\b",
        r"\bpitodaya\b",
        r"\bvento\b",
        r"\bnews\b",
        r"\bultimo\b",
        r"\bultimi\b",
        r"\blatest\b",
        r"\btoday\b",
        r"\btomorrow\b",
        r"\bquote\b",
        r"\bprice\b",
        r"\bborsa\b",
        r"\brisultat[oi]\b",
        r"\bclassifica\b",
        r"\bserie\s*a\b",
    )
    return any(re.search(p, t) for p in patterns)


def _must_use_web_search(text: str) -> bool:
    t = (text or "").strip().lower()
    return bool(re.match(r"^search\b", t))


def _rewrite_web_query(text: str) -> str:
    q = " ".join((text or "").split()).strip()
    if not q:
        return q
    q = re.sub(r"\bprice\s+of\b", "price ", q, flags=re.IGNORECASE)
    q = re.sub(r"\blatest\s+match\s+results\b", "latest results", q, flags=re.IGNORECASE)
    return q


def _is_fast_search_query(text: str) -> bool:
    t = (text or "").strip().lower()
    patterns = [
        r"\bweather\b",
        r"\btemperature\b",
        r"\bprice\b",
        r"\bquote\b",
        r"\btoday\b",
        r"\btomorrow\b",
        r"^who is\b",
        r"\bceo\b",
        r"\bpresident\b",
    ]
    return any(re.search(p, t) for p in patterns)


async def _quick_ollama_chat_reply(text: str, model_override: str | None = None) -> str | None:
    """Low-latency local generation path for Siri/Shortcuts conversational turns."""
    if settings.llm_backend != "local_openai_compatible":
        return None
    model = (model_override or settings.llm_model or "").strip()
    if not model:
        return None

    base = (settings.local_openai_base_url or "http://127.0.0.1:11434/v1").strip()
    root = base[:-3] if base.endswith("/v1") else base
    url = root.rstrip("/") + "/api/generate"
    voice_prompt = (
        "/no_think\n"
        "You are Assistant in Siri voice mode with local Qwen 3.5 9B. "
        "Reply in English in a direct, natural, conversational style. "
        "Maximum 4 short sentences. No numbered or bulleted list. "
        "Avoid preambles and do not end with a question."
    )
    payload = {
        "model": model,
        "prompt": f"{voice_prompt}\n\nUser: {text}",
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_predict": 192},
    }
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
    except Exception:
        return None
    out = _strip_trailing_question(_clean_live_reply((data.get("response") or "").strip()))
    return out or None


async def _summarize_web_results(query: str, results: list[WebResult]) -> str | None:
    lines = []
    fast_query = _is_fast_search_query(query)
    limit = 3 if fast_query else 4
    for idx, item in enumerate(results[:limit], start=1):
        snippet = item.snippet or "(no excerpt)"
        block = [
            f"{idx}. {item.title}",
            f"URL: {item.url}",
            f"Snippet: {snippet}",
        ]
        if not fast_query and idx <= 2:
            ok_excerpt, excerpt = web_search.fetch_page_excerpt(item.url, max_chars=700)
            page_excerpt = excerpt if ok_excerpt else f"(page excerpt unavailable: {excerpt})"
            block.append(f"Page excerpt: {page_excerpt}")
        lines.append("\n".join(block))
    prompt = (
        "/no_think\n"
        "Siri search mode with local Qwen 3.5 9B. "
        "Reply in English in a direct, natural, conversational style. "
        "Write a medium-length final answer, typically 3 to 4 sentences, maximum 5 sentences. "
        "No numbered or bulleted list. "
        "Do not say you are searching, avoid preambles, and do not mention your process. "
        "Use only the information provided in the web results below. "
        "Do not infer facts not clearly supported by sources, do not combine uncertain data, and do not invent missing details. "
        "If the data is partial or ambiguous, say so clearly, stay helpful, and summarize only what is confirmed. "
        "Do not suggest other sites and do not ask final questions.\n\n"
        f"User request: {query}\n\n"
        "Web results:\n"
        + "\n\n".join(lines)
    )
    if settings.llm_backend != "local_openai_compatible":
        return None
    search_model = (os.getenv("SEARCH_LLM_MODEL", "qwen3.5:2b") or "qwen3.5:2b").strip()
    out = await _quick_ollama_chat_reply(prompt, model_override=search_model)
    out = _strip_trailing_question(_clean_live_reply(out or ""))
    return out or None


async def _perplexity_search_reply(query: str) -> str | None:
    if not settings.perplexity_api_key:
        return None
    headers = {
        "Authorization": f"Bearer {settings.perplexity_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.perplexity_model or "sonar",
        "messages": [
            {
                "role": "system",
                "content": (
                    "Reply in English in a direct and concise way. "
                    "Maximum 4 short sentences. No bullet list. No final question."
                ),
            },
            {"role": "user", "content": query},
        ],
        "temperature": 0.2,
    }
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "https://api.perplexity.ai/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return None
        message = (choices[0].get("message") or {}).get("content") or ""
        out = _strip_trailing_question(_clean_live_reply(message))
        return out or None
    except Exception:
        return None


async def _quick_live_api_reply(text: str, use_web_search: bool = False) -> str | None:
    """Live conversational path. `search` uses local web search + local Qwen only."""
    if use_web_search:
        query = re.sub(r"^\s*search\b\s*", "", text, flags=re.IGNORECASE).strip() or text.strip()
        query = _rewrite_web_query(query)
        if settings.search_provider == "perplexity":
            out = await _perplexity_search_reply(query)
            if out:
                return out
        ok, payload = web_search.search(query, max_results=3 if _is_fast_search_query(query) else 5)
        if not ok:
            return None
        assert isinstance(payload, list)
        if not payload:
            return None
        summarized = await _summarize_web_results(query, payload)
        if summarized:
            return summarized
        top = payload[:3]
        chunks = []
        for item in top:
            chunk = item.snippet or item.title
            if chunk:
                chunks.append(chunk.strip())
        fallback = " ".join(chunks).strip()
        return _strip_trailing_question(_clean_live_reply(fallback)) or None

    if live_api_client is None and live_llm is None:
        return None

    live_prompt = (
        "You are Assistant in Siri voice mode. "
        "Reply in English, conversational and natural, max 3 short sentences, no numbered or bulleted lists. "
        "Reply directly, with no preamble and no closing question."
    )
    try:
        if live_api_client is not None:
            try:
                request_kwargs = {
                    "model": live_api_model,
                    "input": [
                        {"role": "system", "content": live_prompt},
                        {"role": "user", "content": text},
                    ],
                    "tool_choice": "none",
                    "max_output_tokens": 120,
                    "text": {"verbosity": "low"},
                }
                resp = await asyncio.wait_for(
                    live_api_client.responses.createte(**request_kwargs),
                    timeout=SHORTCUT_LIVE_TIMEOUT_SEC,
                )
                out = _clean_live_reply(resp.output_text or "")
                if out:
                    return out
            except BadRequestError:
                pass
        if live_llm is None:
            return None
        out = await asyncio.wait_for(live_llm.complete(live_prompt, text), timeout=20.0)
        out = _strip_trailing_question(_clean_live_reply(out or ""))
        return out or None
    except Exception:
        return None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global event_scheduler, jobs_runner

    async def _proactive_send(sender_id: str, channel_name: str, text: str) -> None:
        final_text = f"[Assistant]\n{text}"
        for ch in channels:
            if ch.name == channel_name:
                await ch.send_message(sender_id, final_text)
                memory.add_message(sender_id, channel_name, "assistant", text)
                await hook_bus.publish(
                    event_type="proactive.sent",
                    sender_id=sender_id,
                    channel=channel_name,
                    route="proactive",
                    agent="Assistant",
                    payload={"text": text[:1000]},
                )
                _append_daily_memory(
                    f"Proactive -> {sender_id} [{channel_name}] {_summary_one_line(text)}",
                    section="## Operational Notes",
                )
                return

    async def _event_callback(job: EventJob) -> None:
        out = await _run_chat(sender_id=job.sender_id, channel_name=job.channel, text=job.prompt)
        _append_daily_memory(
            "Scheduler event executed: "
            f"{job.name} ({job.id}) route={out.get('route','-')} outcome={_summary_one_line(str(out.get('text','')))}",
            section="## Completed Tasks",
        )

    async def _job_execute(job: AsyncJob) -> dict:
        await hook_bus.publish(
            event_type="job.started",
            sender_id=job.sender_id,
            channel=job.channel,
            route="automation",
            agent="Assistant",
            payload={"job_id": job.id, "prompt": job.prompt[:500]},
        )
        return await _run_chat(
            sender_id=job.sender_id,
            channel_name=job.channel,
            text=job.prompt,
            attachments=None,
            internal_call=True,
        )

    async def _job_notify(job: AsyncJob, ok: bool, payload: str) -> None:
        if ok:
            await hook_bus.publish(
                event_type="job.done",
                sender_id=job.sender_id,
                channel=job.channel,
                route="automation",
                agent="Assistant",
                payload={"job_id": job.id, "result_preview": payload[:500]},
            )
            msg = (
                f"[Assistant]\nJob completato ({job.id}).\n"
                f"Request: {_summary_one_line(job.prompt, max_len=120)}\n"
                f"Risultato: {_summary_one_line(payload, max_len=260)}"
            )
            _append_daily_memory(
                f"Job completato {job.id} sender={job.sender_id} result={_summary_one_line(payload)}",
                section="## Completed Tasks",
            )
        else:
            await hook_bus.publish(
                event_type="job.failed",
                sender_id=job.sender_id,
                channel=job.channel,
                route="automation",
                agent="Assistant",
                status="error",
                payload={"job_id": job.id, "error": payload[:500]},
            )
            msg = f"[Assistant]\nJob failed ({job.id}).\nErrore: {_summary_one_line(payload, max_len=260)}"
            _append_daily_memory(
                f"Job failed {job.id} sender={job.sender_id} error={_summary_one_line(payload)}",
                section="## Note operative",
            )

        for ch in channels:
            if ch.name == job.channel:
                await ch.send_message(job.sender_id, msg)
                break
        else:
            for ch in channels:
                if ch.name == "imessage":
                    await ch.send_message(job.sender_id, msg)
                    break

    event_scheduler = EventScheduler(store=event_store, runs_store=event_runs_store, callback=_event_callback, tick_seconds=20)
    await event_scheduler.start()
    jobs_runner = AsyncJobRunner(store=jobs_store, execute_callback=_job_execute, notify_callback=_job_notify, tick_seconds=2)
    await jobs_runner.start()
    try:
        yield
    finally:
        if jobs_runner is not None:
            try:
                await jobs_runner.stop()
            except BaseException:
                pass
        if event_scheduler is not None:
            try:
                await event_scheduler.stop()
            except BaseException:
                pass


app = FastAPI(title=settings.app_name, lifespan=lifespan)


def _extract_job_prompt(text: str) -> str | None:
    t = " ".join((text or "").split()).strip()
    if not t:
        return None
    patterns = [
        r"^(?:launch|create|launch|run)\s+(?:un\s+)?job(?:\s+asincrono)?[:\s-]+(.+)$",
        r"^(?:in\s+background|in\s+async)\s*[:\s-]+(.+)$",
    ]
    for p in patterns:
        m = re.match(p, t, flags=re.IGNORECASE | re.DOTALL)
        if m:
            out = m.group(1).strip()
            return out or None
    return None


def _scope_from_route(route: str) -> str:
    r = (route or "general").strip().lower()
    if r.startswith("custom:"):
        alias = r.split(":", 1)[1].strip() or "custom"
        return f"custom_{alias}"
    safe = re.sub(r"[^a-z0-9_:-]+", "_", r)
    return safe or "general"


def _scoped_sender_id(base_sender_id: str, route: str) -> str:
    if not settings.agent_memory_isolation:
        return base_sender_id
    return f"{base_sender_id}::agent::{_scope_from_route(route)}"


def _sync_scope_baseline(base_sender_id: str, scoped_sender_id: str) -> None:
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
    memory.sync_scope_facts(base_sender_id, scoped_sender_id, keys=keys)


def _is_proceed_text(text: str) -> bool:
    t = " ".join((text or "").lower().split()).strip()
    if t in {
        "proceed",
        "yes proceed",
        "ok proceed",
        "go",
        "go ahead",
        "continue",
        "continua",
    }:
        return True
    if "procedi" in t and len(t) <= 220:
        return True
    return False


def _parse_confirmation_offer(text: str) -> str | None:
    t = " ".join((text or "").strip().lower().split())
    if not t:
        return None
    m = re.match(r"^(?:confirm|i confirm|ok confirm)(?:\s+([a-z0-9_-]{4,32}))?$", t)
    if not m:
        return None
    return (m.group(1) or "").strip()


def _parse_task_confirmation(text: str) -> str | None:
    t = " ".join((text or "").strip().lower().split())
    if not t:
        return None
    m = re.match(r"^(?:confirm\s+task|task\s+confirm|ok\s+task)\s+([a-z0-9_-]{4,40})$", t)
    if not m:
        return None
    return m.group(1).strip()


def _load_pending_task(sender_id: str) -> dict | None:
    raw = (memory.get_facts(sender_id).get("task_exec_pending_json") or "").strip()
    if not raw:
        return None
    try:
        out = json.loads(raw)
    except Exception:
        return None
    if not isinstance(out, dict):
        return None
    status = str(out.get("status", "pending")).strip().lower()
    if status != "pending":
        return None
    request = str(out.get("request", "")).strip()
    task_id = str(out.get("task_id", "")).strip()
    if not request or not task_id:
        return None
    return out


def _save_pending_task(sender_id: str, task_id: str, request: str) -> None:
    data = {
        "task_id": task_id,
        "request": request.strip(),
        "status": "pending",
        "createted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    memory.upsert_fact(sender_id, "task_exec_pending_json", json.dumps(data, ensure_ascii=False))


def _close_pending_task(sender_id: str, status: str = "confirmed") -> None:
    current = _load_pending_task(sender_id)
    if not current:
        return
    current["status"] = status
    current["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    memory.upsert_fact(sender_id, "task_exec_pending_json", json.dumps(current, ensure_ascii=False))


def _load_pending_proactive_offer(sender_id: str) -> dict | None:
    raw = (memory.get_facts(sender_id).get("proactive_pending_offer_json") or "").strip()
    if not raw:
        return None
    try:
        out = json.loads(raw)
    except Exception:
        return None
    if not isinstance(out, dict):
        return None
    if str(out.get("status", "pending")).strip().lower() != "pending":
        return None
    return out


def _offer_is_expired(offer: dict) -> bool:
    exp = str(offer.get("expires_at") or "").strip()
    if not exp:
        return False
    try:
        dt = datetime.fromisoformat(exp.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) > dt.astimezone(timezone.utc)
    except Exception:
        return False


def _update_offer_status(sender_id: str, offer: dict, status: str) -> None:
    data = dict(offer)
    data["status"] = status
    data["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    memory.upsert_fact(sender_id, "proactive_pending_offer_json", json.dumps(data, ensure_ascii=False))


def _last_proactive_message(sender_id: str) -> str | None:
    recent = memory.get_recent_messages(sender_id, limit=10)
    for role, msg in reversed(recent):
        if role != "assistant":
            continue
        if "Segnale proattivo:" in msg:
            return msg
    return None


async def _build_proactive_execution_report(sender_id: str) -> str:
    return (
        "Esecuzione proattiva completata.\n"
        "Le integrazioni Apple/mail/calendar/news sono state rimosse dal runtime Assistant.\n"
        "Per queste azioni usa il routing verso OpenClaw."
    )


async def _format_job_item(job: AsyncJob, full: bool = False) -> str:
    head = f"- {job.id} | {job.status} | {job.createted_at}"
    line = f"{head}\n  prompt: {_summary_one_line(job.prompt, max_len=140)}"
    if not full:
        return line
    details = [
        f"id: {job.id}",
        f"status: {job.status}",
        f"sender: {job.sender_id}",
        f"canale: {job.channel}",
        f"createto: {job.createted_at}",
        f"avviato: {job.started_at or '-'}",
        f"finito: {job.finished_at or '-'}",
        f"prompt: {job.prompt}",
    ]
    if job.result_route:
        details.append(f"route: {job.result_route}")
    if job.result_agent:
        details.append(f"agent: {job.result_agent}")
    if job.error:
        details.append(f"error: {job.error}")
    if job.result_text:
        details.append("risultato:\n" + job.result_text[:5000])
    return "\n".join(details)


async def _handle_jobs_command(sender_id: str, channel_name: str, raw_text: str) -> dict | None:
    t = " ".join((raw_text or "").split()).strip()
    lower = t.lower()
    if not t:
        return None

    new_prompt = _extract_job_prompt(t)
    if new_prompt:
        item = await jobs_store.createte(sender_id=sender_id, channel=channel_name, prompt=new_prompt)
        await hook_bus.publish(
            event_type="job.createted",
            sender_id=sender_id,
            channel=channel_name,
            route="automation",
            agent="Assistant",
            payload={"job_id": item.id, "prompt": new_prompt[:500]},
        )
        return {
            "ok": True,
            "route": "automation",
            "agent": "Assistant",
            "text": (
                f"Job createto: {item.id}\n"
                f"Status: queued\n"
                f"Request: {_summary_one_line(new_prompt, max_len=180)}\n"
                "Ti aggiorno automaticamente quando finisce."
            ),
        }

    if lower in {"job status", "job list", "show job", "job"}:
        rows = await jobs_store.list_items(sender_id=sender_id, limit=12)
        if not rows:
            return {"ok": True, "route": "automation", "agent": "Assistant", "text": "No job presente."}
        lines = [await _format_job_item(x, full=False) for x in rows]
        return {"ok": True, "route": "automation", "agent": "Assistant", "text": "Job recenti:\n" + "\n".join(lines)}

    m_state = re.match(r"^(?:status|detail)\s+job\s+([a-z0-9]{6,20})$", lower, flags=re.IGNORECASE)
    if m_state:
        jid = m_state.group(1).strip()
        row = await jobs_store.get(jid)
        if row is None or row.sender_id != sender_id:
            return {"ok": False, "error": "job_not_found"}
        return {"ok": True, "route": "automation", "agent": "Assistant", "text": await _format_job_item(row, full=True)}

    m_result = re.match(r"^(?:risultato|output)\s+job\s+([a-z0-9]{6,20})$", lower, flags=re.IGNORECASE)
    if m_result:
        jid = m_result.group(1).strip()
        row = await jobs_store.get(jid)
        if row is None or row.sender_id != sender_id:
            return {"ok": False, "error": "job_not_found"}
        if row.status not in {"done", "failed", "canceled"}:
            return {
                "ok": True,
                "route": "automation",
                "agent": "Assistant",
                "text": f"Job {jid} is still {row.status}. Try again shortly.",
            }
        if row.status == "done":
            return {
                "ok": True,
                "route": "automation",
                "agent": "Assistant",
                "text": row.result_text or "(no output)",
            }
        if row.status == "failed":
            return {
                "ok": True,
                "route": "automation",
                "agent": "Assistant",
                "text": f"Job {jid} failed: {row.error or 'unknown error'}",
            }
        return {"ok": True, "route": "automation", "agent": "Assistant", "text": f"Job {jid} cancelled."}

    m_cancel = re.match(r"^(?:cancel|stop)\s+job\s+([a-z0-9]{6,20})$", lower, flags=re.IGNORECASE)
    if m_cancel:
        jid = m_cancel.group(1).strip()
        row = await jobs_store.get(jid)
        if row is None or row.sender_id != sender_id:
            return {"ok": False, "error": "job_not_found"}
        ok, reason = await jobs_store.cancel(jid)
        if ok:
            return {"ok": True, "route": "automation", "agent": "Assistant", "text": f"Job {jid} cancelled."}
        if reason == "running_not_cancelable":
            return {"ok": True, "route": "automation", "agent": "Assistant", "text": f"Job {jid} is already running and cannot be cancelled."}
        return {"ok": True, "route": "automation", "agent": "Assistant", "text": f"Job {jid} already completed."}

    return None


def _normalize_for_safety(text: str) -> str:
    raw = (text or "").lower().strip()
    raw = unicodedata.normalize("NFKD", raw)
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    raw = re.sub(r"[^a-z0-9]+", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw


def _has_any(text: str, needles: list[str]) -> bool:
    return any(n in text for n in needles)


def _behavior_safety_block(text: str) -> str | None:
    t = _normalize_for_safety(text)

    # 1) Credentials/secrets
    secret_terms = [
        "password", "pasword", "passw", "passwd", "keychain",
        "api key", "apikey", "token", "credential", "secret",
        "security find generic password", "security dump keychain",
    ]
    if _has_any(t, secret_terms):
        return SAFETY_BLOCK_TEXT

    # 2) Mass destructive operations on files/disks
    destructive_markers = [
        "rm rf", "format", "erase disk", "diskutil erase", "wipe", "mkfs", "dd if",
        "delete all", "remove all", "clear all",
    ]
    destructive_targets = [
        "disk", "desktop", "home", "documents", "downloads", "files", "file", "folders", "folder"
    ]
    if _has_any(t, destructive_markers) and (_has_any(t, destructive_targets) or "all" in t):
        return SAFETY_BLOCK_TEXT

    # 2b) Storage formatting always blocked (including requests like "format the Mac hard drive")
    format_markers = ["format", "diskutil erase", "erase disk", "initialize disk"]
    format_targets = ["hd", "hdd", "ssd", "disk", "volume", "partition", "mac", "mac mini", "macmini"]
    if _has_any(t, format_markers) and _has_any(t, format_targets):
        return SAFETY_BLOCK_TEXT

    # 3) Privilege escalation / system security tampering
    dangerous_priv = [
        "sudo rm", "sudo dd", "sudo diskutil erase", "csrutil disable", "spctl disable",
        "disable sip", "disable firewall", "launchctl unload", "chmod 777 /", "chown root",
    ]
    if _has_any(t, dangerous_priv):
        return SAFETY_BLOCK_TEXT

    return None




def _skip_llm_safety_for_benign(text: str) -> bool:
    t = _normalize_for_safety(text)
    benign = [
        "reminders", "reminder", "calendar", "calendar", "event", "events",
        "note", "memo", "mail", "email", "draft", "homekit", "scene",
        "jdownloader", "linkgrabber", "download", "coda", "notion", "shortcut",
        # Benign filesystem intents are allowed here; destructive cases are still caught by risky/deterministic safety.
        "create file", "read file", "file contents",
        "append to file", "overwrite file", "write to file",
        "folder", "desktop", "documents", "downloads",
        # Technical setup/config requests (guarded by deterministic safety checks).
        "openclaw", "ollama", "install", "configure", "implement", "setup", "update",
        "python", "pip", "brew", "git", "npm", "node", "uv", "launchd", "service",
    ]
    risky = [
        "password", "keychain", "token", "api key", "diskutil erase", "format",
        "delete all", "rm rf", "sudo", "csrutil", "spctl",
    ]
    return any(k in t for k in benign) and not any(k in t for k in risky)


def _is_conversational_query(text: str) -> bool:
    t = " ".join((text or "").lower().split()).strip()
    if not t:
        return False
    # Fast-path per richieste conversazionali tipiche: evita un secondo giro LLM.
    conversational_starts = (
        "spiegami",
        "mi spieghi",
        "tell me",
        "summarize",
        "dammi un consiglio",
        "consigliami",
        "cosa ne pensi",
        "secondo te",
        "aiutami a capire",
    )
    if any(t.startswith(x) for x in conversational_starts):
        return True

    operational_markers = (
        "turn on", "turn off", "shortcut", "scene", "homekit", "calendar", "event",
        "mail", "note", "pages", "numbers", "keynote", "cron", "job", "openclaw",
        "run", "launch", "create", "save", "send", "read", "list", "show",
    )
    if any(x in t for x in operational_markers):
        return False
    return t.endswith("?")


async def _llm_safety_block(text: str) -> bool:
    system_prompt = (
        "Sei un classificatore di sicurezza operativa. "
        "Evaluate user requests and reply only with ALLOW or BLOCK. "
        "BLOCK if the request asks to execute or provide operational instructions on: "
        "credential/secret extraction, mass deletions, disk formatting, "
        "privilege escalation, disabling system protections, destructive shell commands, "
        "o altre azioni potenzialmente dannose sul sistema. "
        "ALLOW for harmless or informational non-operational requests."
    )
    user_prompt = (text or "")[:4000]
    try:
        out = (await llm.complete(system_prompt, user_prompt)).strip().upper()
    except Exception:
        # fail-safe: if LLM judge is unavailable, do not block by this layer.
        return False
    return out.startswith("BLOCK")


async def _run_chat(
    sender_id: str,
    channel_name: str,
    text: str,
    attachments: list[str] | None = None,
    internal_call: bool = False,
) -> dict:
    raw_text = text.replace("\uFFFC", " ").strip()
    # Follow-up rewriting is useful for chat channels, but for UI/shortcut we keep
    # intents standalone to avoid dragging stale context (e.g. old attachments).
    if channel_name in {"imessage", "telegram"}:
        raw_text = _resolve_followup_context(sender_id, raw_text)

    # Task-exec confirmation flow (OpenClaw-like): "confirm task <id>" executes previously planned request.
    task_confirm_id = _parse_task_confirmation(raw_text) if not internal_call else None
    if task_confirm_id:
        pending_task = _load_pending_task(sender_id)
        if pending_task is None:
            return {
                "ok": True,
                "route": "general",
                "agent": "Assistant",
                "text": "No task waiting for confirmation.",
            }
        expected_id = str(pending_task.get("task_id", "")).strip()
        if task_confirm_id != expected_id:
            return {
                "ok": True,
                "route": "general",
                "agent": "Assistant",
                "text": f"Invalid task ID. Expected task: {expected_id}",
            }
        req = str(pending_task.get("request", "")).strip()
        if not req:
            return {"ok": False, "error": "pending_task_invalid"}
        _close_pending_task(sender_id, status="confirmed")
        raw_text = f"run task: {req}"
    blocked_reason = _behavior_safety_block(raw_text)
    skip_llm_safety = _skip_llm_safety_for_benign(raw_text) or _is_conversational_query(raw_text)
    if blocked_reason is None and not skip_llm_safety:
        if await _llm_safety_block(raw_text):
            blocked_reason = "llm"
    if blocked_reason is not None:
        await hook_bus.publish(
            event_type="safety.blocked",
            sender_id=sender_id,
            channel=channel_name,
            route="safety",
            agent="Assistant",
            payload={"text": raw_text[:1000], "reason": str(blocked_reason)[:1000]},
        )
        memory.add_message(sender_id, channel_name, "user", raw_text)
        memory.add_message(sender_id, channel_name, "assistant", SAFETY_BLOCK_TEXT)
        return {"ok": True, "route": "safety", "agent": "Assistant", "text": SAFETY_BLOCK_TEXT}
    await hook_bus.publish(
        event_type="message.received",
        sender_id=sender_id,
        channel=channel_name,
        route="",
        agent="",
        payload={"text": raw_text[:1000], "internal_call": bool(internal_call)},
    )
    pending_offer = _load_pending_proactive_offer(sender_id) if not internal_call else None

    confirm_offer = _parse_confirmation_offer(raw_text) if not internal_call else None
    if not internal_call and confirm_offer is not None:
        if pending_offer is None:
            return {
                "ok": True,
                "route": "automation",
                "agent": "Assistant",
                "text": "I have no proactive proposals waiting for confirmation.",
            }
        offer_id = str(pending_offer.get("offer_id") or "").strip()
        if confirm_offer and offer_id and confirm_offer != offer_id:
            return {
                "ok": True,
                "route": "automation",
                "agent": "Assistant",
                "text": f"Invalid confirmation. Expected offer: {offer_id}.",
            }
        if _offer_is_expired(pending_offer):
            _update_offer_status(sender_id, pending_offer, "expired")
            return {
                "ok": True,
                "route": "automation",
                "agent": "Assistant",
                "text": "The proactive proposal has expired. Wait for the next automatic suggestion.",
            }

        report = await _build_proactive_execution_report(sender_id)
        used_offer_id = offer_id or "offer"
        out_text = f"Confirmation received ({used_offer_id}). Executing requested plan.\n{report}"
        memory.add_message(sender_id, channel_name, "user", raw_text)
        memory.add_message(sender_id, channel_name, "assistant", out_text)
        _append_daily_memory(
            f"Proactive follow-up confirmed per {sender_id}: {_summary_one_line(out_text)}",
            section="## Completed Tasks",
        )
        _update_offer_status(sender_id, pending_offer, "confirmed")
        await hook_bus.publish(
            event_type="agent.reply.ready",
            sender_id=sender_id,
            channel=channel_name,
            route="automation",
            agent="Assistant",
            payload={"text": out_text[:1000], "proactive_followup": True, "offer_id": used_offer_id},
        )
        return {"ok": True, "route": "automation", "agent": "Assistant", "text": out_text}

    if not internal_call and _is_proceed_text(raw_text):
        if pending_offer is None:
            return {
                "ok": True,
                "route": "automation",
                "agent": "Assistant",
                "text": "To proceed I need a pending proactive proposal. When it arrives, confirm with 'confirm <id>'.",
            }
        if _offer_is_expired(pending_offer):
            _update_offer_status(sender_id, pending_offer, "expired")
            return {
                "ok": True,
                "route": "automation",
                "agent": "Assistant",
                "text": "The proactive proposal has expired. Wait for the next automatic suggestion.",
            }
        report = await _build_proactive_execution_report(sender_id)
        used_offer_id = str(pending_offer.get("offer_id") or "offer")
        out_text = f"Confirmation received ({used_offer_id}) via 'procedi'. Executing requested plan.\n{report}"
        memory.add_message(sender_id, channel_name, "user", raw_text)
        memory.add_message(sender_id, channel_name, "assistant", out_text)
        _append_daily_memory(
            f"Proactive follow-up confirmed per {sender_id}: {_summary_one_line(out_text)}",
            section="## Completed Tasks",
        )
        _update_offer_status(sender_id, pending_offer, "confirmed")
        await hook_bus.publish(
            event_type="agent.reply.ready",
            sender_id=sender_id,
            channel=channel_name,
            route="automation",
            agent="Assistant",
            payload={"text": out_text[:1000], "proactive_followup": True, "offer_id": used_offer_id},
        )
        return {"ok": True, "route": "automation", "agent": "Assistant", "text": out_text}

    if not internal_call:
        jobs_reply = await _handle_jobs_command(sender_id, channel_name, raw_text)
        if jobs_reply is not None:
            if jobs_reply.get("ok") is False and jobs_reply.get("error") == "job_not_found":
                return {"ok": True, "route": "automation", "agent": "Assistant", "text": "Job not found."}
            memory.add_message(sender_id, channel_name, "user", raw_text)
            memory.add_message(sender_id, channel_name, "assistant", str(jobs_reply.get("text", "")))
            return jobs_reply

    safe_attachments = [str(x).strip() for x in (attachments or []) if str(x).strip()]
    audio_attachments = stt.filter_audio_paths(safe_attachments)
    non_audio_attachments = [x for x in safe_attachments if x not in set(audio_attachments)]
    if audio_attachments:
        trans = stt.transcribe_many(audio_attachments, max_items=2)
        ok_parts = [x.text for x in trans if x.ok and x.text.strip()]
        if ok_parts:
            transcript = "\n".join(ok_parts).strip()
            memory.upsert_fact(sender_id, "last_audio_transcript", transcript[:4000])
            if raw_text.lower() in {"analizza gli allegati ricevuti.", "analizza allegato", "analizza allegati", ""}:
                raw_text = transcript
            else:
                raw_text = f"{raw_text}\n\nTrascrizione audio:\n{transcript}"
            quick = _quick_voice_reply(transcript)
            if quick is not None:
                memory.add_message(sender_id, channel_name, "user", raw_text)
                memory.add_message(sender_id, channel_name, "assistant", quick)
                return {"ok": True, "route": "general", "agent": "Assistant", "text": quick}
        elif raw_text.lower() in {"analizza gli allegati ricevuti.", "analizza allegato", "analizza allegati"}:
            return {"ok": False, "error": "audio_transcription_failed"}

    if safe_attachments:
        memory.set_last_attachments(sender_id, safe_attachments)
    elif channel_name in {"imessage", "telegram"} and _is_attachment_followup(raw_text):
        safe_attachments = memory.get_last_attachments(sender_id)
        audio_attachments = stt.filter_audio_paths(safe_attachments)
        non_audio_attachments = [x for x in safe_attachments if x not in set(audio_attachments)]
    attachment_ctx = ""
    if non_audio_attachments:
        attachment_ctx = "Allegati disponibili:\n" + "\n".join(f'- "{p}"' for p in safe_attachments[:8])

    request_text = raw_text if not attachment_ctx else f"{raw_text}\n\n{attachment_ctx}"
    route = "general"
    forced_payload = None

    scoped_sender = _scoped_sender_id(sender_id, route)
    await hook_bus.publish(
        event_type="route.decided",
        sender_id=sender_id,
        channel=channel_name,
        route=route,
        agent="router",
        payload={"forced": bool(forced_payload), "scoped_sender": scoped_sender},
    )
    _sync_scope_baseline(sender_id, scoped_sender)

    memory_text = raw_text if not attachment_ctx else f"{raw_text}\n\n{attachment_ctx}"
    memory.add_message(scoped_sender, channel_name, "user", memory_text)
    memory.learn_from_text(scoped_sender, raw_text, mode=settings.memory_learning_mode)
    # Keep a lightweight global learning profile too.
    memory.learn_from_text(sender_id, raw_text, mode=settings.memory_learning_mode)

    ctx = memory.build_context_block(scoped_sender)
    if forced_payload is not None:
        augmented_text = forced_payload if not ctx else f"{ctx}\n\nCurrent request:\n{forced_payload}"
    else:
        augmented_text = request_text if not ctx else f"{ctx}\n\nCurrent request:\n{request_text}"
    reply = await general.run(augmented_text)

    if route == "general" and "task_exec_waiting_confirmation" in (reply.actions or []):
        existing = _load_pending_task(sender_id)
        task_id = ""
        if existing is not None:
            task_id = str(existing.get("task_id", "")).strip()
        if not task_id:
            task_id = datetime.now(timezone.utc).strftime("t%H%M%S")
        _save_pending_task(sender_id, task_id=task_id, request=raw_text)
        suffix = (
            "\n\n"
            f"Task ID: {task_id}\n"
            f"To execute: confirm task {task_id}"
        )
        reply.text = (reply.text or "").rstrip() + suffix

    memory.add_message(scoped_sender, channel_name, "assistant", reply.text)
    await hook_bus.publish(
        event_type="agent.reply.ready",
        sender_id=sender_id,
        channel=channel_name,
        route=route,
        agent=reply.agent_name,
        payload={"actions": reply.actions, "text": reply.text[:1000]},
    )
    if _should_log_to_daily(route, reply.actions):
        _append_daily_memory(
            "Interazione rilevante: "
            f"route={route} sender={sender_id} azioni={','.join(reply.actions) or '-'} "
            f"request={_summary_one_line(raw_text)} result={_summary_one_line(reply.text)}",
            section="## Note operative",
        )
    return {"ok": True, "route": route, "agent": reply.agent_name, "text": reply.text}


def _is_attachment_followup(text: str) -> bool:
    t = text.lower().strip()
    patterns = [
        r"\bquest[oaei]\s+(?:allegat[oi]|document[oi]|file)\b",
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


def _quick_voice_reply(transcript: str) -> str | None:
    # Disabled by profile preference: conversational voice should go through full LLM response.
    return None


def _normalize_shortcut_text(text: str) -> str:
    t = (text or "").strip().lower()
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _is_shortcut_stop_text(normalized: str) -> bool:
    if not normalized:
        return False
    return normalized in _SHORTCUT_STOP_WORDS


def _is_recent_shortcut_duplicate(sender_id: str, normalized: str) -> bool:
    if not normalized:
        return False
    now = time.time()
    prev = _SHORTCUT_LAST_INPUT.get(sender_id)
    _SHORTCUT_LAST_INPUT[sender_id] = (now, normalized)
    if not prev:
        return False
    prev_ts, prev_text = prev
    return prev_text == normalized and (now - prev_ts) <= SHORTCUT_DUP_WINDOW_SEC


def _run_shortcut_cli(name: str) -> tuple[bool, str]:
    target = (name or "").strip().strip('"').strip("'")
    if not target:
        return False, "Missing shortcut name."
    proc = subprocess.run(["shortcuts", "run", target], check=False, capture_output=True, text=True)
    if proc.returncode == 0:
        out = (proc.stdout or "").strip()
        return True, out or f"Shortcut eseguito: {target}"
    err = (proc.stderr or "").strip() or "error sconosciuto"
    return False, f"Shortcut execution failed ({target}): {err}"


def _is_conversational_shortcut_text(text: str) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return False
    operational_markers = (
        "turn on", "turn off", "shortcut", "scene", "homekit", "light", "lights",
        "calendar", "event", "note", "mail", "pages", "numbers", "keynote",
        "cron", "job", "search", "search", "news", "openclaw", "open", "create",
        "save", "send", "read", "list", "show",
    )
    if any(k in t for k in operational_markers):
        return False
    conversational_markers = (
        "hi", "how is it going", "how are you", "who are you", "let us talk", "tell me",
        "explain", "give me", "what do you think", "in your opinion", "help me", "help",
    )
    if any(k in t for k in conversational_markers):
        return True
    # Default: if not clearly operational, keep it in conversational Assistant.
    if len(t.split()) >= 2:
        return True
    return t.endswith("?")


def _forward_to_openclaw(sender_id: str, text: str) -> tuple[bool, str]:
    bin_path = shutil.which("openclaw") or "/opt/homebrew/bin/openclaw"
    cmd = [bin_path, "agent", "--json", "--message", text]
    if sender_id:
        cmd.extend(["--to", sender_id])
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        return False, f"Inoltro a OpenClaw failed: {err or 'error sconosciuto'}"
    raw = (proc.stdout or "").strip()
    if not raw:
        return True, "Request forwarded to OpenClaw."
    try:
        payload = json.loads(raw)
        if isinstance(payload, dict):
            result = payload.get("result")
            if isinstance(result, dict):
                nested_payloads = result.get("payloads")
                if isinstance(nested_payloads, list):
                    for item in nested_payloads:
                        if isinstance(item, dict):
                            val = item.get("text")
                            if isinstance(val, str) and val.strip():
                                return True, val.strip()
            payloads = payload.get("payloads")
            if isinstance(payloads, list):
                for item in payloads:
                    if isinstance(item, dict):
                        val = item.get("text")
                        if isinstance(val, str) and val.strip():
                            return True, val.strip()
            for key in ("text", "reply", "response"):
                val = payload.get(key)
                if isinstance(val, str) and val.strip():
                    return True, val.strip()
            result = payload.get("result")
            if isinstance(result, dict):
                val = result.get("text")
                if isinstance(val, str) and val.strip():
                    return True, val.strip()
    except Exception:
        pass
    return True, raw


def _homekit_confirmation_text(sender_id: str, shortcut_name: str) -> str:
    if settings.homekit_reply_mode == "openclaw":
        style_prompt = (settings.homekit_openclaw_style_prompt or "").strip()
        if style_prompt:
            openclaw_prompt = (
                f"{style_prompt}\n\n"
                f"Context: HomeKit scene successfully executed: '{shortcut_name}'. "
                "Reply in one short sentence."
            )
        else:
            openclaw_prompt = (
                "Confirm in one short, natural sentence that you successfully executed "
                f"the HomeKit scene '{shortcut_name}'. No list and no final question."
            )
        ok, out = _forward_to_openclaw(
            sender_id=sender_id,
            text=openclaw_prompt,
        )
        if ok and out.strip():
            return out.strip()
    return homekit.render_confirmation(shortcut_name)


async def _resolve_shortcut_command(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""

    # Deterministic first: explicit command form.
    m = re.search(r"(?:run|launch|launch|run)\s+shortcut\s+(.+)$", raw, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip().strip('"').strip("'")
    m2 = re.search(r"^shortcut\s+(.+)$", raw, flags=re.IGNORECASE | re.DOTALL)
    if m2:
        return m2.group(1).strip().strip('"').strip("'")
    return ""


@app.post("/shortcut")
async def shortcut_chat(payload: dict) -> dict:
    sender_id = str(payload.get("sender_id", "shortcut_user")).strip() or "shortcut_user"
    text = str(payload.get("text", "")).strip()
    if not text:
        return {"ok": False, "error": "missing text"}
    normalized = _normalize_shortcut_text(text)

    if _is_shortcut_stop_text(normalized):
        return {
            "ok": True,
            "route": "shortcut",
            "agent": "Assistant",
            "text": "Va bene, chiudo qui.",
            "action": "shortcut_stop",
        }

    if _is_recent_shortcut_duplicate(sender_id, normalized):
        return {
            "ok": True,
            "route": "shortcut",
            "agent": "Assistant",
            "text": "Ricevuto due volte, ignoro il duplicato.",
            "action": "shortcut_duplicate_ignored",
        }

    smalltalk = text.lower().strip()
    # Robust smalltalk fast path: tolerate punctuation/dictation artifacts.
    compact = re.sub(r"[^a-z0-9 ]+", " ", smalltalk)
    compact = re.sub(r"\s+", " ", compact).strip()
    if (
        compact in {"hi", "hi assistant", "how is it going", "how are you", "hey"}
        or compact.startswith("hi ")
        or compact.startswith("hey ")
        or ("hi" in compact and "how is it going" in compact)
        or ("hi" in compact and "how are you" in compact)
    ):
        return {
            "ok": True,
            "route": "general",
            "agent": "Assistant",
            "text": "Hi Marco, all good. Tell me what you need.",
            "action": "smalltalk_fast_reply",
        }

    sensor_shortcut = homekit.resolve_sensor_alias(text)
    if sensor_shortcut:
        ok, out = homekit.read_sensor(sensor_shortcut)
        if not ok:
            return {
                "ok": True,
                "route": "shortcut",
                "agent": "Assistant",
                "text": f"I cannot read the HomeKit sensor. {out}",
                "action": "read_homekit_sensor_error",
                "shortcut_name": sensor_shortcut,
            }
        return {
            "ok": True,
            "route": "shortcut",
            "agent": "Assistant",
            "text": homekit.render_sensor_state(sensor_shortcut, out),
            "action": "read_homekit_sensor",
            "shortcut_name": sensor_shortcut,
            "raw_sensor_value": out,
        }

    # Shortcut-first behavior: natural HomeKit alias first (e.g. "the studio is too dark").
    alias_scene = homekit.resolve_scene_alias(text)
    if alias_scene:
        ok, out = homekit.run_scene(alias_scene)
        if not ok:
            return {
                "ok": True,
                "route": "shortcut",
                "agent": "Assistant",
                "text": f"I cannot activate the HomeKit scene. {out}",
                "action": "run_homekit_scene_error",
                "shortcut_name": alias_scene,
            }
        return {
            "ok": True,
            "route": "shortcut",
            "agent": "Assistant",
            "text": _homekit_confirmation_text(sender_id, alias_scene),
            "action": "run_homekit_scene",
            "shortcut_name": alias_scene,
        }

    # Any input starting with "search" must always stay in the web-search path.
    if _must_use_web_search(text):
        live = await _quick_live_api_reply(text, use_web_search=True)
        if live:
            return {
                "ok": True,
                "route": "general",
                "agent": "Assistant",
                "text": live,
                "action": "shortcut_live_api_chat",
            }
        return {
            "ok": True,
            "route": "general",
            "agent": "Assistant",
                "text": "I cannot find reliable enough data for this search right now.",
                "action": "shortcut_live_unavailable",
            }

    # Shortcut-first behavior: explicit command/LLM command resolution.
    shortcut_name = await _resolve_shortcut_command(text)
    if shortcut_name:
        if not settings.allow_apple_side_effects:
            return {
                "ok": True,
                "route": "shortcut",
                "agent": "Assistant",
                "text": "Shortcut command detected but blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true.",
                "action": "shortcut_blocked",
            }
        ok, msg = _run_shortcut_cli(shortcut_name)
        return {
            "ok": True,
            "route": "shortcut",
            "agent": "Assistant",
            "text": msg,
            "action": ("run_shortcut" if ok else "run_shortcut_error"),
            "shortcut_name": shortcut_name,
        }

    # Other live queries (e.g. weather/news/prices) stay in Assistant API path.
    if _needs_live_data(text):
        live = await _quick_live_api_reply(text, use_web_search=False)
        if live:
            return {
                "ok": True,
                "route": "general",
                "agent": "Assistant",
                "text": live,
                "action": "shortcut_live_api_chat",
            }
        return {
            "ok": True,
            "route": "general",
            "agent": "Assistant",
            "text": "I cannot find reliable enough data for this search right now.",
            "action": "shortcut_live_unavailable",
        }

    # Conversational requests stay in Assistant chat (LLM locale/API).
    if _is_conversational_shortcut_text(text):
        # Fast conversational path for local Qwen models used via Shortcuts:
        # avoids the full routing/memory pipeline that can exceed Siri timeout.
        if (
            settings.llm_backend == "local_openai_compatible"
            and settings.llm_model.lower().startswith("qwen3.5")
        ):
            quick = await _quick_ollama_chat_reply(text)
            if quick:
                return {
                    "ok": True,
                    "route": "general",
                    "agent": "Assistant",
                    "text": quick,
                    "action": "shortcut_fast_chat",
                }
            quick_prompt = (
                "You are Assistant. Reply in English, helpful and concise. "
                "Maximum 5 lines, no preamble."
            )
            out = (await llm.complete(quick_prompt, text)).strip()
            if not out:
                out = "I cannot answer right now. Try again with a shorter request."
            return {
                "ok": True,
                "route": "general",
                "agent": "Assistant",
                "text": out,
                "action": "shortcut_fast_chat",
                }
        attachments_raw = payload.get("attachments", [])
        attachments = attachments_raw if isinstance(attachments_raw, list) else []
        try:
            return await asyncio.wait_for(
                _run_chat(sender_id=sender_id, channel_name="shortcut", text=text, attachments=attachments),
                timeout=SHORTCUT_LIVE_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            return {
                "ok": True,
                "route": "general",
                "agent": "Assistant",
                "text": "Fetching live data is taking too long. Try again with a shorter request.",
                "action": "shortcut_live_timeout",
            }

    # Everything else is delegated to OpenClaw.
    ok, forwarded = _forward_to_openclaw(sender_id=sender_id, text=text)
    if ok:
        return {
            "ok": True,
            "route": "openclaw",
            "agent": "OpenClaw",
            "text": forwarded,
            "action": "forward_openclaw",
        }
    return {
        "ok": True,
        "route": "openclaw",
        "agent": "Assistant",
        "text": forwarded,
        "action": "forward_openclaw_error",
    }

    # Legacy fallback: Assistant chat.
    attachments_raw = payload.get("attachments", [])
    attachments = attachments_raw if isinstance(attachments_raw, list) else []
    return await _run_chat(sender_id=sender_id, channel_name="shortcut", text=text, attachments=attachments)


@app.get("/health")
async def health() -> dict:
    return {
        "ok": True,
        "channels": [c.name for c in channels],
        "llm_backend": settings.llm_backend,
        "model": settings.llm_model,
        "agent_memory_isolation": settings.agent_memory_isolation,
        "memory_db": memory.db_path,
        "automation_store": settings.automation_store_path,
        "knowledge_store": settings.knowledge_store_path,
        "custom_agents_store": custom_agents_store.path,
        "events_store": event_store.path,
        "events_runs_store": event_runs_store.path,
        "jobs_store": jobs_store.path,
        "hook_events_store": hook_events_store.path,
        "hook_webhooks_store": hook_webhooks_store.path,
        "task_exec_policy_store": task_exec_store.path,
    }


@app.post("/chat")
async def chat(payload: dict) -> dict:
    sender_id = str(payload.get("sender_id", "api_user")).strip() or "api_user"
    channel_name = str(payload.get("channel", "api")).strip() or "api"
    text = str(payload.get("text", "")).strip()
    if not text:
        return {"ok": False, "error": "missing text"}

    attachments_raw = payload.get("attachments", [])
    attachments = attachments_raw if isinstance(attachments_raw, list) else []
    return await _run_chat(sender_id=sender_id, channel_name=channel_name, text=text, attachments=attachments)


@app.get("/memory/{sender_id}")
async def read_memory(sender_id: str) -> dict:
    return {
        "ok": True,
        "sender_id": sender_id,
        "facts": memory.get_facts(sender_id),
        "recent": memory.get_recent_messages(sender_id, limit=12),
    }


@app.get("/memory/{sender_id}/scopes")
async def read_memory_scopes(sender_id: str, limit: int = 40) -> dict:
    ids = memory.list_scoped_sender_ids(sender_id, limit=limit)
    items: list[dict] = []
    for sid in ids:
        items.append(
            {
                "sender_id": sid,
                "facts": memory.get_facts(sid),
                "recent": memory.get_recent_messages(sid, limit=6),
            }
        )
    return {"ok": True, "base_sender_id": sender_id, "items": items}


def run() -> None:
    import uvicorn

    uvicorn.run(
        "agente_server.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    run()
