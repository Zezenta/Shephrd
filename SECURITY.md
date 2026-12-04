# Security

Shepherd lets a WhatsApp chat drive the AI coding agents on your computer. Whoever can send messages as you to its groups can make those agents (and `/sh`) run commands with your user's permissions. Read this before installing it.

## Who can give orders

- Only messages from **your number** (`SHEPHERD_USER_PHONE`), **your WhatsApp LID** (`SHEPHERD_USER_LID`) and the IDs in `SHEPHERD_ALLOWED_SENDERS` are acted upon. Everything else is ignored, and the bridge drops it before it reaches Shepherd (`WHATSAPP_ALLOWED_USERS`).
- Only groups Shepherd created for its agents are read. Other chats of the bot account are left alone.
- **Your phone is now a key to your computer.** Anyone who unlocks it, or takes over your WhatsApp account, can control your agents. Turn on WhatsApp's two-step verification and a screen lock.
- `/sh <command>` runs a shell command in the agent's workspace with a 20-second timeout. `/read` only opens files inside the workspace (symlinks resolved).
- An agent's permission dialogs reach the chat and you answer them there. Shepherd never answers one by itself, but it cannot protect you from approving something you did not read: the full command, diff or plan is sent with the dialog for that reason.

## What leaves your machine

| Data | Where it goes |
|---|---|
| Your prompts, agent replies, dialogs, `/sh` output, file contents you `/read` | WhatsApp, end-to-end encrypted. Meta sees metadata (who, when, group names). |
| Voice notes | The first configured speech provider that works (OpenAI, Groq, Mistral, Deepgram, ElevenLabs, AssemblyAI or Gemini), or nobody when only the local model is used (`SHEPHERD_STT_PROVIDERS=local`). |
| Images you send | Downloaded to this machine and given to the agent, which sends them to its own model provider like any other prompt. |

Group names include the project folder name. Shepherd sends no telemetry.

## On this machine

- The bridge and Shepherd talk over Unix sockets in `~/.local/share/shepherd/run`, a folder only your user can open (0700). Setup refuses to continue if another user could write to any folder above it.
- With TCP (the older setup), the webhook requires a random token stored in `~/.config/herdr/shepherd_webhook.token` (0600), and both services listen on `127.0.0.1` only.
- The configuration (`~/.config/herdr/shepherd.env`, API keys included), the registry (which holds recent prompts and replies), the log and the WhatsApp session are readable by your user only (0600/0700).
- Not protected: other programs running as your user, and root. They can read the WhatsApp session and act as Shepherd.

## WhatsApp itself

The bridge uses [Baileys](https://github.com/WhiskeySockets/Baileys), an unofficial WhatsApp Web client. Automating WhatsApp goes against its terms of service, and the bot account can be banned. **Use a separate number for the bot, never your main one.** Shepherd keeps sends slow and spaced out to reduce the risk, but it cannot remove it.

## Reporting a vulnerability

Please report it privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a public issue. You will get an answer within a few days, and credit in the fix if you want it.
