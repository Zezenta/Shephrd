# Shepherd: Herdr-to-WhatsApp Community Multi-Agent Coordinator

Shepherd connects live AI coding agents running inside **Herdr** terminal multiplexer panes directly to dedicated WhatsApp group chats nested inside a single WhatsApp **Community** named **Shepherd**.

---

## 🏛️ Architecture & Project Structure

```text
herdr-whatsapp/
├── shepherd/
│   ├── __init__.py           # Package root
│   ├── config.py             # Centralized config (JIDs, endpoints, timeouts, env vars)
│   ├── utils.py              # SHA-256 deduplication hashing & smart markdown chunking
│   ├── wa_format.py          # Markdown from agents to WhatsApp formatting
│   ├── images.py             # Incoming images and their grouping
│   ├── transcription.py      # Voice notes: OpenAI, Groq, Mistral, Deepgram, ElevenLabs, AssemblyAI, Gemini, local
│   ├── transcribe_worker.py  # Local faster-whisper process
│   ├── registry.py           # Atomic JSON registry persistence
│   ├── coordinator.py        # ShepherdCoordinator: brings the parts below together
│   ├── constants.py          # Timings and command sets
│   ├── sync_groups.py        # Herdr agents to WhatsApp groups
│   ├── sync_history.py       # Transcript to group, without repeats
│   ├── inbound.py            # Messages, voice notes and images from WhatsApp
│   ├── dialog_flow.py        # Permission, question and plan dialogs
│   ├── turns.py              # Agent state: typing, finished turns, desktop prompts
│   ├── commands.py           # WhatsApp command handlers (`@command(...)`)
│   ├── dialogs.py            # Agent dialogs (permissions, questions, plans) and their answers
│   ├── clients/
│   │   ├── __init__.py
│   │   ├── herdr.py          # Herdr UNIX socket & CLI async client
│   │   └── whatsapp.py       # WhatsApp Bridge async client (aiohttp pool)
│   └── parsers/
│       ├── __init__.py
│       ├── history.py        # Agy, Codex, Hermes, Claude Code, OpenCode & Pi transcript parsers
│       └── terminal.py       # ANSI stripper, thought filter, prompt extractor & idle detector
├── tests/                    # Automated test suite
│   ├── __init__.py
│   ├── fixtures/claude_dialogs/  # Real Claude Code dialog screens
│   ├── test_coordinator.py
│   ├── test_dialogs.py
│   ├── test_herdr_client.py
│   ├── test_claude_history.py
│   ├── test_images.py
│   ├── test_parsers.py
│   ├── test_registry.py
│   ├── test_regressions.py
│   ├── test_reliability.py
│   ├── test_transcription.py
│   ├── test_utils.py
│   └── test_whatsapp_client.py
├── requirements.txt
├── bridge/                   # WhatsApp bridge (from Hermes Agent, MIT) with Shepherd's endpoints
├── onboard.py                # Guided setup for a new machine
├── shepherd_daemon.py        # Entrypoint runner script for systemd
└── shepherd_registry.json    # Agent-to-Group mappings (live state, git-ignored)
```

---

## ⚡ Features

1. **WhatsApp Community Integration**:
   - Automatically provisions and maps dedicated WhatsApp group chats inside the `Shepherd` Community.
   - Agents sharing one tab (split panes) get distinct groups, tagged with the pane (`· p4`).
2. **Persistent Fingerprinting & Resumption**:
   - Recognizes agent sessions across restarts and reconnects to the same existing chat.
   - Works with every agent Herdr detects. Replies come from the session log for Claude Code, Codex, Agy (Antigravity CLI), Hermes, OpenCode and Pi. Other agents (Gemini, Copilot, Cursor, Kimi, Qwen, Grok, Amp...) are read from their screen when Herdr reports the turn finished, which is best effort.
   - Waits for a starting agent to report its session, so reopening a workspace never creates a second group.
   - Pre-seeds known messages to prevent history replay when restarting sessions.
3. **Bi-Directional Messaging**:
   - **Phone → Herdr**: Routes messages directly to agent panes via `herdr agent prompt`.
   - **Herdr → Phone**: Senders, responses, approval dialogs (`blocked`), and desktop prompts (`[PROMPT]`).
4. **Smart Markdown Chunker & Outbound Rate Limiter**:
   - Agent replies are converted from Markdown to WhatsApp formatting (`**bold**` → `*bold*`, headings, links, tables as aligned blocks); code is left untouched.
   - Breaks long messages (>3800 chars) along paragraph and code fence boundaries without breaking syntax.
   - Sequential lock and rate limiter (minimum 350ms spacing + exponential backoff) to eliminate flood bans.
   - Only retries sends that surely did not reach the bridge, so a slow bridge never causes duplicates.
   - A long message that fails halfway resumes at the failed chunk; failed deliveries back off (15s to 5 min) and keep their order.
   - After an outage, the backlog since the last delivered message is sent (within the last 200 messages).
