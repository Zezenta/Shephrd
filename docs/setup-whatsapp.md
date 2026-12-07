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

When it prints `🐑 Done`, open an agent in Herdr inside a project folder. Its group appears within seconds, named after the Herdr workspace and the agent, e.g. `📁 api (Claude)`. Split panes and tabs get their own groups, e.g. `📁 api · Tab 2 (Claude)`. Rename the workspace and the group follows.

You are an admin of the community and of every group, like the bot, so you can change their photos, names and settings.

Your home folder is ignored on purpose: agents started there get no group, unless you give their Herdr workspace a name of your own. See `SHEPHRD_IGNORED_CWDS` in [Configuration](configuration.md).

## Already using Hermes Agent

If [Hermes Agent](https://github.com/NousResearch/hermes-agent) already has WhatsApp linked to a bot number, Shephrd can share that connection: no second device, no QR. Setup finds it and asks.

How it works: Shephrd's bridge comes from Hermes' and keeps everything Hermes uses. Setup sets Hermes' `platforms.whatsapp.extra.bridge_script` to Shephrd's `bridge/bridge.js` and restarts Hermes' gateway. Hermes then runs Shephrd's bridge with its own session: Hermes keeps its chats, and Shephrd gets the groups of its community.

- Hermes must be in `bot` mode, on a number that is not yours. In self-chat mode it runs on your own number, and Shephrd links its own device instead.
- Your number must be in Hermes' `platforms.whatsapp.allow_from`, or its bridge drops your messages before Shephrd sees them. Setup warns you. The same goes for `SHEPHRD_ALLOWED_SENDERS`.
- There is no `shephrd-bridge` service. Shephrd reaches the bridge on Hermes' port (`127.0.0.1:3100` or whatever `bridge_port` says), and the bridge reaches Shephrd on `127.0.0.1:3150`, with a token.
- After updating Hermes or Shephrd, run `./onboard.py` again: it restarts Hermes' gateway when the bridge changed.
- `./onboard.py --uninstall`, or choosing to link Shephrd's own device later, puts Hermes back on its own bridge.

Other agents with WhatsApp, such as OpenClaw, keep their connection inside their own process, so it cannot be shared. Link Shephrd as another device of the same bot number: WhatsApp allows up to four.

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
| Services | `shephrd-bridge.service` and `shephrd.service` (user units); only `shephrd.service` when sharing Hermes' WhatsApp |
