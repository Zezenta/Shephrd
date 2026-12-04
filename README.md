# 🐑 Shepherd

**Run your AI coding agents from WhatsApp.**

[![CI](https://github.com/Zezenta/herdr-whatsapp/actions/workflows/ci.yml/badge.svg)](https://github.com/Zezenta/herdr-whatsapp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)

Shepherd gives every agent running in [Herdr](https://herdr.dev) its own WhatsApp group: Claude Code, Codex, OpenCode, Gemini and the rest. You see what they answer, send them prompts, voice notes and screenshots, and approve their permissions from your phone. You keep working while away from the computer, and the conversation stays in sync with the terminal, both ways.

```text
📁 api · backend (Claude)
──────────────────────────────────────────────
You        🎙️ "add rate limiting to the login endpoint and run the tests"
Shepherd   🎙️ groq
           add rate limiting to the login endpoint and run the tests
Claude     I'll add a sliding-window limiter to `POST /login`…
Shepherd   🔐 [Permission]
           Bash command
           npm test -- auth
           *1.* Yes
           *2.* Yes, and don't ask again for npm test commands
           *3.* No
           _Reply with the number. To add instructions: `3 <text>`._
You        1
Shepherd   ✅ Answered: Yes
Claude     *Done.* Login allows 5 attempts per minute per IP; 42 tests pass.
```

## Features

- **One group per agent**, inside a WhatsApp community of its own. It is created when the agent starts and reconnected when you reopen the project; split panes and tabs get separate groups.
- **Both ways**: replies reach your phone, and what you type on the computer appears in the chat as `[PROMPT]`.
- **Permissions, questions and plans** arrive with numbered options and the full command, diff or plan. Answer with `2`, `1 3`, `3 <instructions>`, plain text or a voice note.
- **Voice notes** are transcribed and sent as prompts, by OpenAI, Groq, Mistral, Deepgram, ElevenLabs, AssemblyAI, Gemini, or a local Whisper model with no key at all.
- **Images**: send screenshots and the agent receives them as attachments.
- **Readable on a phone**: Markdown becomes WhatsApp formatting, tables become aligned blocks, and long replies are split without breaking code.
- **Commands** for when you need the terminal: `/stop`, `/status`, `/git`, `/diff`, `/read`, `/sh`, `/keys`, `/history`…
- **Reliable delivery**: nothing is lost or repeated across restarts, network cuts or a slow WhatsApp; sends are spaced out to avoid bans.
- **Private by design**: only your number can give orders, the services talk over private Unix sockets, and nothing is sent anywhere but WhatsApp and the speech provider you choose. See [SECURITY.md](SECURITY.md).

## Supported agents

| Agent | Replies | Desktop prompts | Dialogs | Images |
|---|---|---|---|---|
| Claude Code | ✅ from its transcript | ✅ | ✅ numbered, with the full command, diff or plan | ✅ attached |
| Codex | ✅ from its transcript | ✅ | numbered when recognized, otherwise as on screen | ✅ attached |
| Antigravity CLI (`agy`) | ✅ from its transcript | ✅ | numbered when recognized, otherwise as on screen | ✅ attached |
| OpenCode | ✅ from its database | ✅ | numbered when recognized, otherwise as on screen | file paths |
| Pi, Hermes | ✅ from their transcripts | ✅ | numbered when recognized, otherwise as on screen | file paths |
| Gemini, Copilot, Cursor, Amp, Kimi, Qwen, Grok… | ⚠️ read from the screen at the end of each turn | ✅ | numbered when recognized, otherwise as on screen | file paths |

Every agent Herdr detects works. Reading from the screen is best effort, and so are dialogs of agents other than Claude Code: when Shepherd does not recognize one, it sends the screen and types your reply, and `/keys` presses keys.

## Install

You need Linux with systemd, Python 3.10+, Node.js 20+, git, [Herdr](https://herdr.dev) and **a second WhatsApp number for the bot** (a cheap prepaid SIM or a WhatsApp Business number on another phone). Your own number stays yours: the bot adds you to its groups.

```bash
curl -fsSL https://raw.githubusercontent.com/Zezenta/herdr-whatsapp/master/install.sh | bash
```

The installer downloads Shepherd to `~/.local/share/shepherd/app` and starts the guided setup, which:

1. asks for a community name, your number and, optionally, a speech provider key;
2. installs the dependencies and Herdr's agent integrations;
3. shows a QR code: scan it with **the bot's** WhatsApp (*Linked devices → Link a device*);
4. creates the community and starts two user services, `shepherd-bridge` and `shepherd`.

Then open an agent in Herdr inside a project folder. Its group appears in the community within seconds. Your home folder is ignored on purpose (`SHEPHERD_IGNORED_CWDS`).

Run the same command again to update. Setup keeps every step already done.

<details>
<summary>Manual install</summary>

```bash
git clone https://github.com/Zezenta/herdr-whatsapp.git
cd herdr-whatsapp
./onboard.py --check   # reports what is missing, changes nothing
./onboard.py           # interactive: run it in a real terminal
```

</details>

<details>
<summary>On a server</summary>

Install Shepherd on the server where Herdr runs, over a normal SSH session. Setup enables *linger* so the services keep running after you log out; if it cannot, it prints the `sudo loginctl enable-linger` command to run.

Several machines can share one bot number: link each with its own QR and give each its own community. Never copy the WhatsApp session between machines.

</details>

## Using it

Anything you write in an agent's group is sent to the agent as a prompt. Commands start with `/` (or `-` or `!`). A one-word message such as `status` or `stop` is also a command; anything longer is a prompt.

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

Slash commands Shepherd does not know (`/model`, `/compact`) go to the agent unchanged.

**Dialogs.** When an agent asks for permission, asks a question or proposes a plan, the group receives the options numbered. Reply with:

- `2`: choose option 2;
- `1 3`: several options in a multiple choice;
- `3 use the staging database`: an option plus instructions;
- plain text: answers "Type something", requests changes to a plan, or rejects a permission with that reason;
- `yes` / `no`, or a voice note.

Before pressing anything Shepherd checks that the dialog on screen is still the one you answered. If it changed, you get the new one and nothing is pressed.

**Voice notes** are echoed in the group with the engine that transcribed them, then sent as a prompt (never as a command).

**Images** wait 5 quiet seconds so an album, its captions and the text you send next become one prompt. `/stop` and `/clear` drop images still waiting.

## Configuration

Settings live in `~/.config/herdr/shepherd.env` (mode 0600). Setup writes the required ones; environment variables override the file.

```bash
# Written by setup
SHEPHERD_COMMUNITY_JID=...@g.us        # the community
SHEPHERD_USER_PHONE=...@s.whatsapp.net # your number, added to every group
SHEPHERD_USER_LID=...@lid              # your WhatsApp LID
SHEPHERD_ALLOWED_SENDERS=              # more numbers allowed to give orders, comma separated

# Agents
SHEPHERD_IGNORED_CWDS=~                # folders whose agents never get a group
SHEPHERD_SESSION_WAIT=20               # seconds to wait for a new agent's session before creating its group
SHEPHERD_IMAGE_WAIT=5                  # quiet seconds before sending images

# Voice notes: every provider with a key is tried in this order, then the local model
SHEPHERD_OPENAI_API_KEY=               # whisper-1        (or OPENAI_API_KEY)
SHEPHERD_GROQ_API_KEY=                 # whisper-large-v3-turbo (or GROQ_API_KEY)
SHEPHERD_MISTRAL_API_KEY=              # voxtral-mini-latest (or MISTRAL_API_KEY)
SHEPHERD_DEEPGRAM_API_KEY=             # nova-3           (or DEEPGRAM_API_KEY)
SHEPHERD_ELEVENLABS_API_KEY=           # scribe_v2        (or ELEVENLABS_API_KEY)
SHEPHERD_ASSEMBLYAI_API_KEY=           # account default  (or ASSEMBLYAI_API_KEY)
SHEPHERD_GEMINI_API_KEY=               # gemini-2.5-flash (or GEMINI_API_KEY / GOOGLE_API_KEY)
SHEPHERD_STT_PROVIDERS=                # e.g. groq,local; "local" alone keeps audio on this machine
SHEPHERD_STT_<PROVIDER>_MODEL=         # another model, e.g. SHEPHERD_STT_GROQ_MODEL=whisper-large-v3
SHEPHERD_STT_LANGUAGE=                 # e.g. en; empty detects it
SHEPHERD_STT_PROMPT=commit, push, ...  # words to spell correctly
SHEPHERD_STT_LOCAL_MODELS=large-v3-turbo,small
SHEPHERD_STT_TIMEOUT=60                # seconds per provider
```

The local model needs `pip install faster-whisper` in Shepherd's environment (`~/.local/share/shepherd/app/.venv`) and a downloaded model. It uses up to 2 GB of RAM.

## How it works

```text
 Herdr panes ──(socket, CLI)──▶ Shepherd ──(Unix socket)──▶ WhatsApp bridge ──▶ WhatsApp
 agent transcripts ──(read)───▶  (Python)  ◀──(webhook)───── (Node, Baileys)  ◀──
```

- Shepherd polls Herdr for agents and their state (working, blocked, idle) and gives each one a group.
- Replies come from each agent's own transcript (JSONL files, OpenCode's SQLite database), so they arrive complete and in order. Agents without one are read from the screen when their turn ends.
- Messages from WhatsApp reach Shepherd through the bridge's webhook and are typed into the agent with `herdr agent prompt`.
- State lives in `shepherd_registry.json` (written atomically), so restarts never resend or lose messages.

The bridge in `bridge/` comes from [Hermes Agent](https://github.com/NousResearch/hermes-agent) (MIT), with endpoints Shepherd needs. See [bridge/README.md](bridge/README.md).

<details>
<summary>Project layout</summary>

```text
shepherd/
├── coordinator.py      # ShepherdCoordinator: brings the parts below together
├── sync_groups.py      # Herdr agents → WhatsApp groups
├── sync_history.py     # transcripts → groups, without repeats
├── inbound.py          # messages, voice notes and images from WhatsApp
├── dialog_flow.py      # permission, question and plan dialogs in the chat
├── turns.py            # agent state: typing, finished turns, desktop prompts
├── commands.py         # /commands
├── dialogs.py          # reading dialogs from the screen and parsing answers
├── transcription.py    # speech providers and the local fallback
├── wa_format.py        # Markdown → WhatsApp
├── parsers/            # agent transcripts and terminal screens
└── clients/            # Herdr and WhatsApp bridge clients
bridge/                 # WhatsApp bridge (Node)
onboard.py              # guided setup
install.sh              # one-line installer
shepherd_daemon.py      # service entry point
tests/                  # unit and integration tests
```

</details>

## Running it

```bash
systemctl --user status shepherd shepherd-bridge   # state
systemctl --user restart shepherd                  # after changing the config
journalctl --user -u shepherd -f                   # live log
./onboard.py --check                               # what is missing
```

**No group appears.** The agent's folder may be ignored (your home folder is by default), or Herdr has not reported the agent's session yet. Shepherd waits up to 20 s for it. Check `./onboard.py --check` for outdated Herdr integrations.

**Your messages are ignored.** The sender must match `SHEPHERD_USER_PHONE` or `SHEPHERD_USER_LID`. Run `./onboard.py` again to resolve the LID.

**WhatsApp disconnected.** `journalctl --user -u shepherd-bridge` shows why. If the device was removed from the phone, run `./onboard.py` again to show a new QR.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover tests
```

The tests need neither Herdr nor WhatsApp. CI runs them on Python 3.10 to 3.14, together with lint, the bridge's syntax check and ShellCheck.

## Disclaimer

Shepherd is not affiliated with WhatsApp, Meta or Herdr. It uses an unofficial WhatsApp Web client, and automating WhatsApp is against its terms of service: the bot number can be banned. Use a number you can afford to lose. You are responsible for what your agents do when you approve them from your phone.

## License

[MIT](LICENSE)
