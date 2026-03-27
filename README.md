# 🚀 Assistant Shortcut Advanced OpenClaw

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/marco77x/assistant-shortcut-advanced-openclaw/blob/main/LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/platform-macOS%20%2B%20iOS-black.svg)](#)
[![Edition](https://img.shields.io/badge/edition-advanced-7c3aed.svg)](#)
[![OpenClaw](https://img.shields.io/badge/integration-OpenClaw-purple.svg)](#openclaw-operations)
[![Ollama Ready](https://img.shields.io/badge/local-ollama-6ecf5c.svg)](https://ollama.com)

Advanced local assistant backend for Apple Shortcuts.

## Choose Your Edition

- Core: https://github.com/marco77x/assistant-shortcuts-core
- Advanced OpenClaw (this repository): full stack with OpenClaw + optional local/API LLM modes

Use Core for a minimal setup. Use Advanced when you need richer operations, automations, and tool integrations.

This stack extends the core server with:

- Apple app operations (Mail, Reminders, Calendar, Notes)
- Apple productivity apps (Pages, Numbers, Keynote)
- OpenClaw forwarding for advanced operations
- Flexible model selection (local Ollama / OpenAI-compatible / OpenAI API)
- Optional web research via Perplexity API

## Architecture

```text
Assistant Start/Loop (iPhone/iPad)
          -> POST /shortcut (Mac mini :8787)
          -> intent routing + assistant orchestration
          -> Apple integrations / OpenClaw forwarding / LLM response
          -> JSON response (action + text/reply)
```

## Features

- `POST /shortcut` endpoint for Siri Shortcuts
- `POST /chat` endpoint for conversational requests
- Apple integrations via AppleScript:
  - Reminders
  - Calendar
  - Notes
  - Mail drafts + unread listing
  - Pages / Numbers / Keynote helpers
- Optional OpenClaw operation forwarding
- Optional local model execution via Ollama-compatible endpoint

## Prerequisites

- macOS (Mac mini recommended)
- Python 3.11+
- iPhone/iPad with Apple Shortcuts
- Optional:
  - [Ollama](https://ollama.com) for local models
  - OpenClaw CLI for operation forwarding

## Model Setup (Flexible)

You can choose one of these modes in `.env`:

1. `LLM_BACKEND=local_openai_compatible`
- Use Ollama / LM Studio / any OpenAI-compatible local endpoint
- Example: `LOCAL_OPENAI_BASE_URL=http://127.0.0.1:11434/v1`

2. `LLM_BACKEND=openai`
- Use OpenAI API directly
- Set `OPENAI_API_KEY`

`LLM_MODEL` is free to choose (example local model):

```env
LLM_MODEL=qwen3.5:14b
```

You can keep two ready-to-use presets:

- `.env.ollama.example` (local model mode)
- `.env.openai.example` (OpenAI API mode)

## Quick Start

```bash
git clone https://github.com/marco77x/assistant-shortcut-advanced-openclaw.git
cd assistant-shortcut-advanced-openclaw
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
python -m agente_server.main
```

Health check:

```bash
curl http://127.0.0.1:8787/health
```

Shortcut endpoint test:

```bash
curl -X POST http://127.0.0.1:8787/shortcut \
  -H 'content-type: application/json' \
  -d '{"sender_id":"shortcut_user","text":"turn off the light in studio"}'
```

## Shortcut Links

- Assistant Advanced OpenClaw: [iCloud link](https://www.icloud.com/shortcuts/c24eb15be7764c93ac168aeba81cf96d)
- Assistant Loop OpenClaw: [iCloud link](https://www.icloud.com/shortcuts/34296efabb434051812a4c215007ee4f)

Reference setup doc:

- `shortcuts/ASSISTANT_SHORTCUTS.md`

## OpenClaw Operations

Set in `.env`:

```env
OPENCLAW_BIN=/opt/homebrew/bin/openclaw
```

When routing decides an operation should run via OpenClaw, the server forwards it and returns the result back to the shortcut response.

HomeKit confirmation text can also be generated via OpenClaw main model:

```env
HOMEKIT_REPLY_MODE=openclaw
```

## Apple Apps Operations

The integration layer supports commands for:

- Mail
- Reminders
- Calendar events
- Notes / memo
- Pages / Numbers / Keynote

For safety, write actions are gated by:

```env
ALLOW_APPLE_SIDE_EFFECTS=false
```

Set to `true` only when you want real side effects.

## Search Provider Options

Default local web research:

```env
SEARCH_PROVIDER=local_web
```

Perplexity-backed research:

```env
SEARCH_PROVIDER=perplexity
PERPLEXITY_API_KEY=YOUR_PERPLEXITY_KEY
PERPLEXITY_MODEL=sonar
```

## Project Structure

```text
assistant-shortcut-advanced-openclaw/
├── .env.example
├── .gitignore
├── README.md
├── pyproject.toml
├── requirements.txt
├── scripts/
│   ├── run_server.sh
│   └── install_launchd.sh
├── shortcuts/
│   └── ASSISTANT_SHORTCUTS.md
├── src/agente_server/
│   ├── main.py
│   ├── orchestrator.py
│   ├── agents/
│   ├── channels/
│   ├── integrations/
│   ├── llm/
│   └── persistence/
└── tests/
```

## Security

⚠️ Never commit secrets or local runtime state.

- Keep `.env` local
- Keep `data/*.json` and db files out of git
- Do not commit personal sender IDs / contacts

## License

MIT — use it, modify it, share it.
