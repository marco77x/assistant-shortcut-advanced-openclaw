from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable

from agente_server.integrations.apple import AppleIntegration
from agente_server.integrations.monitor import MonitorIntegration
from agente_server.integrations.web_search import WebSearchIntegration
from agente_server.llm.base import LLMProvider
from agente_server.persistence.memory import MemoryStore
from agente_server.scheduler.events import EventRunsStore


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _dt_to_str(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _str_to_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        out = datetime.fromisoformat(value)
        if out.tzinfo is None:
            out = out.replace(tzinfo=timezone.utc)
        return out.astimezone(timezone.utc)
    except Exception:
        return None


@dataclass
class ProactivePolicy:
    enabled: bool
    mode: str
    target_sender_id: str
    channel: str
    check_interval_seconds: int
    cooldown_minutes: int
    max_suggestions_per_day: int
    cpu_load_1m_threshold: float
    disk_used_percent_threshold: int
    memory_free_gb_threshold: float
    enable_monitor: bool
    enable_calendar: bool
    enable_reminders: bool
    enable_mail: bool
    enable_openai_news: bool
    enable_task_updates: bool
    enable_free_initiative: bool
    openai_news_query: str
    calendar_days_ahead: int
    reminders_limit: int
    mail_limit: int
    task_updates_limit: int
    free_initiative_hours: int
    mail_important_keywords_csv: str
    monitor_cooldown_minutes: int
    calendar_cooldown_minutes: int
    reminders_cooldown_minutes: int
    mail_cooldown_minutes: int
    news_cooldown_minutes: int
    task_cooldown_minutes: int
    free_initiative_cooldown_minutes: int


@dataclass
class ProactiveState:
    last_check_at: str | None
    last_suggestion_at: str | None
    last_reason: str | None
    sent_today_utc: int
    sent_day_utc: str
    last_calendar_hash: str | None
    last_reminders_hash: str | None
    last_mail_hash: str | None
    last_news_hash: str | None
    last_task_run_id: str | None
    last_openai_news_at: str | None
    last_free_suggestion_at: str | None
    last_monitor_suggestion_at: str | None
    last_calendar_suggestion_at: str | None
    last_reminders_suggestion_at: str | None
    last_mail_suggestion_at: str | None
    last_news_suggestion_at: str | None
    last_task_suggestion_at: str | None


class ProactivePolicyStore:
    def __init__(self, policy_path: str = "data/proactive_policy.json", state_path: str = "data/proactive_state.json") -> None:
        self._policy_path = Path(policy_path)
        self._state_path = Path(state_path)
        self._policy_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def policy_path(self) -> str:
        return str(self._policy_path)

    @property
    def state_path(self) -> str:
        return str(self._state_path)

    def load_policy(self, default_target: str = "user@example.com") -> ProactivePolicy:
        default = ProactivePolicy(
            enabled=True,
            mode="proactive_controlled",
            target_sender_id=default_target,
            channel="imessage",
            check_interval_seconds=1800,
            cooldown_minutes=30,
            max_suggestions_per_day=6,
            cpu_load_1m_threshold=3.2,
            disk_used_percent_threshold=92,
            memory_free_gb_threshold=1.0,
            enable_monitor=False,
            enable_calendar=True,
            enable_reminders=True,
            enable_mail=True,
            enable_openai_news=True,
            enable_task_updates=True,
            enable_free_initiative=True,
            openai_news_query="latest OpenAI news today",
            calendar_days_ahead=1,
            reminders_limit=20,
            mail_limit=20,
            task_updates_limit=10,
            free_initiative_hours=8,
            mail_important_keywords_csv="urgent,deadline,payment,contract,meeting,confirmation,action required",
            monitor_cooldown_minutes=30,
            calendar_cooldown_minutes=60,
            reminders_cooldown_minutes=45,
            mail_cooldown_minutes=60,
            news_cooldown_minutes=360,
            task_cooldown_minutes=30,
            free_initiative_cooldown_minutes=240,
        )
        if not self._policy_path.exists():
            self.save_policy(default)
            return default
        try:
            raw = json.loads(self._policy_path.read_text(encoding="utf-8"))
            return ProactivePolicy(
                enabled=bool(raw.get("enabled", default.enabled)),
                mode=str(raw.get("mode", default.mode)),
                target_sender_id=str(raw.get("target_sender_id", default.target_sender_id)),
                channel=str(raw.get("channel", default.channel)),
                check_interval_seconds=max(30, int(raw.get("check_interval_seconds", default.check_interval_seconds))),
                cooldown_minutes=max(1, int(raw.get("cooldown_minutes", default.cooldown_minutes))),
                max_suggestions_per_day=max(1, int(raw.get("max_suggestions_per_day", default.max_suggestions_per_day))),
                cpu_load_1m_threshold=float(raw.get("cpu_load_1m_threshold", default.cpu_load_1m_threshold)),
                disk_used_percent_threshold=max(1, min(100, int(raw.get("disk_used_percent_threshold", default.disk_used_percent_threshold)))),
                memory_free_gb_threshold=max(0.1, float(raw.get("memory_free_gb_threshold", default.memory_free_gb_threshold))),
                enable_monitor=bool(raw.get("enable_monitor", default.enable_monitor)),
                enable_calendar=bool(raw.get("enable_calendar", default.enable_calendar)),
                enable_reminders=bool(raw.get("enable_reminders", default.enable_reminders)),
                enable_mail=bool(raw.get("enable_mail", default.enable_mail)),
                enable_openai_news=bool(raw.get("enable_openai_news", default.enable_openai_news)),
                enable_task_updates=bool(raw.get("enable_task_updates", default.enable_task_updates)),
                enable_free_initiative=bool(raw.get("enable_free_initiative", default.enable_free_initiative)),
                openai_news_query=str(raw.get("openai_news_query", default.openai_news_query)).strip() or default.openai_news_query,
                calendar_days_ahead=max(1, min(7, int(raw.get("calendar_days_ahead", default.calendar_days_ahead)))),
                reminders_limit=max(5, min(100, int(raw.get("reminders_limit", default.reminders_limit)))),
                mail_limit=max(5, min(100, int(raw.get("mail_limit", default.mail_limit)))),
                task_updates_limit=max(1, min(100, int(raw.get("task_updates_limit", default.task_updates_limit)))),
                free_initiative_hours=max(1, min(48, int(raw.get("free_initiative_hours", default.free_initiative_hours)))),
                mail_important_keywords_csv=str(raw.get("mail_important_keywords_csv", default.mail_important_keywords_csv)).strip()
                or default.mail_important_keywords_csv,
                monitor_cooldown_minutes=max(1, int(raw.get("monitor_cooldown_minutes", default.monitor_cooldown_minutes))),
                calendar_cooldown_minutes=max(1, int(raw.get("calendar_cooldown_minutes", default.calendar_cooldown_minutes))),
                reminders_cooldown_minutes=max(1, int(raw.get("reminders_cooldown_minutes", default.reminders_cooldown_minutes))),
                mail_cooldown_minutes=max(1, int(raw.get("mail_cooldown_minutes", default.mail_cooldown_minutes))),
                news_cooldown_minutes=max(1, int(raw.get("news_cooldown_minutes", default.news_cooldown_minutes))),
                task_cooldown_minutes=max(1, int(raw.get("task_cooldown_minutes", default.task_cooldown_minutes))),
                free_initiative_cooldown_minutes=max(
                    1, int(raw.get("free_initiative_cooldown_minutes", default.free_initiative_cooldown_minutes))
                ),
            )
        except Exception:
            self.save_policy(default)
            return default

    def save_policy(self, policy: ProactivePolicy) -> None:
        self._policy_path.write_text(json.dumps(asdict(policy), ensure_ascii=False, indent=2), encoding="utf-8")

    def load_state(self) -> ProactiveState:
        day = _utc_now().strftime("%Y-%m-%d")
        default = ProactiveState(
            last_check_at=None,
            last_suggestion_at=None,
            last_reason=None,
            sent_today_utc=0,
            sent_day_utc=day,
            last_calendar_hash=None,
            last_reminders_hash=None,
            last_mail_hash=None,
            last_news_hash=None,
            last_task_run_id=None,
            last_openai_news_at=None,
            last_free_suggestion_at=None,
            last_monitor_suggestion_at=None,
            last_calendar_suggestion_at=None,
            last_reminders_suggestion_at=None,
            last_mail_suggestion_at=None,
            last_news_suggestion_at=None,
            last_task_suggestion_at=None,
        )
        if not self._state_path.exists():
            self.save_state(default)
            return default
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            state = ProactiveState(
                last_check_at=str(raw.get("last_check_at")) if raw.get("last_check_at") else None,
                last_suggestion_at=str(raw.get("last_suggestion_at")) if raw.get("last_suggestion_at") else None,
                last_reason=str(raw.get("last_reason")) if raw.get("last_reason") else None,
                sent_today_utc=max(0, int(raw.get("sent_today_utc", 0))),
                sent_day_utc=str(raw.get("sent_day_utc", day)),
                last_calendar_hash=str(raw.get("last_calendar_hash")) if raw.get("last_calendar_hash") else None,
                last_reminders_hash=str(raw.get("last_reminders_hash")) if raw.get("last_reminders_hash") else None,
                last_mail_hash=str(raw.get("last_mail_hash")) if raw.get("last_mail_hash") else None,
                last_news_hash=str(raw.get("last_news_hash")) if raw.get("last_news_hash") else None,
                last_task_run_id=str(raw.get("last_task_run_id")) if raw.get("last_task_run_id") else None,
                last_openai_news_at=str(raw.get("last_openai_news_at")) if raw.get("last_openai_news_at") else None,
                last_free_suggestion_at=str(raw.get("last_free_suggestion_at")) if raw.get("last_free_suggestion_at") else None,
                last_monitor_suggestion_at=(
                    str(raw.get("last_monitor_suggestion_at")) if raw.get("last_monitor_suggestion_at") else None
                ),
                last_calendar_suggestion_at=(
                    str(raw.get("last_calendar_suggestion_at")) if raw.get("last_calendar_suggestion_at") else None
                ),
                last_reminders_suggestion_at=(
                    str(raw.get("last_reminders_suggestion_at")) if raw.get("last_reminders_suggestion_at") else None
                ),
                last_mail_suggestion_at=str(raw.get("last_mail_suggestion_at")) if raw.get("last_mail_suggestion_at") else None,
                last_news_suggestion_at=str(raw.get("last_news_suggestion_at")) if raw.get("last_news_suggestion_at") else None,
                last_task_suggestion_at=str(raw.get("last_task_suggestion_at")) if raw.get("last_task_suggestion_at") else None,
            )
            if state.sent_day_utc != day:
                state.sent_day_utc = day
                state.sent_today_utc = 0
            return state
        except Exception:
            self.save_state(default)
            return default

    def save_state(self, state: ProactiveState) -> None:
        self._state_path.write_text(json.dumps(asdict(state), ensure_ascii=False, indent=2), encoding="utf-8")


class ProactiveEngine:
    def __init__(
        self,
        store: ProactivePolicyStore,
        send_callback: Callable[[str, str, str], Awaitable[None]],
        monitor: MonitorIntegration | None = None,
        apple: AppleIntegration | None = None,
        event_runs: EventRunsStore | None = None,
        web_search: WebSearchIntegration | None = None,
        memory: MemoryStore | None = None,
        llm: LLMProvider | None = None,
    ) -> None:
        self._store = store
        self._send_callback = send_callback
        self._monitor = monitor or MonitorIntegration()
        self._apple = apple or AppleIntegration(allow_side_effects=False)
        self._event_runs = event_runs or EventRunsStore()
        self._web = web_search or WebSearchIntegration(timeout_seconds=8)
        self._memory = memory
        self._llm = llm
        self._task: asyncio.Task | None = None
        self._running = False

    async def start(self, default_target: str = "user@example.com") -> None:
        self._store.load_policy(default_target=default_target)
        self._store.load_state()
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="proactive-engine")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass
            self._task = None

    async def _loop(self) -> None:
        while self._running:
            policy = self._store.load_policy()
            state = self._store.load_state()
            state.last_check_at = _dt_to_str(_utc_now())

            if policy.enabled and policy.mode in {"proactive_controlled", "proactive_cognitive"}:
                item = self._build_suggestion(policy, state)
                if item is not None and policy.target_sender_id:
                    source, suggestion = item
                    now = _utc_now()
                    base_text = self._as_cognitive_push(
                        sender_id=policy.target_sender_id,
                        source=source,
                        suggestion=suggestion,
                    )
                    out_text = await self._llm_finalize_proactive_text(
                        sender_id=policy.target_sender_id,
                        source=source,
                        base_text=base_text,
                        policy=policy,
                    )
                    await self._send_callback(policy.target_sender_id, policy.channel, out_text)
                    state.last_suggestion_at = _dt_to_str(now)
                    state.sent_day_utc = now.strftime("%Y-%m-%d")
                    state.sent_today_utc += 1
                    state.last_reason = out_text.split("\n", 1)[0][:120]
                    self._mark_source_sent(state, source, now)

            self._store.save_state(state)
            await self._sleep_with_live_policy(max(30, int(policy.check_interval_seconds)))

    async def _llm_finalize_proactive_text(
        self,
        sender_id: str,
        source: str,
        base_text: str,
        policy: ProactivePolicy,
    ) -> str:
        clean = self._sanitize_proactive_text(base_text)
        if self._llm is None:
            return self._truncate_text(clean, max_chars=800)

        facts = self._memory.get_facts(sender_id) if self._memory is not None else {}
        interests = (facts.get("interests_top") or "").strip()
        style = (facts.get("style_preference") or "").strip()
        profile = []
        if interests:
            profile.append(f"interests: {self._shorten_line(interests, 120)}")
        if style:
            profile.append(f"style: {self._shorten_line(style, 120)}")
        profile_txt = " | ".join(profile) if profile else "(no explicit profile)"

        system = (
            "You are Assistant in proactive LLM-first mode. "
            "Goal: send a useful, concrete, and brief message. "
            "Mandatory rules: "
            "1) Do not execute actions on the Mac and do not promise automatic execution. "
            "2) No meta-text about policy, internal profile, constraints, or prompts. "
            "3) Never mention 'Mac mini server'. "
            "4) Stile: massimo 6 righe, frasi concise, no ripetizione. "
            "5) Se source='news' mantieni solo notizie AI/OpenAI ad alta rilevanza pratica. "
            "6) Close with at most one next-step proposal."
        )
        user = (
            f"source: {source}\n"
            f"policy_mode: {policy.mode}\n"
            f"user_profile: {profile_txt}\n\n"
            f"text_base:\n{clean}\n\n"
            "Rewrite the final message in English while respecting these rules."
        )
        try:
            out = (await self._llm.complete(system, user)).strip()
        except Exception:
            return self._truncate_text(clean, max_chars=800)

        out = re.sub(r"^```(?:text|markdown)?", "", out, flags=re.IGNORECASE).replace("```", "").strip()
        out = self._sanitize_proactive_text(out)
        if not out:
            out = clean
        return self._truncate_text(out, max_chars=800)

    async def _sleep_with_live_policy(self, base_seconds: int) -> None:
        # Sleep in short chunks so policy changes from UI become active quickly.
        elapsed = 0
        target = max(30, int(base_seconds))
        while self._running and elapsed < target:
            step = min(30, max(1, target - elapsed))
            await asyncio.sleep(step)
            elapsed += step
            live = self._store.load_policy()
            target = max(30, int(live.check_interval_seconds))

    def _build_suggestion(self, policy: ProactivePolicy, state: ProactiveState) -> tuple[str, str] | None:
        now = _utc_now()
        today = now.strftime("%Y-%m-%d")
        if state.sent_day_utc != today:
            state.sent_day_utc = today
            state.sent_today_utc = 0
        if state.sent_today_utc >= policy.max_suggestions_per_day:
            return None

        last_sent = _str_to_dt(state.last_suggestion_at)
        if last_sent is not None and now - last_sent < timedelta(minutes=policy.cooldown_minutes):
            return None

        # LLM-first: prefer autonomous free initiative synthesis before rigid rule templates.
        if policy.enable_free_initiative:
            if not self._source_on_cooldown(state.last_free_suggestion_at, policy.free_initiative_cooldown_minutes, now):
                state.last_free_suggestion_at = _dt_to_str(now)
                return ("free", self._build_free_initiative_snapshot(policy, policy.target_sender_id))

        # 1) Task updates (events scheduler outcomes).
        if policy.enable_task_updates:
            runs = self._event_runs.list_runs(limit=policy.task_updates_limit)
            if runs:
                latest = runs[0]
                if latest.id and latest.id != (state.last_task_run_id or ""):
                    state.last_task_run_id = latest.id
                    if not self._source_on_cooldown(state.last_task_suggestion_at, policy.task_cooldown_minutes, now):
                        if latest.status == "success":
                            return ("task", (
                                f"Noted that task {latest.event_name} was completed successfully.\n"
                                f"Ultima esecuzione riuscita alle {latest.finished_at}.\n"
                                "Riepilogo operativo disponibile: comando consigliato 'dettaglio task'."
                            ))
                        return ("task", (
                            f"Ho rilevato un problema nel task {latest.event_name}.\n"
                            f"Error: {latest.error or 'n/d'}.\n"
                            "Recovery suggerito disponibile: chiedi 'recovery task'."
                        ))

        # 2) Calendar upcoming snapshot.
        if policy.enable_calendar:
            cal = self._safe_text(self._apple.list_calendar_events(days_ahead=policy.calendar_days_ahead))
            if cal:
                h = self._hash(cal)
                if h != (state.last_calendar_hash or ""):
                    if not self._source_on_cooldown(state.last_calendar_suggestion_at, policy.calendar_cooldown_minutes, now):
                        state.last_calendar_hash = h
                        first = self._first_lines(cal, max_lines=2)
                        return ("calendar", (
                            "Aggiornamento calendar.\n"
                            f"Upcoming events:\n{first}"
                        ))

        # 3) Reminders snapshot.
        if policy.enable_reminders:
            rem = self._safe_text(self._apple.list_reminders(limit=policy.reminders_limit))
            if rem:
                h = self._hash(rem)
                if h != (state.last_reminders_hash or ""):
                    if not self._source_on_cooldown(state.last_reminders_suggestion_at, policy.reminders_cooldown_minutes, now):
                        state.last_reminders_hash = h
                        first = self._first_lines(rem, max_lines=3)
                        return ("reminders", (
                            "Reminders updated.\n"
                            f"Current priorities:\n{first}"
                        ))

        # 4) Important unread mail snapshot.
        if policy.enable_mail:
            unread = self._safe_text(self._apple.list_unread_mail(limit=policy.mail_limit))
            if unread:
                important = self._pick_important_mails(unread, policy.mail_important_keywords_csv)
                if important:
                    h = self._hash("\n".join(important))
                    if h != (state.last_mail_hash or ""):
                        if not self._source_on_cooldown(state.last_mail_suggestion_at, policy.mail_cooldown_minutes, now):
                            state.last_mail_hash = h
                            top = self._first_lines("\n".join(important), max_lines=2)
                            return ("mail", (
                                "Important unread emails.\n"
                                f"Top priorities:\n{top}"
                            ))

        # 5) OpenAI/news check (throttled).
        if policy.enable_openai_news:
            last_news_at = _str_to_dt(state.last_openai_news_at)
            if last_news_at is None or now - last_news_at >= timedelta(minutes=policy.news_cooldown_minutes):
                state.last_openai_news_at = _dt_to_str(now)
                ok, payload = self._web.search(policy.openai_news_query, max_results=4)
                if ok and isinstance(payload, list) and payload:
                    digest = "\n".join(f"- {x.title} | {x.url}" for x in payload[:4])
                    h = self._hash(digest)
                    if h != (state.last_news_hash or ""):
                        if not self._source_on_cooldown(state.last_news_suggestion_at, policy.news_cooldown_minutes, now):
                            state.last_news_hash = h
                            top = "\n".join(f"- {self._shorten_line(x.title, 110)} | {x.url}" for x in payload[:2])
                            return ("news", (
                                "Relevant AI updates.\n"
                                f"{top}"
                            ))

        # 6) Optional monitor fallback (disabled by default).
        if policy.enable_monitor:
            snapshot = self._monitor.system_snapshot()
            load_1m = self._extract_load_1m(snapshot)
            disk_used = self._extract_disk_used_percent(snapshot)
            mem_free = self._extract_mem_free_gb(snapshot)

            if load_1m is not None and load_1m >= policy.cpu_load_1m_threshold:
                if not self._source_on_cooldown(state.last_monitor_suggestion_at, policy.monitor_cooldown_minutes, now):
                    return ("monitor", (
                        f"The Mac load is high (load 1m={load_1m:.2f}).\n"
                        "If you want, I can identify heavy processes now and suggest an optimization plan."
                    ))
            if disk_used is not None and disk_used >= policy.disk_used_percent_threshold:
                if not self._source_on_cooldown(state.last_monitor_suggestion_at, policy.monitor_cooldown_minutes, now):
                    return ("monitor", (
                        f"Lo spazio disco sta diventando critico ({disk_used}%).\n"
                        "If you want, I can prepare a safe cleanup list of the heaviest folders."
                    ))
            if mem_free is not None and mem_free <= policy.memory_free_gb_threshold:
                if not self._source_on_cooldown(state.last_monitor_suggestion_at, policy.monitor_cooldown_minutes, now):
                    return ("monitor", (
                        f"Free memory is low ({mem_free:.2f}GB).\n"
                        "If you want, I can prepare an analysis of processes consuming the most RAM."
                    ))

        return None

    def _build_free_initiative_snapshot(self, policy: ProactivePolicy, sender_id: str) -> str:
        parts: list[str] = ["Aggiornamento proattivo utile."]
        focus_terms = self._infer_focus_terms(sender_id)

        cal = self._safe_text(self._apple.list_calendar_events(days_ahead=max(1, policy.calendar_days_ahead)))
        rem = self._safe_text(self._apple.list_reminders(limit=max(5, policy.reminders_limit)))
        unread = self._safe_text(self._apple.list_unread_mail(limit=max(5, policy.mail_limit)))

        if cal:
            parts.append("Events:")
            parts.append(self._first_lines(cal, max_lines=2))

        if rem:
            parts.append("Reminders:")
            parts.append(self._first_lines(rem, max_lines=2))

        if unread:
            important = self._pick_important_mails(unread, policy.mail_important_keywords_csv)
            if important:
                parts.append("Mail prioritarie:")
                parts.append("\n".join(f"- {self._shorten_line(x, 140)}" for x in important[:2]))

        ai_news = self._fetch_ai_world_news(policy)
        if ai_news:
            parts.append("News AI:")
            for x in ai_news[:2]:
                parts.append(f"- {self._shorten_line(x.title, 100)} | {x.url}")

        advice = self._build_brain_recommendations(
            sender_id=sender_id,
            focus_terms=focus_terms,
            calendar_text=cal,
            reminders_text=rem,
            unread_text=unread,
            ai_news=ai_news,
        )
        if advice:
            parts.append("Prossime mosse:")
            for line in advice[:2]:
                parts.append(f"- {line}")
        text = "\n".join(parts)
        text = self._sanitize_proactive_text(text)
        return self._truncate_text(text, max_chars=900)


    def _profile_hint(self, sender_id: str) -> str:
        if self._memory is None:
            return ""
        facts = self._memory.get_facts(sender_id)
        bits: list[str] = []
        interests = (facts.get("interests_top") or "").strip()
        if interests:
            bits.append("interests: " + self._shorten_line(interests, 80))
        return " | ".join(bits[:1]).strip()

    def _offer_action_text(self, source: str) -> str:
        mapping = {
            "task": "preparare il dettaglio operativo del task e il recovery",
            "calendar": "preparare la vista prioritaria della giornata",
            "reminders": "ordinare i reminders per priorita e tempo",
            "mail": "preparare una draft follow-up per le mail prioritarie",
            "news": "prepare an in-depth report with sources and practical impact",
            "monitor": "preparare un piano di ottimizzazione del Mac",
            "free": "preparare una mini-priorita personalizzata pronta all'uso",
        }
        return mapping.get(source, "preparare il piano operativo suggerito")

    def _remember_pending_offer(self, sender_id: str, source: str, now: datetime) -> str:
        offer_id = f"p{now.strftime('%H%M%S')}{source[:2]}"
        if self._memory is None or not sender_id:
            return offer_id
        payload = {
            "offer_id": offer_id,
            "source": source,
            "status": "pending",
            "created_at": _dt_to_str(now),
            "expires_at": _dt_to_str(now + timedelta(hours=8)),
            "action": self._offer_action_text(source),
        }
        self._memory.upsert_fact(sender_id, "proactive_pending_offer_json", json.dumps(payload, ensure_ascii=False))
        return offer_id

    def _with_confirmation_offer(self, sender_id: str, source: str, suggestion: str, now: datetime) -> str:
        offer_id = self._remember_pending_offer(sender_id=sender_id, source=source, now=now)
        action = self._offer_action_text(source)
        body = self._sanitize_proactive_text(suggestion.strip())
        lines = [body, ""]
        lines.append(f"Proposta pronta: {action}.")
        lines.append(f"If you want to proceed write: confirm {offer_id}")
        return self._truncate_text("\n".join(lines).strip(), max_chars=900)

    def _as_cognitive_push(self, sender_id: str, source: str, suggestion: str) -> str:
        # Cognitive mode: proactive autonomous insights, no execution request footer.
        body = self._sanitize_proactive_text((suggestion or "").strip())
        profile = self._profile_hint(sender_id)
        next_step = {
            "task": "se vuoi preparo subito il dettaglio tecnico del task completato/failed.",
            "calendar": "se vuoi ti preparo subito agenda operativa in ordine di impatto.",
            "reminders": "se vuoi converto i reminder in top-3 azionabile today.",
            "mail": "se vuoi preparo bozze follow-up per le 3 mail piu critiche.",
            "news": "se vuoi trasformo le news AI in 2 mosse pratiche per il tuo setup.",
            "monitor": "se vuoi creo un piano tecnico di ottimizzazione immediato.",
            "free": "se vuoi espando queste idee in un mini-piano con priorita e tradeoff.",
        }.get(source, "se vuoi lo sviluppo in un piano operativo.")
        lines: list[str] = [body]
        if profile:
            lines.append("")
            lines.append(f"Focus: {profile}")
        lines.append("")
        lines.append(f"Next step: {next_step}")
        return self._truncate_text("\n".join(lines).strip(), max_chars=800)


    def _build_brain_recommendations(
        self,
        sender_id: str,
        focus_terms: list[str],
        calendar_text: str,
        reminders_text: str,
        unread_text: str,
        ai_news: list,
    ) -> list[str]:
        recs: list[str] = []

        facts = self._memory.get_facts(sender_id) if self._memory is not None else {}
        interests = (facts.get("interests_top") or "").strip()
        style = (facts.get("style_preference") or "").strip()

        rem_rows = [x.strip() for x in (reminders_text or "").splitlines() if x.strip()]
        cal_rows = [x.strip() for x in (calendar_text or "").splitlines() if x.strip()]
        mail_rows = [x.strip() for x in (unread_text or "").splitlines() if x.strip()]

        if rem_rows and cal_rows:
            recs.append("Unificare agenda+reminders in una sequenza operativa della giornata (con ordine e dipendenze).")
        if mail_rows:
            recs.append("Preparare una coda di follow-up mail con priorita e proposta di text per ciascuna.")
        if rem_rows:
            recs.append("Generare top-3 priorita reali con stima effort e ordine consigliato.")

        fset = {x.lower() for x in focus_terms}
        if {"homekit", "shortcut", "siri", "casa"} & fset:
            recs.append("Proporre 3 nuove automations casa ad alto impatto e bassa complessita.")
        if {"ollama", "modello", "latenza", "rag", "agenti"} & fset:
            recs.append("Proporre tuning tecnico del modello locale per ridurre latenza senza perdere qualita.")

        if interests:
            recs.append("Align today's priorities with your current interests.")
        if style and "dettagli" in style.lower():
            recs.append("Preparare una reply completa con alternative e tradeoff.")

        if ai_news:
            recs.append("Estrarre dalle news AI 2 opportunita pratiche applicabili subito al tuo setup Assistant.")

        if not recs:
            recs.append("Costruire una mini-priorita personalizzata combinando memory, segnali recenti e trend AI.")

        out: list[str] = []
        seen: set[str] = set()
        for r in recs:
            key = r.strip().lower()
            if key and key not in seen:
                seen.add(key)
                out.append(self._shorten_line(r.strip(), 130))
        return out

    @staticmethod
    def _shorten_line(text: str, max_len: int) -> str:
        t = " ".join((text or "").split()).strip()
        if len(t) <= max_len:
            return t
        return t[: max(3, max_len - 1)].rstrip() + "…"

    @staticmethod
    def _truncate_text(text: str, max_chars: int) -> str:
        t = (text or "").strip()
        if len(t) <= max_chars:
            return t
        return t[: max(3, max_chars - 1)].rstrip() + "…"

    def _sanitize_proactive_text(self, text: str) -> str:
        rows = []
        for raw in (text or "").splitlines():
            line = " ".join(raw.split()).strip()
            low = line.lower()
            if not line:
                rows.append("")
                continue
            # Remove internal/meta constraint lines from user-facing proactive pushes.
            if "never mention mac mini server" in low:
                continue
            if "I am taking your profile into account" in low:
                continue
            if low.startswith("constraint:") or low.startswith("style_preference:"):
                continue
            rows.append(self._shorten_line(line, 180))
        # Collapse repeated blank lines.
        compact: list[str] = []
        for r in rows:
            if r == "" and compact and compact[-1] == "":
                continue
            compact.append(r)
        return "\n".join(compact).strip()


    def _fetch_ai_world_news(self, policy: ProactivePolicy) -> list:
        queries = [
            policy.openai_news_query,
            "latest AI agent LLM open-source news today",
        ]
        out = []
        seen = set()
        for q in queries:
            ok, payload = self._web.search(q, max_results=5)
            if not (ok and isinstance(payload, list)):
                continue
            for x in payload:
                title = str(getattr(x, "title", "")).strip()
                url = str(getattr(x, "url", "")).strip()
                if not title or not url:
                    continue
                blob = (title + " " + url).lower()
                if not self._looks_ai_news(blob):
                    continue
                if url in seen:
                    continue
                seen.add(url)
                out.append(x)
                if len(out) >= 6:
                    return out
        return out

    @staticmethod
    def _looks_ai_news(blob: str) -> bool:
        keys = ["ai", "ia", "openai", "llm", "agent", "agente", "model", "modello", "inference", "reasoning", "gpt", "anthropic", "gemini", "mistral", "ollama"]
        bad = ["banca", "banche", "mutuo", "spread", "borsa", "finanza", "azioni"]
        if any(b in blob for b in bad) and not any(k in blob for k in keys):
            return False
        return any(k in blob for k in keys)

    def _infer_focus_terms(self, sender_id: str) -> list[str]:
        if self._memory is None:
            return []
        recent = self._memory.get_recent_messages(sender_id, limit=24)
        user_text = " ".join(text for role, text in recent if role == "user")
        if not user_text.strip():
            return []

        tokens = re.findall(r"[a-zA-Z0-9._-]{3,}", user_text.lower())
        stop = {
            "hi",
            "come",
            "stai",
            "today",
            "tomorrow",
            "dopo",
            "fai",
            "fare",
            "vorrei",
            "voglio",
            "quello",
            "questa",
            "questo",
            "assistant",
            "mac",
            "mini",
            "server",
            "sul",
            "della",
            "delle",
            "the",
            "of",
            "in",
            "is",
            "with",
            "for",
            "that",
            "not",
            "a",
            "an",
            "then",
            "only",
            "must",
            "need",
            "atlas",
            "progetto",
            "prioritario",
            "priorita",
            "priority",
            "focus",
        }
        cleaned = [t for t in tokens if t not in stop and not t.isdigit()]
        if not cleaned:
            return []
        counts = Counter(cleaned)
        ranked = [k for k, v in counts.most_common(8) if v >= 1]
        return ranked[:5]

    @staticmethod
    def _source_on_cooldown(last_at: str | None, cooldown_minutes: int, now: datetime) -> bool:
        last = _str_to_dt(last_at)
        if last is None:
            return False
        return now - last < timedelta(minutes=max(1, cooldown_minutes))

    @staticmethod
    def _mark_source_sent(state: ProactiveState, source: str, now: datetime) -> None:
        stamp = _dt_to_str(now)
        if source == "monitor":
            state.last_monitor_suggestion_at = stamp
        elif source == "calendar":
            state.last_calendar_suggestion_at = stamp
        elif source == "reminders":
            state.last_reminders_suggestion_at = stamp
        elif source == "mail":
            state.last_mail_suggestion_at = stamp
        elif source == "news":
            state.last_news_suggestion_at = stamp
        elif source == "task":
            state.last_task_suggestion_at = stamp
        elif source == "free":
            state.last_free_suggestion_at = stamp

    @staticmethod
    def _safe_text(value: str) -> str:
        out = (value or "").strip()
        if not out or out.startswith("ERROR:") or out.startswith("Blocked:"):
            return ""
        return out

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()

    @staticmethod
    def _first_lines(text: str, max_lines: int = 3) -> str:
        rows = [x.strip() for x in text.splitlines() if x.strip()]
        return "\n".join(rows[:max_lines]) if rows else "-"

    @staticmethod
    def _pick_important_mails(unread: str, keywords_csv: str) -> list[str]:
        rows = [x.strip() for x in unread.splitlines() if x.strip()]
        keys = [k.strip().lower() for k in keywords_csv.split(",") if k.strip()]
        if not keys:
            return rows[:3]
        important: list[str] = []
        for row in rows:
            low = row.lower()
            if any(k in low for k in keys):
                important.append(row)
        return important[:6]

    @staticmethod
    def _extract_load_1m(snapshot: str) -> float | None:
        import re

        m = re.search(r"Load avg:\s*\{?\s*([0-9]+(?:\.[0-9]+)?)", snapshot)
        if not m:
            return None
        try:
            return float(m.group(1))
        except ValueError:
            return None

    @staticmethod
    def _extract_disk_used_percent(snapshot: str) -> int | None:
        import re

        m = re.search(r"(\d+)%\s*/$", snapshot, flags=re.MULTILINE)
        if not m:
            return None
        try:
            return int(m.group(1))
        except ValueError:
            return None

    @staticmethod
    def _extract_mem_free_gb(snapshot: str) -> float | None:
        import re

        m = re.search(r"free=([0-9]+(?:\.[0-9]+)?)GB", snapshot)
        if not m:
            return None
        try:
            return float(m.group(1))
        except ValueError:
            return None
