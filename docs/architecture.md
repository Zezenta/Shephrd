# Architecture

How Shephrd is put together, for contributors. For setup and use, see the [docs index](README.md).

## The pieces

```text
 Herdr panes ──(socket, CLI)──▶ Shephrd ──(Unix socket)──▶ WhatsApp bridge ──▶ WhatsApp
 agent transcripts ──(read)───▶  (Python)  ◀──(webhook)───── (Node, Baileys)  ◀──
                                    │ ▲
                                    │ └──── long polling ─────── Telegram Bot API
                                    └────── REST + Gateway ───── Discord
```

- **Shephrd** (`shephrd_daemon.py`, `shephrd/`) is one asyncio process, run as the user service `shephrd.service`.
- **Herdr** runs the agents in terminal panes. Shephrd lists the agents and their state through Herdr's socket, reads screens, and types prompts and keys with the `herdr` CLI (`clients/herdr.py`).
- **The agents' transcripts** are the source of replies: JSONL files for Claude Code, Codex, Antigravity, Pi and Hermes, OpenCode's SQLite database (`parsers/history.py`). Agents without one are read from the screen when their turn ends (`parsers/terminal.py`).
- **The chat platform** is behind `clients/base.py:ChatClient`:
  - WhatsApp through the bridge in `bridge/` (Node, Baileys), a separate service, `shephrd-bridge.service`. Shephrd calls it over a Unix socket; it posts incoming messages to Shephrd's webhook socket.
  - Telegram by long polling (`clients/telegram.py`).
  - Discord over REST and the Gateway WebSocket (`clients/discord.py`).

Nothing listens on the network: the sockets live in a private folder (`~/.local/share/shephrd/run`, 0700), and Telegram and Discord are reached outward.

## The coordinator

`ShephrdCoordinator` (`coordinator.py`) is assembled from mixins, each owning one concern:

| Mixin | File | Job |
|---|---|---|
| `GroupSync` | `sync_groups.py` | Herdr agents → chats: creates, names and reconnects one chat per agent. |
| `HistorySync` | `sync_history.py` | Transcripts → chats: sends what is missing, never twice. |
| `TurnWatcher` | `turns.py` | Agent state: typing indicator, finished turns, prompts typed on the computer, dialogs on screen. |
| `InboundMessages` | `inbound.py` | Messages from the chat: commands, prompts, voice notes, images. |
| `DialogFlow` | `dialog_flow.py` | Sends dialogs to the chat and presses the answer. |
| `CommandHandlers` | `commands.py` | `/commands`, registered with `@command("name", "alias")`. |

The daemon (`shephrd_daemon.py`) runs a loop every `SHEPHRD_SYNC_INTERVAL` seconds: `sync_agents()` (chats for the agents Herdr lists), then `poll_agent_terminal_changes()` (state, turns, dialogs, replies). Incoming messages are handled as they arrive, in background tasks, with one lock per chat so prompts keep their order.

## An agent's chat

1. An agent appears in Herdr. Shephrd waits for its session id (`SHEPHRD_SESSION_WAIT`) so a reopened project gets its old chat back.
2. The agent is identified by a fingerprint: `<kind>:<session id>`, or `<kind>:<folder>:<tab>` while it has no session. If the registry knows it, its chat is reused; otherwise a chat is created and named after the folder, e.g. `📁 api · Tab 2 (Claude)`.
3. The mapping is stored in the registry (`~/.local/share/shephrd/registry.json`), written atomically, with the ids of every message already sent.

## A prompt from the phone

1. The platform delivers the message: the bridge posts it to the webhook (WhatsApp), or the client receives it (Telegram, Discord). Every client hands it over in the same shape: `{chatId, senderId, body, mediaType, mediaUrls, mime}`.
2. `accept_message` says at once whether Shephrd owns the chat, then processes it in the background.
3. The sender is checked against your ids. Anyone else is ignored.
4. A command runs; a voice note is transcribed (`transcription.py`); images wait for an album (`images.py`); an open dialog takes the message as its answer.
5. Anything else is typed into the agent with `herdr agent prompt`, and the chat shows the agent typing.

## A reply to the phone

1. `TurnWatcher` sees the agent's state change and its transcript grow.
2. `HistorySync` reads the recent transcript, skips every message id already sent, and formats the rest: Markdown → WhatsApp (`wa_format.py`), then → Telegram HTML or Discord Markdown (`chat_format.py`). Long replies are split without breaking code blocks.
3. Each send reports `SENT`, `NOT_SENT` (safe to retry) or `UNKNOWN` (may have arrived). Only `SENT` and `UNKNOWN` are recorded as done, so a message is never lost or doubled. Failed chats back off, doubling up to 5 minutes.

## Dialogs

Dialogs are read from the screen, the only place that has the options exactly as shown (`dialogs.py`). For Claude Code, the transcript adds what the screen cuts off: the full command, diff or plan, so a dialog is held back a few seconds until that context is written. Before an answer is pressed, the screen is read again and compared; if the dialog changed, nothing is pressed. Keys are sent one at a time, because keys sent together can be lost.

Real Claude Code screens are in `tests/fixtures/claude_dialogs/`. When Claude changes its dialogs, add the new screen there first.

## Extending

- **A new agent with a transcript**: add a parser to `_PARSERS` in `parsers/history.py`, and its files to `history_source_paths`.
- **A new platform**: implement `ChatClient` from `clients/base.py`, deliver incoming messages in the shape above, and register it in `clients/__init__.py`. Open an issue first.
- **A new command**: a method in `commands.py` with `@command(...)`; add it to `BARE_COMMANDS` in `constants.py` only if it takes no free-form arguments.

## Tests

`tests/` runs with no Herdr, WhatsApp or network: fake Telegram and Discord servers, recorded transcripts and screens.

```bash
.venv/bin/python -m unittest discover tests
.venv/bin/python -m pyflakes shephrd onboard.py shephrd_daemon.py
```
