# Security

Shephrd lets a WhatsApp, Telegram or Discord chat drive the AI coding agents on your computer. Whoever can send messages as you to its chats can make those agents (and `/sh`) run commands with your user's permissions. Read this before installing it.

## Who can give orders

- Only messages from **your account** are acted upon: your number and LID on WhatsApp (`SHEPHRD_USER_PHONE`, `SHEPHRD_USER_LID`), your user id on Telegram or Discord (`SHEPHRD_TELEGRAM_USER_ID`, `SHEPHRD_DISCORD_USER_ID`), plus the ids in `SHEPHRD_ALLOWED_SENDERS`. Anyone else in a group, topic or channel is ignored. On WhatsApp the bridge drops other senders before they reach Shephrd (`WHATSAPP_ALLOWED_USERS`).
- Only the chats Shephrd created for its agents are read. Other chats of the bot are left alone.
- On Discord, setup creates a category that only you and the bot can see, and every agent channel copies its permissions. Do not give other people access to it: they could read your code and the agents' output, even though they cannot give orders.
- **Your phone is now a key to your computer.** Anyone who unlocks it, or takes over your WhatsApp, Telegram or Discord account, can control your agents. Turn on two-step verification and a screen lock.
- `/sh <command>` runs a shell command in the agent's workspace with a 20-second timeout. `/read` only opens files inside the workspace (symlinks resolved).
- An agent's permission dialogs reach the chat and you answer them there. Shephrd never answers one by itself, but it cannot protect you from approving something you did not read: the full command, diff or plan is sent with the dialog for that reason.

## What leaves your machine

| Data | Where it goes |
|---|---|
| Your prompts, agent replies, dialogs, `/sh` output, file contents you `/read` | Your chat platform. WhatsApp encrypts them end to end (Meta sees metadata: who, when, group names). **Telegram and Discord do not**: their servers can read everything, as with any bot. |
| Voice notes | The first configured speech provider that works (OpenAI, Groq, Mistral, Deepgram, ElevenLabs, AssemblyAI or Gemini), or nobody when only the local model is used (`SHEPHRD_STT_PROVIDERS=local`). |
| Images you send | Downloaded to this machine and given to the agent, which sends them to its own model provider like any other prompt. |

Group names include the project folder name. Shephrd sends no telemetry.

## On this machine

- The bridge and Shephrd talk over Unix sockets in `~/.local/share/shephrd/run`, a folder only your user can open (0700). Setup refuses to continue if another user could write to any folder above it.
- When WhatsApp is shared with Hermes Agent, Hermes runs the bridge on `127.0.0.1:<bridge_port>`, as it always does, without a token: other users of the machine could reach it. Share it only on a machine you do not share with other users.
- With TCP (the older setup, and when sharing Hermes' WhatsApp), the webhook requires a random token stored in `~/.config/herdr/shephrd_webhook.token` (0600), and both services listen on `127.0.0.1` only.
- The configuration (`~/.config/herdr/shephrd.env`, API keys and bot tokens included), the registry (which holds recent prompts and replies), the log, the WhatsApp session and the files received on Telegram or Discord (`~/.cache/shephrd/media`) are readable by your user only (0600/0700).
- Telegram and Discord need no open port: Shephrd connects out to them (long polling, the Discord Gateway).
- Not protected: other programs running as your user, and root. They can read the WhatsApp session and act as Shephrd.

## WhatsApp's terms

The bridge uses [Baileys](https://github.com/WhiskeySockets/Baileys), an unofficial WhatsApp Web client. Automating WhatsApp goes against its terms of service, and the bot account can be banned. **Use a separate number for the bot, never your main one.** Shephrd keeps sends slow and spaced out to reduce the risk, but it cannot remove it.

## Reporting a vulnerability

Please report it privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a public issue. You will get an answer within a few days, and credit in the fix if you want it.
