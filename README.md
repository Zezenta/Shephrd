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
│       ├── history.py        # Antigravity (Agy) & Codex transcript/rollout parser
│       └── terminal.py       # ANSI stripper, thought filter, prompt extractor & idle detector
├── tests/                    # Automated test suite
│   ├── __init__.py
│   ├── test_coordinator.py
│   ├── test_herdr_client.py
│   ├── test_parsers.py
│   ├── test_registry.py
│   └── test_utils.py
├── shepherd_daemon.py        # Entrypoint runner script for systemd
└── shepherd_registry.json    # Agent-to-Group persistent mappings
```

---

## ⚡ Features

1. **WhatsApp Community Integration**:
   - Automatically provisions and maps dedicated WhatsApp group chats inside the `Shepherd` Community (`120363000000000008@g.us`).
2. **Persistent Fingerprinting & Resumption**:
   - Recognizes agent sessions across restarts (`agy`, `codex resume`, `hermes`) and reconnects to the same existing chat.
   - Pre-seeds known messages to prevent history replay when restarting sessions.
3. **Bi-Directional Messaging**:
   - **Phone → Herdr**: Routes messages directly to agent panes via `herdr agent prompt`.
   - **Herdr → Phone**: Senders, responses, approval dialogs (`blocked`), and desktop prompts (`[PROMPT]`).
4. **Smart Markdown Chunker & Outbound Rate Limiter**:
   - Breaks long messages (>3800 chars) along paragraph and code fence boundaries without breaking syntax.
   - Sequential lock and rate limiter (minimum 350ms spacing + exponential backoff) to eliminate flood bans.
5. **Atomic Registry Persistence & Stale Pruning**:
   - Atomic temporary file swap (`.tmp` + `os.replace`) prevents JSON corruption upon unexpected reboots.
   - Automatic and on-demand cleanup of stale offline sessions (`/prune`).
6. **Proactive Bridge Heartbeat & Auto-Reconnect**:
   - Continuous background health monitoring of the WhatsApp Bridge with automatic webhook re-registration on recovery.
7. **WhatsApp Commands & Multi-Prefix Controls**:
   - Supports `/`, `-`, `!` prefixes and direct keyword commands.
   - `/stop`, `/quit`, `/exit` o `/cancel`: Interrumpe la acción actual del agente (`Ctrl+C`).
   - `/clear` o `/reset`: Limpia el estado de escritura y banderas en espera.
   - `/status`: Muestra el estado del agente, pane, modo, sesión, mensajes sincronizados y ruta.
   - `/mute` o `/unmute`: Silencia o reactiva las transmisiones automáticas del agente.
   - `/mode [compact|full]`: Configura modo compacto (solo respuesta final) o full (con ecos de prompt).
   - `/sh <comando>`: Ejecuta un comando en la terminal del workspace de forma no interactiva con timeout.
   - `/history [N]`: Muestra los últimos N mensajes de la sesión directamente en WhatsApp.
   - `/git` o `/diff`: Consulta el estado de git (`git status -s` o `git diff --stat`) en el workspace.
   - `/read <archivo>` o `/cat <archivo>`: Lee las primeras líneas de un archivo del workspace.
   - `/cwd`: Muestra la ruta de trabajo actual del agente.
   - `/prune [horas]`: Limpia del registro sesiones inactivas offline (por defecto > 72h).
   - `/metrics`: Muestra métricas de uptime, agentes conectados y mensajes despachados.
   - `/logs [N]`: Muestra las últimas N líneas del log del daemon `shepherd.service`.
   - `/keys <tecla>` o `/ctrl <letra>`: Envía teclas de control (`C-c`, `Enter`) al terminal.
   - `/list` o `/agents`: Lista todos los agentes activos en Herdr.
   - `/ping`: Verifica conectividad con el daemon.
   - `/help`: Muestra la guía de comandos.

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
