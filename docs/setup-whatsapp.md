# Setting up WhatsApp

On WhatsApp, Shephrd is **a second WhatsApp account** (the bot) linked to your computer as a device. The bot creates a community, and in it one group per agent, and adds you to each group. You talk to your agents from your own WhatsApp, as in any group.

## What you need

- Linux with systemd, Python 3.10+, git and [Herdr](https://herdr.dev).
- Node.js 20+ and npm, for the bridge that talks to WhatsApp.
- **A second WhatsApp number for the bot**: a cheap prepaid SIM, or WhatsApp Business with another number on a phone you have. It must not be your own number: WhatsApp does not deliver your own messages to you as incoming ones, so Shephrd could never read them.

> [!WARNING]
> The bridge uses an unofficial WhatsApp Web client. Automating WhatsApp is against its terms, and the bot number can be banned. Shephrd spaces its sends out to reduce the risk, but use a number you can afford to lose. Telegram and Discord use official bot APIs.

## Steps

1. Run the installer as your own user (not root):

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Zezenta/Shephrd/master/install.sh | bash
   ```

2. Choose `whatsapp` when asked where the chats should live.
3. Setup checks the requirements. If a row shows ❌, it stops and changes nothing; fix it and run it again.
4. **Community name**: up to 100 characters. The default is `Shephrd <hostname>`.
5. **Your number**, with the country code, e.g. `+1 555 123 4567`. This is *your* number, not the bot's: only messages from it are obeyed.
6. **Voice provider** (optional): one of `openai`, `groq`, `mistral`, `deepgram`, `elevenlabs`, `assemblyai`, `gemini`, and its key. Press Enter to skip; see [Voice notes](voice-notes.md).
7. **Allow `/sh`?** It runs shell commands from the chat. Answer no to turn it off.
8. Setup installs the Python and Node dependencies and Herdr's agent integrations.
9. **Link the bot.** A QR code appears in the terminal. On **the bot's phone**, open WhatsApp → *Linked devices* → *Link a device* and scan it.
10. Setup starts the bridge (`shephrd-bridge`), creates the community, finds your WhatsApp LID (an internal id WhatsApp also uses for you), and starts `shephrd`.

When it prints `🐑 Done`, open an agent in Herdr inside a project folder. Its group appears within seconds, named after the folder and the agent, e.g. `📁 api (Claude)`. Split panes and tabs get their own groups, e.g. `📁 api · Tab 2 (Claude)`.

Your home folder is ignored on purpose: agents started there get no group. See `SHEPHRD_IGNORED_CWDS` in [Configuration](configuration.md).

## Several machines

Several machines can share one bot number. Link each with its own QR, and give each **its own community**: setup refuses to take an existing community with the same name without asking. Never copy the WhatsApp session folder between machines.

## Re-linking

If you remove the linked device from the bot's phone, the bridge disconnects. Run `./onboard.py` again in `~/.local/share/shephrd/app`: every finished step is kept, and only a new QR is shown.

## Where things are

| | |
|---|---|
| Settings | `~/.config/herdr/shephrd.env` and `~/.config/herdr/shephrd-bridge.env` |
| WhatsApp session | `~/.local/share/shephrd/` (only your user can read it) |
| Sockets | `~/.local/share/shephrd/run/` |
| Services | `shephrd-bridge.service` and `shephrd.service` (user units) |