5. **Atomic Registry Persistence & Stale Pruning**:
   - Atomic temporary file swap (`.tmp` + `os.replace`) prevents JSON corruption upon unexpected reboots.
   - Automatic and on-demand cleanup of stale offline sessions (`/prune`).
6. **Proactive Bridge Heartbeat & Auto-Reconnect**:
   - Continuous background health monitoring of the WhatsApp Bridge with automatic webhook re-registration on recovery.
7. **WhatsApp Commands & Multi-Prefix Controls**:
   - Supports `/`, `-`, `!` prefixes. Without a prefix, only a one-word message (`status`, `git`, `clear`) or `history N` / `logs N` counts as a command; anything else is a prompt for the agent.
   - `//comando` envía `/comando` al agente sin que Shepherd lo intercepte (ej. `//clear` para el `/clear` de Claude). Los comandos que Shepherd no conoce (`/compact`, `/model`) también llegan al agente.
   - `/stop`, `/quit`, `/exit` o `/cancel`: Interrumpe la acción actual del agente (`Ctrl+C`).
   - `/clear` o `/reset`: Limpia el estado de escritura y banderas en espera.
   - `/status`: Muestra el estado del agente, pane, modo, sesión, mensajes sincronizados y ruta.
   - `/mute` o `/unmute`: Silencia o reactiva las transmisiones automáticas del agente.
   - `/mode [compact|full]`: Configura modo compacto (solo respuesta final) o full (con ecos de prompt).
   - `/sh <comando>`: Ejecuta un comando en la terminal del workspace de forma no interactiva con timeout.
   - `/history [N]`: Muestra los últimos N mensajes de la sesión directamente en WhatsApp.
   - `/git` o `/diff`: Consulta el estado de git (`git status -s` o `git diff --stat`) en el workspace.
   - `/read <archivo>` o `/cat <archivo>`: Lee las primeras líneas de un archivo del workspace (solo dentro del workspace).
   - `/cwd`: Muestra la ruta de trabajo actual del agente.
   - `/prune [horas]`: Limpia del registro sesiones inactivas offline (por defecto > 72h).
   - `/metrics`: Muestra métricas de uptime, agentes conectados y mensajes despachados.
   - `/logs [N]`: Muestra las últimas N líneas del log del daemon `shepherd.service`.
   - `/keys <tecla> [tecla...]` o `/ctrl <letra>`: Envía teclas de control (`C-c`, `Enter`) al terminal.
   - `/list` o `/agents`: Lista todos los agentes activos en Herdr.
   - `/ping`: Verifica conectividad con el daemon.
   - `/help`: Muestra la guía de comandos.

