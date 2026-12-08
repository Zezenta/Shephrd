# Changelog

All notable changes are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Setup
- WhatsApp: if Hermes Agent already has WhatsApp linked to a bot number, setup offers to share it. Hermes runs Shephrd's bridge, so no second device has to be linked. `--uninstall` puts Hermes back on its own bridge.

### Chats
- A dialog answered on the computer is marked in its chat with "Answered in Herdr", so it does not look like it still waits for a reply.
- Images with a caption sent to Claude sometimes stayed in its input box: the Enter came while it was still reading them. Shephrd now checks that the agent started, and presses Enter again if not.
- Renaming a workspace in Herdr renames its agents' chats (WhatsApp group, Telegram topic, Discord channel). WhatsApp needs the updated bridge: restart it.
- WhatsApp: you are made an admin of the community and of every agent's group, not only the bot, so you can change photos, names and settings yourself. Existing groups too, the next time Shephrd starts with the updated bridge.
- An agent started in an ignored folder (your home, by default) gets a chat when its workspace has a name of your own.

### Documentation
- A `docs/` folder: setup guides per platform, commands, dialogs, voice notes, configuration, troubleshooting and architecture.
- `AGENTS.md` with instructions for AI coding agents working on the repository.

## [0.1.0] - 2026-12-04

First public release.

Shephrd was called Shepherd during development. Old installs keep working: `SHEPHERD_*` variables are still read, and `./onboard.py` (or the installer) moves the old services, settings and data to the new names.

### Platforms
- WhatsApp: a community with one group per agent, through a bundled bridge (Baileys) over private Unix sockets.
- Telegram (beta): a group with one topic per agent, by long polling.
- Discord (beta): a private category with one channel per agent, over the Gateway.

### Agents
- Replies read from the agent's own transcript for Claude Code, Codex, Antigravity CLI, OpenCode, Pi and Hermes; other agents Herdr detects are read from the screen at the end of each turn.
- Prompts typed on the computer appear in the chat as `[PROMPT]`.
- Permission, question and plan dialogs arrive with numbered options and the full command, diff or plan, and are answered from the chat.

### Messages
- Voice notes transcribed by OpenAI, Groq, Mistral, Deepgram, ElevenLabs, AssemblyAI or Gemini, in order, or by a local Whisper model.
- Images and albums sent to the agent as one prompt.
- Markdown converted to each platform's formatting; tables as aligned blocks; long replies split without breaking code.
- Delivery that survives restarts and outages without losing or repeating messages.

### Setup and operation
- One-line installer and guided setup (`./onboard.py`), `--check` and `--uninstall`.
- Commands: `/stop`, `/status`, `/history`, `/git`, `/diff`, `/read`, `/sh`, `/keys`, `/mute`, `/list`… `SHEPHRD_DISABLED_COMMANDS` turns any of them off.
- Received media deleted after 7 days (`SHEPHRD_MEDIA_RETENTION_DAYS`); state kept in `~/.local/share/shephrd`.

[Unreleased]: https://github.com/Zezenta/Shephrd/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Zezenta/Shephrd/releases/tag/v0.1.0
