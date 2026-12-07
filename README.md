<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo/shephrd-mark-dark.svg">
  <img src="assets/logo/shephrd-mark.svg" alt="" width="72">
</picture>

# Shephrd

**Run your AI coding agents from WhatsApp, Telegram or Discord.**

[![CI](https://github.com/Zezenta/Shephrd/actions/workflows/ci.yml/badge.svg)](https://github.com/Zezenta/Shephrd/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)

Shephrd gives every agent running in [Herdr](https://herdr.dev) its own chat (a WhatsApp group, a Telegram topic or a Discord channel): Claude Code, Codex, OpenCode, Gemini and the rest. You see what they answer, send them prompts, voice notes and screenshots, and approve their permissions from your phone. You keep working while away from the computer, and the conversation stays in sync with the terminal, both ways.

```text
📁 api · backend (Claude)
──────────────────────────────────────────────
You        🎙️ "add rate limiting to the login endpoint and run the tests"
Shephrd   🎙️ groq
           add rate limiting to the login endpoint and run the tests
Claude     I'll add a sliding-window limiter to `POST /login`…
Shephrd   🔐 [Permission]
           Bash command
           npm test -- auth
           *1.* Yes
           *2.* Yes, and don't ask again for npm test commands
           *3.* No
           _Reply with the number. To add instructions: `3 <text>`._
You        1
Shephrd   ✅ Answered: Yes
Claude     *Done.* Login allows 5 attempts per minute per IP; 42 tests pass.
```

**Documentation:** setup guides for [WhatsApp](docs/setup-whatsapp.md), [Telegram](docs/setup-telegram.md) and [Discord](docs/setup-discord.md), [commands](docs/commands.md), [configuration](docs/configuration.md), [troubleshooting](docs/troubleshooting.md) and more in [docs/](docs/README.md).

## Features

- **WhatsApp, Telegram or Discord**: a community with one group per agent, a group with one topic per agent, or a server with one channel per agent.
- **One chat per agent**, created when the agent starts. It is reconnected when you reopen the project; split panes and tabs get separate chats.
- **Both ways**: replies reach your phone, and what you type on the computer appears in the chat as `[PROMPT]`.
- **Permissions, questions and plans** arrive with numbered options and the full command, diff or plan. Answer with `2`, `1 3`, `3 <instructions>`, plain text or a voice note.
- **Voice notes** are transcribed and sent as prompts, by OpenAI, Groq, Mistral, Deepgram, ElevenLabs, AssemblyAI, Gemini, or a local Whisper model with no key at all.
- **Images**: send screenshots and the agent receives them as attachments.
- **Readable on a phone**: Markdown becomes each platform's formatting, tables become aligned blocks, and long replies are split without breaking code.
- **Commands** for when you need the terminal: `/stop`, `/status`, `/git`, `/diff`, `/read`, `/sh`, `/keys`, `/history`…
- **Reliable delivery**: nothing is lost or repeated across restarts, network cuts or a slow WhatsApp; sends are spaced out to avoid bans.
- **Private by design**: only your account can give orders, the services talk over private Unix sockets, and nothing is sent anywhere but your chat platform and the speech provider you choose. See [SECURITY.md](SECURITY.md).

## Supported agents

| Agent | Replies | Desktop prompts | Dialogs | Images |
|---|---|---|---|---|
| Claude Code | ✅ from its transcript | ✅ | ✅ numbered, with the full command, diff or plan | ✅ attached |
| Codex | ✅ from its transcript | ✅ | numbered when recognized, otherwise as on screen | ✅ attached |
| Antigravity CLI (`agy`) | ✅ from its transcript | ✅ | numbered when recognized, otherwise as on screen | ✅ attached |
| OpenCode | ✅ from its database | ✅ | numbered when recognized, otherwise as on screen | file paths |
| Pi, Hermes | ✅ from their transcripts | ✅ | numbered when recognized, otherwise as on screen | file paths |
| Gemini, Copilot, Cursor, Amp, Kimi, Qwen, Grok… | ⚠️ read from the screen at the end of each turn | ✅ | numbered when recognized, otherwise as on screen | file paths |

Every agent Herdr detects works. Reading from the screen is best effort, and so are dialogs of agents other than Claude Code: when Shephrd does not recognize one, it sends the screen and types your reply, and `/keys` presses keys.

## Platforms

| | WhatsApp | Telegram | Discord |
|---|---|---|---|
| One agent is | a group in a community | a topic in a group | a channel in a private category |
| The bot is | a second WhatsApp number | a bot from @BotFather | a bot application |
| Needs | Node.js 20+ (the bridge) | nothing else | nothing else |
| Official API | no: the bot number can be banned | yes | yes |
| End-to-end encrypted | yes | no | no |
| Status | stable | beta | beta |

Telegram and Discord are new: they pass the test suite against fake servers of both APIs but have seen little real use yet. [Open an issue](https://github.com/Zezenta/Shephrd/issues) if something does not work.

## Install

You need Linux with systemd, Python 3.10+, git and [Herdr](https://herdr.dev). For WhatsApp, also Node.js 20+ and **a second WhatsApp number for the bot** (a cheap prepaid SIM or a WhatsApp Business number on another phone): your own number stays yours, and the bot adds you to its groups.

```bash
curl -fsSL https://raw.githubusercontent.com/Zezenta/Shephrd/master/install.sh | bash
```

The installer downloads Shephrd to `~/.local/share/shephrd/app` and starts the guided setup. It asks which platform to use, installs the dependencies and Herdr's agent integrations, asks for an optional speech provider key, and then:

- **WhatsApp**: asks for a community name and your number, shows a QR code to scan with **the bot's** WhatsApp (*Linked devices → Link a device*), creates the community and starts `shephrd-bridge` and `shephrd`. If [Hermes Agent](https://github.com/NousResearch/hermes-agent) already has WhatsApp linked to a bot number, it offers to share that connection instead: no QR ([details](docs/setup-whatsapp.md#already-using-hermes-agent)).
- **Telegram**: asks for the token of a bot made with [@BotFather](https://t.me/BotFather). You create a group, turn on *Topics*, make the bot an admin allowed to manage topics and send `/shephrd` there; that message tells Shephrd the group and who you are.
- **Discord**: asks for a bot token (create an application in the [Developer Portal](https://discord.com/developers/applications) and turn on *Message Content Intent*), gives you the link to add the bot to your server, and creates a private category only you and the bot can see.

Then open an agent in Herdr inside a project folder. Its chat appears within seconds. Your home folder is ignored on purpose (`SHEPHRD_IGNORED_CWDS`), unless you name the agent's workspace in Herdr. Each chat is named after its workspace, and follows it when you rename it.

It installs the latest release. Run the same command again to update; setup keeps every step already done. To remove Shephrd, run `./onboard.py --uninstall` in `~/.local/share/shephrd/app`: it stops the services and, if you confirm, deletes the settings and data.

<details>
<summary>Manual install</summary>

```bash
git clone https://github.com/Zezenta/Shephrd.git
cd Shephrd
./onboard.py --check   # reports what is missing, changes nothing
./onboard.py           # interactive: run it in a real terminal
./onboard.py --platform telegram   # or whatsapp, discord
```

</details>

<details>
<summary>On a server</summary>

Install Shephrd on the server where Herdr runs, over a normal SSH session. Setup enables *linger* so the services keep running after you log out; if it cannot, it prints the `sudo loginctl enable-linger` command to run.

Several machines can share one WhatsApp bot number: link each with its own QR and give each its own community. Never copy the WhatsApp session between machines. On Telegram, each machine needs its own bot.

</details>

## Using it

Anything you write in an agent's chat is sent to the agent as a prompt. Commands start with `/` (or `-` or `!`). A one-word message such as `status` or `stop` is also a command; anything longer is a prompt.

| Command | What it does |
|---|---|
| `/stop` | Interrupt the agent (Ctrl+C) |
| `/status` | Agent state, pane, session and folder |
| `/history [N]` | The last N messages of the session |
| `/git`, `/diff` | `git status` or `git diff --stat` of the workspace |
| `/read <file>` | The first lines of a file in the workspace |
| `/sh <command>` | Run a shell command in the workspace (20 s timeout) |
| `/keys <key>…`, `/ctrl <letter>` | Send keys to the terminal: `/keys esc`, `/keys down enter`, `/ctrl c` |
| `/mute`, `/unmute` | Pause or resume the agent's messages in this group |
| `/mode compact\|full` | Final answers only, or also echo desktop prompts |
| `/list` | Every agent in Herdr |
| `/clear` | Reset the typing indicator and waiting state |
| `/prune [hours]` | Forget agents offline for longer than that |
| `/metrics`, `/logs [N]`, `/ping`, `/help` | Daemon status and help |
| `//command` | Send `/command` to the agent itself, e.g. `//compact` |

Slash commands Shephrd does not know (`/model`, `/compact`) go to the agent unchanged. To turn commands off, list them in `SHEPHRD_DISABLED_COMMANDS` (e.g. `sh`): setup asks whether to allow `/sh`.

**Dialogs.** When an agent asks for permission, asks a question or proposes a plan, its chat receives the options numbered. Reply with:

- `2`: choose option 2;
- `1 3`: several options in a multiple choice;
- `3 use the staging database`: an option plus instructions;
- plain text: answers "Type something", requests changes to a plan, or rejects a permission with that reason;
- `yes` / `no`, or a voice note.

Before pressing anything Shephrd checks that the dialog on screen is still the one you answered. If it changed, you get the new one and nothing is pressed.

**Voice notes** are echoed in the group with the engine that transcribed them, then sent as a prompt (never as a command).

**Images** wait 5 quiet seconds so an album, its captions and the text you send next become one prompt. `/stop` and `/clear` drop images still waiting.

## Configuration

Settings live in `~/.config/herdr/shephrd.env` (mode 0600). Setup writes the required ones; environment variables override the file.

```bash
# Written by setup
SHEPHRD_PLATFORM=whatsapp             # whatsapp, telegram or discord

# WhatsApp
SHEPHRD_COMMUNITY_JID=...@g.us        # the community
SHEPHRD_USER_PHONE=...@s.whatsapp.net # your number, added to every group
SHEPHRD_USER_LID=...@lid              # your WhatsApp LID
SHEPHRD_ALLOWED_SENDERS=              # more senders allowed to give orders, comma separated (tg:<id>, dc:<id> too)

# Telegram
SHEPHRD_TELEGRAM_BOT_TOKEN=           # or TELEGRAM_BOT_TOKEN
SHEPHRD_TELEGRAM_CHAT_ID=-100...      # the group with topics
SHEPHRD_TELEGRAM_USER_ID=             # your user id

# Discord
SHEPHRD_DISCORD_BOT_TOKEN=            # or DISCORD_BOT_TOKEN
SHEPHRD_DISCORD_GUILD_ID=             # the server
SHEPHRD_DISCORD_CATEGORY_ID=          # the private category for the agents' channels
SHEPHRD_DISCORD_USER_ID=              # your user id

# Agents and commands
SHEPHRD_IGNORED_CWDS=~                # folders whose agents never get a group
SHEPHRD_DISABLED_COMMANDS=            # e.g. sh: commands (and their aliases) that are refused
SHEPHRD_SESSION_WAIT=20               # seconds to wait for a new agent's session before creating its group
SHEPHRD_IMAGE_WAIT=5                  # quiet seconds before sending images
SHEPHRD_MEDIA_RETENTION_DAYS=7        # received voice notes and images are deleted after this; 0 keeps them

# Voice notes: every provider with a key is tried in this order, then the local model
SHEPHRD_OPENAI_API_KEY=               # whisper-1        (or OPENAI_API_KEY)
SHEPHRD_GROQ_API_KEY=                 # whisper-large-v3-turbo (or GROQ_API_KEY)
SHEPHRD_MISTRAL_API_KEY=              # voxtral-mini-latest (or MISTRAL_API_KEY)
SHEPHRD_DEEPGRAM_API_KEY=             # nova-3           (or DEEPGRAM_API_KEY)
SHEPHRD_ELEVENLABS_API_KEY=           # scribe_v2        (or ELEVENLABS_API_KEY)
SHEPHRD_ASSEMBLYAI_API_KEY=           # account default  (or ASSEMBLYAI_API_KEY)
SHEPHRD_GEMINI_API_KEY=               # gemini-2.5-flash (or GEMINI_API_KEY / GOOGLE_API_KEY)
SHEPHRD_STT_PROVIDERS=                # e.g. groq,local; "local" alone keeps audio on this machine
SHEPHRD_STT_<PROVIDER>_MODEL=         # another model, e.g. SHEPHRD_STT_GROQ_MODEL=whisper-large-v3
SHEPHRD_STT_LANGUAGE=                 # e.g. en; empty detects it
SHEPHRD_STT_PROMPT=commit, push, ...  # words to spell correctly
SHEPHRD_STT_LOCAL_MODELS=large-v3-turbo,small
SHEPHRD_STT_TIMEOUT=60                # seconds per provider
```

The local model needs `pip install faster-whisper` in Shephrd's environment (`~/.local/share/shephrd/app/.venv`) and a downloaded model. It uses up to 2 GB of RAM.

## How it works

```text
 Herdr panes ──(socket, CLI)──▶ Shephrd ──(Unix socket)──▶ WhatsApp bridge ──▶ WhatsApp
 agent transcripts ──(read)───▶  (Python)  ◀──(webhook)───── (Node, Baileys)  ◀──
                                    │ ▲
                                    │ └──── long polling ─────── Telegram Bot API
                                    └────── REST + Gateway ───── Discord
```

- Shephrd polls Herdr for agents and their state (working, blocked, idle) and gives each one a group.
- Replies come from each agent's own transcript (JSONL files, OpenCode's SQLite database), so they arrive complete and in order. Agents without one are read from the screen when their turn ends.
- Messages reach Shephrd through the bridge's webhook (WhatsApp), long polling (Telegram) or the Gateway WebSocket (Discord), and are typed into the agent with `herdr agent prompt`. Nothing has to be reachable from the internet.
- State lives in `~/.local/share/shephrd/registry.json` (written atomically), so restarts never resend or lose messages.

The bridge in `bridge/` comes from [Hermes Agent](https://github.com/NousResearch/hermes-agent) (MIT), with endpoints Shephrd needs. See [bridge/README.md](bridge/README.md).

<details>
<summary>Project layout</summary>

```text
shephrd/
├── coordinator.py      # ShephrdCoordinator: brings the parts below together
├── sync_groups.py      # Herdr agents → WhatsApp groups
├── sync_history.py     # transcripts → groups, without repeats
├── inbound.py          # messages, voice notes and images from the chat
├── dialog_flow.py      # permission, question and plan dialogs in the chat
├── turns.py            # agent state: typing, finished turns, desktop prompts
├── commands.py         # /commands
├── dialogs.py          # reading dialogs from the screen and parsing answers
├── transcription.py    # speech providers and the local fallback
├── wa_format.py        # Markdown → WhatsApp
├── chat_format.py      # WhatsApp → Telegram HTML and Discord Markdown
├── parsers/            # agent transcripts and terminal screens
└── clients/            # Herdr, WhatsApp bridge, Telegram and Discord clients
bridge/                 # WhatsApp bridge (Node)
onboard.py              # guided setup
install.sh              # one-line installer
shephrd_daemon.py      # service entry point
tests/                  # unit and integration tests
```

</details>

## Running it

```bash
systemctl --user status shephrd shephrd-bridge   # state
systemctl --user restart shephrd                  # after changing the config
journalctl --user -u shephrd -f                   # live log
./onboard.py --check                               # what is missing
```

**No group appears.** The agent's folder may be ignored (your home folder is by default), or Herdr has not reported the agent's session yet. Shephrd waits up to 20 s for it. Check `./onboard.py --check` for outdated Herdr integrations.

**Your messages are ignored.** The sender must match `SHEPHRD_USER_PHONE` or `SHEPHRD_USER_LID` (WhatsApp), `SHEPHRD_TELEGRAM_USER_ID` or `SHEPHRD_DISCORD_USER_ID`. On WhatsApp, run `./onboard.py` again to resolve the LID.

**Telegram: nothing arrives.** Only one program may read a bot's messages: another Shephrd or script using the same bot makes Telegram answer 409, which the log reports. Messages in the group's *General* topic are ignored on purpose.

**Discord: the log says code 4014.** Turn on *Message Content Intent* for the bot in the Developer Portal.

**WhatsApp disconnected.** `journalctl --user -u shephrd-bridge` shows why. If the device was removed from the phone, run `./onboard.py` again to show a new QR.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover tests
```

The tests need neither Herdr nor WhatsApp. CI runs them on Python 3.10 to 3.14, together with lint, the bridge's syntax check and ShellCheck. See [CONTRIBUTING.md](CONTRIBUTING.md), the [architecture](docs/architecture.md) and the [changelog](CHANGELOG.md).

## Disclaimer

Shephrd is not affiliated with WhatsApp, Meta, Telegram, Discord or Herdr. On WhatsApp it uses an unofficial WhatsApp Web client, and automating WhatsApp is against its terms of service: the bot number can be banned. Use a number you can afford to lose, or Telegram or Discord, whose bot APIs are official. You are responsible for what your agents do when you approve them from your phone.

## License

[MIT](LICENSE)
