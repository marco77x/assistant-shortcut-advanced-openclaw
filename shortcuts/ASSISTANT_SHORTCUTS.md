# Siri Shortcuts for Assistant Shortcut Advanced OpenClaw

## iCloud Shortcuts

- Assistant Advanced OpenClaw: https://www.icloud.com/shortcuts/c24eb15be7764c93ac168aeba81cf96d
- Assistant Loop OpenClaw: https://www.icloud.com/shortcuts/34296efabb434051812a4c215007ee4f

Local server on Mac mini, port 8787.

---

## 1. Assistant Advanced OpenClaw

| # | Action |
|---|--------|
| 1 | **Ask for Input** Text with "Tell me?" |
| 2 | **Set variable** Command to Asked for Input |
| 3 | **Run** Assistant Loop OpenClaw |

---

## 2. Assistant Loop OpenClaw

### Part 1 — Input handling

| # | Action | Note |
|---|--------|------|
| 1 | **Receive** App Store and 17 others | If there is no input: Continue |
| 2 | **If** Shortcut Input has any value | |
| 3 | → **Set variable** Command to Shortcut Input | From Assistant Advanced OpenClaw |
| 4 | **Otherwise** | No input from Start (called by itself) |
| 5 | → **Ask for Input** Text with "Go ahead" | |
| 6 | → **Set variable** Command to Asked for Input | |
| 7 | **End if** | |

### Part 2 — Main loop

| # | Action | Configuration |
|---|--------|---------------|
| 8 | **Repeat** 10 times | |
| 9 | → **Get Contents of URL** | URL: `http://<Mac IP>:8787/shortcut` |
| | | Method: POST |
| | | Headers: `Content-Type: application/json` |
| | | Body (Raw JSON): `{"sender_id":"shortcut_user","text":[Command]}` |
| 10 | → **Get Value** for `action` in URL Contents | |
| 11 | → **Set variable** ResponseAction to Dictionary Value | |
| 12 | → **If** ResponseAction is `shortcut_stop` | |
| 13 | → **Stop this shortcut** | |
| 14 | → **Otherwise** | |
| 15 | → **Get Value** for `text` in URL Contents | |
| 16 | → **Show** (Text) | Show ResponseAction or text |
| 17 | **End Repeat** | |

### Part 3 — "Do you need anything else?" menu

| # | Action | Configuration |
|---|--------|---------------|
| 18 | **Choose from Menu** | Title: "Do you need anything else?" |
| 19 | → **yes** | |
| 20 | → **Run** Assistant Loop OpenClaw | (calls itself) |
| 21 | → **Stop this shortcut** | |
| 22 | → **no** | |
| 23 | → **Stop this shortcut** | |
| 24 | **End Menu** | |
| 25 | **End if** | |

---

## Notes

- **Mac mini IP:** Replace `<Mac IP>` with your local IP (`ipconfig getifaddr en0`)
- **sender_id:** User identifier in the JSON POST body
- **shortcut_stop:** The server returns `"action":"shortcut_stop"` when it wants to end
- The loop repeats max 10 times before stopping automatically
- Duplicate requests within 8 seconds are ignored by the server
