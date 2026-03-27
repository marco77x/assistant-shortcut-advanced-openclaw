# Assistant BOOT

## Purpose
Standard startup/recovery procedure for the Assistant service.
Run on each restart (Mac boot, launchd restart, post-crash recovery).

## Goal
Bring Assistant to full operational state without blocking the entire system if one module fails.

## BOOT Sequence (required order)

### 1) Base Health
- Verify local health endpoint.
- Verify iMessage channel state.
- Verify LLM availability.

Outcome:
- If health is down: stop bootstrap and report critical error.
- If health is up: continue.

### 2) Context Load
- Load global blueprints: AGENTS.md, USER.md, IDENTITY.md, TOOLS.md, HEARTBEAT.md.
- Load current proactive policy.
- Load last proactive cycle state.

Outcome:
- If a blueprint file is missing: warn but do not block startup.

### 3) Critical Integrations Check
- Local file operations (standard path read).
- Apple apps bridge (Mail/Notes/Reminders/Calendar).
- HomeKit via Shortcuts (alias/shortcut availability).
- Voice pipeline (STT/TTS), when enabled.
- Scheduler events (store readable).

Outcome:
- If one module fails: mark it degraded and continue.

### 4) Operational State Check
- Validate memory store, custom agents, skills, and event store.
- Confirm base paths are reachable.

Outcome:
- If data is corrupted/unreadable: fallback to safe mode + warning.

### 5) Non-Destructive Self-Check
- Run one safe read-only test:
  - Example: list a control path or run internal config check.
- Do not create/delete files during standard boot checks.

Outcome:
- If test fails: mark module as degraded.

### 6) Boot Report to Marco
- Send a brief iMessage report only when:
  - critical error;
  - one or more degraded modules;
  - first boot after major update.

Report format:
- "Assistant boot: OK/DEGRADED"
- "Failed modules: ..."
- "Recommended next step: ..."

## Fallback Rules
- Never block Assistant because of one non-critical error.
- Temporarily disable only the failing module.
- Keep conversation and healthy features available.

## Safety
- No destructive actions during BOOT.
- No sending to unauthorized contacts.
- No sensitive data exposure in boot report.

## Boot Performance
- Target full bootstrap: within 20 seconds.
- If over threshold: log warning `boot_slow`.

## Post-Boot Actions
- Start periodic heartbeat based on policy.
- Enable event scheduler.
- Enter state: READY.
