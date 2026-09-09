# Shepherd: Herdr-to-WhatsApp Community Multi-Agent Coordinator

Shepherd connects live AI coding agents running inside **Herdr** terminal multiplexer panes on your computer directly to dedicated WhatsApp group chats nested inside a single WhatsApp **Community** named **Shepherd**.

## Architecture

1. **WhatsApp Community**: `Shepherd` (`120363000000000008@g.us`)
   - Every detected agent in Herdr gets its own dedicated group chat linked to the Community.
   - Example groups:
     - `📁 data-pipeline (Agy)`
     - `📁 research-lab (Codex)`
     - `📁 research-lab (Agy)`
     - `📁 budget-app (Codex)`
     - `📁 example-site (Codex)`
     - `📁 deception project (Agy)`

2. **Persistent Fingerprinting & Resumption**:
   - Agents are fingerprinted by their underlying persistent `Session ID` (or workspace path + tab ID).
   - If an agent is killed and resumed with history (e.g. `codex resume`, `hermes -c`), Shepherd recognizes the fingerprint and automatically reconnects to the **same original chat**.

3. **Bi-Directional Messaging**:
   - **Phone → Herdr**: Anything you type in a group routes directly to that agent's pane via `herdr agent prompt`.
   - **Herdr → Phone**:
     - Desktop prompts typed by you on your computer appear prefixed with `[PROMPT]`.
     - Agent questions and approval dialogs (`blocked` state) trigger an approval notification in WhatsApp.
     - Completed turns (`done` state) send the summary/output to WhatsApp.

## Services

- **Daemon**: `shepherd_daemon.py`
- **Systemd User Service**: `systemctl --user status shepherd.service`
- **Registry**: `shepherd_registry.json`