8. **Voice notes**:
   - A WhatsApp voice note is transcribed, echoed in the group (`🎙️`) and sent to the agent as a prompt. It is never run as a Shepherd command.
   - Every provider with a key is tried in this order: OpenAI (`whisper-1`), Groq (`whisper-large-v3-turbo`), Mistral (`voxtral-mini-latest`), Deepgram (`nova-3`), ElevenLabs (`scribe_v2`), AssemblyAI (the account's default model) and Gemini (`gemini-2.5-flash`). If one fails in any way (network, quota, timeout), the next one is tried, and finally the audio is transcribed locally with `faster-whisper`, using models already downloaded: `large-v3-turbo`, then `small`.
   - `SHEPHERD_STT_PROVIDERS` changes the order or limits the list, e.g. `groq,local`. Leaving `local` out means the audio never stays on this machine if the providers fail. `SHEPHERD_STT_<PROVIDER>_MODEL` changes a provider's model.
   - The echo in the group says which engine transcribed it.
9. **Dialogs (permissions, questions, plans)**:
   - Every choice dialog an agent shows reaches the group with its options numbered: tool permissions (Bash, edits, new files, MCP...), Claude's questions (single and multiple choice, several questions in a row, previews, the review screen), plan approval and the trust-folder prompt.
   - The full command, diff, new file or plan comes from Claude's transcript and plan file, since the screen cuts them off. A dialog that follows another one without the agent leaving "blocked" is sent too, and so is a plan approval Herdr reports as idle.
   - Reply with the number (`2`), several numbers in a multiple choice (`1 3`, `1 4 <text>` for the typed option), `N <text>` to add instructions to a permission, or just text: it answers "Type something", becomes the change requested to a plan, or rejects a permission with that instruction. `sí` / `no` and voice notes work too.
   - Before pressing anything Shepherd checks that the dialog on screen is still the one answered; if it changed, the new one is sent and nothing is pressed. Keys go one at a time, and a dialog that did not react is reported.
   - Dialogs Shepherd does not recognize are sent as they look on screen; a reply is typed into the agent, and `/keys` sends keys (`/keys esc`, `/keys down`, `/keys enter`).
10. **Images**:
   - Send one or several images: Shepherd waits until 5 quiet seconds pass (`SHEPHERD_IMAGE_WAIT`) and submits them as one prompt, together with captions and any text or voice note sent meanwhile.
   - Claude Code, Codex and Agy receive them as native attachments, as if pasted in Herdr. Other agents receive the file paths.
   - `/stop` and `/clear` discard images still waiting. JPG, PNG, WebP and GIF are supported, also when sent as a document.

---

## 🚀 Setup on a new machine

```bash
./onboard.py --check   # only reports what is missing
./onboard.py           # interactive; run it in a real terminal (it shows a QR)
```

It asks for the community name, your number and (optionally) an OpenAI key, links WhatsApp, creates the community, and installs `shepherd-bridge.service` and `shepherd.service`. Hermes is not needed. Both services talk over Unix sockets in `~/.local/share/shepherd/run` (0700), so other users of the machine can neither connect nor impersonate them. It can be run again safely, and refuses to touch services it did not create.

Several machines can share one WhatsApp bot account: link each with its own QR and give each its own community. Never copy the WhatsApp session between machines, and use a bot number different from yours.

---

## ⚙️ Configuration

Personal identifiers live outside the repo, in `~/.config/herdr/shepherd.env` (path overridable with `SHEPHERD_ENV_FILE`). Real environment variables take precedence.

```bash
SHEPHERD_COMMUNITY_JID=1203...@g.us        # Shepherd community
SHEPHERD_USER_PHONE=593...@s.whatsapp.net  # your number (added to new groups)
SHEPHERD_USER_LID=659...@lid               # your LID
SHEPHERD_ALLOWED_SENDERS=                  # extra authorized senders, comma separated
SHEPHERD_IGNORED_CWDS=~                    # folders whose agents never get a group
SHEPHERD_OPENAI_API_KEY=                   # voice notes via OpenAI (falls back to OPENAI_API_KEY)
SHEPHERD_GROQ_API_KEY=                     # or GROQ_API_KEY
SHEPHERD_MISTRAL_API_KEY=                  # or MISTRAL_API_KEY
SHEPHERD_DEEPGRAM_API_KEY=                 # or DEEPGRAM_API_KEY
SHEPHERD_ELEVENLABS_API_KEY=               # or ELEVENLABS_API_KEY
SHEPHERD_ASSEMBLYAI_API_KEY=               # or ASSEMBLYAI_API_KEY
SHEPHERD_GEMINI_API_KEY=                   # or GEMINI_API_KEY / GOOGLE_API_KEY
SHEPHERD_STT_PROVIDERS=                    # order, e.g. groq,openai,local (default: all with a key, then local)
SHEPHERD_STT_GROQ_MODEL=                   # per provider: SHEPHERD_STT_<PROVIDER>_MODEL
SHEPHERD_STT_TIMEOUT=60                    # seconds per provider
SHEPHERD_SESSION_WAIT=20                   # seconds to wait for an agent's session before creating its group
SHEPHERD_IMAGE_WAIT=5                      # quiet seconds before sending images
SHEPHERD_STT_LANGUAGE=                     # e.g. es; empty detects the language
SHEPHERD_STT_LOCAL_MODELS=large-v3-turbo,small
SHEPHERD_STT_PROMPT=commit, push, ...      # vocabulary hint for technical words
WHATSAPP_BRIDGE_URL=http://127.0.0.1:3100   # or unix:/path/bridge.sock
SHEPHERD_WEBHOOK_SOCKET=                   # Unix socket instead of port 3150 (folder must be 0700)
SHEPHERD_WEBHOOK_TOKEN=                    # optional; generated automatically if unset
```

**Security:** only messages whose sender matches `SHEPHERD_USER_PHONE`, `SHEPHERD_USER_LID` or `SHEPHERD_ALLOWED_SENDERS` are acted upon. This matters because `/sh` runs arbitrary shell commands in the workspace.

`POST /webhook` also requires a secret token (`?token=...`). It is generated on first start in `~/.config/herdr/shepherd_webhook.token` (mode 0600), and Shepherd includes it in the URL it registers with the bridge, so nothing has to be configured.

---

## 📡 HTTP Endpoints

El daemon expone en `http://127.0.0.1:3150`:
- `POST /webhook`: Receptor de mensajes entrantes desde WhatsApp Bridge (requiere token). Responde de inmediato y procesa en segundo plano.
- `GET /health`: Chequeo de salud (`{"status": "ok", "uptime_seconds": ..., "online_agents": ...}`).
- `GET /metrics` o `GET /status`: Métricas completas de runtime en formato JSON.

---

## 🧪 Testing

Run the automated test suite with:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover tests
```

---

## 🔧 Service Management

The daemon runs continuously as a user systemd service:

```bash
# Check service status
systemctl --user status shepherd.service

# Restart service
systemctl --user restart shepherd.service

# View live logs
journalctl --user -u shepherd.service -f
```
