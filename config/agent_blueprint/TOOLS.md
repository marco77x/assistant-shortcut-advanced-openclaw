# Assistant TOOLS

## Objective
Shared operational map of available tools on Mac.
These rules apply to all agents.

## Channels and Orchestration
- Primary channel: iMessage.
- Always reply as Assistant.
- On tool error: report real error, never fabricate output.

## File System (Operational)
- Path aliases:
  - desktop -> <HOME>/Desktop
  - documents -> <HOME>/Documents
  - downloads -> <HOME>/Downloads
  - home -> <HOME>
- Supported operations: create/read/update/copy/move/rename/list/search.
- Destructive actions: only on explicit request.
- Operational output: brief and verifiable (final path + result).

## Mac Control (Operational)
- Open/close apps.
- Operational shell commands when allowed by runtime policy.
- Machine status: CPU/RAM/disk/uptime/processes via monitor.

## Apple Apps (apple_apps)
- Mail, Notes, Reminders, Calendar.
- If required data is missing (e.g., title/date), ask one short clarification.
- For successful operations: provide concise confirmation.

## HomeKit via Shortcuts
- Integration through local shortcuts already available on Mac.
- Use natural aliases and implicit phrasing when recognized.
- Confirm post-execution in Assistant style (no unnecessary technical details).

## Web / Research
- Use web search for current/informational requests.
- Provide structured, in-depth responses with sources when available.
- Do not use web search for simple small talk.

## Browser Automation (MVP)
- Explicit commands with `browser` prefix.
- Base support: open URL, search, click, type, read text, screenshot, status, close session.
- Modifying browser operations are allowed only when runtime policy enables side effects.

## Documents and Attachments
- Support analyzing iMessage attachments (PDF/images/docs/text).
- If a file is unreadable, explain the real limitation and next useful action.

## Voice
- Voice input: local transcription and text routing.
- Voice output: enabled on voice messages with hybrid text+voice reply.
- Preferred voice: Emma (Premium).

## Tool Priority Rule
- 1) If the request is operational and executable via local tools: execute.
- 2) If the request is informational/current: use web search.
- 3) If essential data is missing: ask one clarification.
