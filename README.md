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
│   ├── registry.py           # Atomic JSON registry persistence
│   ├── coordinator.py        # Core ShepherdCoordinator orchestration
│   ├── clients/
│   │   ├── __init__.py
│   │   ├── herdr.py          # Herdr UNIX socket & CLI async client
│   │   └── whatsapp.py       # WhatsApp Bridge async client (aiohttp pool)
│   └── parsers/
│       ├── __init__.py
│       ├── history.py        # Agy, Codex, Hermes & Claude Code transcript parsers
│       └── terminal.py       # ANSI stripper, thought filter, prompt extractor & idle detector
├── tests/                    # Automated test suite
│   ├── __init__.py
│   ├── test_coordinator.py
│   ├── test_herdr_client.py
│   ├── test_claude_history.py
│   ├── test_parsers.py
│   ├── test_registry.py
│   ├── test_regressions.py
│   ├── test_utils.py
│   └── test_whatsapp_client.py
├── shepherd_daemon.py        # Entrypoint runner script for systemd
└── shepherd_registry.json    # Agent-to-Group mappings (live state, git-ignored)
```

---

## ⚡ Features

1. **WhatsApp Community Integration**:
   - Automatically provisions and maps dedicated WhatsApp group chats inside the `Shepherd` Community.
   - Agents sharing one tab (split panes) get distinct groups, tagged with the pane (`· p4`).
2. **Persistent Fingerprinting & Resumption**:
   - Recognizes agent sessions across restarts (`agy`, `codex resume`, `hermes`, `claude`) and reconnects to the same existing chat.
   - Pre-seeds known messages to prevent history replay when restarting sessions.
3. **Bi-Directional Messaging**:
   - **Phone → Herdr**: Routes messages directly to agent panes via `herdr agent prompt`.
   - **Herdr → Phone**: Senders, responses, approval dialogs (`blocked`), and desktop prompts (`[PROMPT]`).
4. **Smart Markdown Chunker & Outbound Rate Limiter**:
   - Breaks long messages (>3800 chars) along paragraph and code fence boundaries without breaking syntax.
   - Sequential lock and rate limiter (minimum 350ms spacing + exponential backoff) to eliminate flood bans.
   - Only retries sends that surely did not reach the bridge, so a slow bridge never causes duplicates.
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
   - `/keys <tecla>` o `/ctrl <letra>`: Envía teclas de control (`C-c`, `Enter`) al terminal.
   - `/list` o `/agents`: Lista todos los agentes activos en Herdr.
   - `/ping`: Verifica conectividad con el daemon.
   - `/help`: Muestra la guía de comandos.

---

## ⚙️ Configuration

Personal identifiers live outside the repo, in `~/.config/herdr/shepherd.env` (path overridable with `SHEPHERD_ENV_FILE`). Real environment variables take precedence.

```bash
SHEPHERD_COMMUNITY_JID=1203...@g.us        # Shepherd community
SHEPHERD_USER_PHONE=593...@s.whatsapp.net  # your number (added to new groups)
SHEPHERD_USER_LID=659...@lid               # your LID
SHEPHERD_ALLOWED_SENDERS=                  # extra authorized senders, comma separated
SHEPHERD_IGNORED_CWDS=~                    # folders whose agents never get a group
```

**Security:** only messages whose sender matches `SHEPHERD_USER_PHONE`, `SHEPHERD_USER_LID` or `SHEPHERD_ALLOWED_SENDERS` are acted upon. This matters because `/sh` runs arbitrary shell commands in the workspace.

---

## 📡 HTTP Endpoints

El daemon expone en `http://127.0.0.1:3150`:
- `POST /webhook`: Receptor de eventos y mensajes entrantes desde WhatsApp Bridge.
- `GET /health`: Chequeo de salud (`{"status": "ok", "uptime_seconds": ..., "online_agents": ...}`).
- `GET /metrics` o `GET /status`: Métricas completas de runtime en formato JSON.

---

## 🧪 Testing

Run the automated test suite with:

```bash
python3 -m unittest discover tests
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
