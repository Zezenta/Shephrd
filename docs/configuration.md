# Configuration

Shephrd reads its settings from `~/.config/herdr/shephrd.env`, a `KEY=value` file only your user can read (mode 0600). Setup writes the required ones. Variables already set in the environment win over the file. After a change, restart:

```bash
systemctl --user restart shephrd
```

Names from before the rename (`SHEPHERD_*`) are still read.

## Platform

| Variable | Default | |
|---|---|---|
| `SHEPHRD_PLATFORM` | `whatsapp` | `whatsapp`, `telegram` or `discord`. |
| `SHEPHRD_ALLOWED_SENDERS` | | More senders allowed to give orders, comma separated: WhatsApp numbers or LIDs, `tg:<user id>`, `dc:<user id>`. |

### WhatsApp

| Variable | |
|---|---|
| `SHEPHRD_COMMUNITY_JID` | The community the groups are created in (`…@g.us`). |
| `SHEPHRD_COMMUNITY_NAME` | Its name, used again if setup has to create it. |
| `SHEPHRD_USER_PHONE` | Your number (`…@s.whatsapp.net`). Added to every group; its messages are obeyed. |
| `SHEPHRD_USER_LID` | Your WhatsApp LID (`…@lid`). Setup finds it; run `./onboard.py` again if it is missing. |
| `SHEPHRD_WHATSAPP_VIA` | `hermes` when Hermes Agent runs the bridge (see [setup](setup-whatsapp.md#already-using-hermes-agent)); empty when Shephrd runs its own. Written by setup. |
| `WHATSAPP_BRIDGE_URL` | Where the bridge listens: `unix:<socket path>` (what setup writes) or a URL (default `http://127.0.0.1:3100`). |

The bridge has its own file, `~/.config/herdr/shephrd-bridge.env`, which setup writes from the one above: `WHATSAPP_ALLOWED_USERS` (the bridge drops anyone else), the device name shown on the bot's phone, and its cache folders.

### Telegram

| Variable | |
|---|---|
| `SHEPHRD_TELEGRAM_BOT_TOKEN` | The bot's token (or `TELEGRAM_BOT_TOKEN`). |
| `SHEPHRD_TELEGRAM_CHAT_ID` | The group with topics (`-100…`). |
| `SHEPHRD_TELEGRAM_USER_ID` | Your user id. |
| `SHEPHRD_TELEGRAM_API_URL` | `https://api.telegram.org`; another URL for a local Bot API server. |

### Discord

| Variable | |
|---|---|
| `SHEPHRD_DISCORD_BOT_TOKEN` | The bot's token (or `DISCORD_BOT_TOKEN`). |
| `SHEPHRD_DISCORD_GUILD_ID` | The server. |
| `SHEPHRD_DISCORD_CATEGORY_ID` | The private category the agents' channels go in. |
| `SHEPHRD_DISCORD_USER_ID` | Your user id. |
| `SHEPHRD_DISCORD_API_URL` | `https://discord.com/api/v10`. |

## Agents and chats

| Variable | Default | |
|---|---|---|
| `SHEPHRD_IGNORED_CWDS` | `~` | Folders whose agents get no chat, comma separated. Only those exact folders, not their subfolders. A workspace you renamed in Herdr gets its chat anyway. |
| `SHEPHRD_DISABLED_COMMANDS` | | Commands refused, with their aliases, e.g. `sh`. See [Commands](commands.md). |
| `SHEPHRD_SESSION_WAIT` | `20` | Seconds to wait for a new agent to report its session before giving it a chat. |
| `SHEPHRD_IMAGE_WAIT` | `5` | Quiet seconds before images (and the text sent after them) go to the agent as one prompt. |
| `SHEPHRD_TYPING_TIMEOUT` | `180` | Seconds without any sign of activity after which a turn counts as finished and the typing indicator stops. |
| `SHEPHRD_MAX_CHUNK` | `3800` | Longest message, in characters; longer replies are split without breaking code blocks. |
| `SHEPHRD_SYNC_INTERVAL` | `2` | Seconds between checks of Herdr and the transcripts. |
| `SHEPHRD_MEDIA_RETENTION_DAYS` | `7` | Received voice notes and images are deleted after this many days; `0` keeps them. |

## Voice notes

See [Voice notes](voice-notes.md) for how providers are chosen.

| Variable | Default | |
|---|---|---|
| `SHEPHRD_<PROVIDER>_API_KEY` | | `OPENAI`, `GROQ`, `MISTRAL`, `DEEPGRAM`, `ELEVENLABS`, `ASSEMBLYAI`, `GEMINI`. The providers' own variable names work too (`GROQ_API_KEY`…). |
| `SHEPHRD_STT_PROVIDERS` | all with a key, then `local` | Order to try, e.g. `groq,local`. |
| `SHEPHRD_STT_<PROVIDER>_MODEL` | per provider | Another model. |
| `SHEPHRD_OPENAI_BASE_URL` | `https://api.openai.com/v1` | Any OpenAI-compatible endpoint. |
| `SHEPHRD_STT_LANGUAGE` | detected | e.g. `en`, `es`. |
| `SHEPHRD_STT_PROMPT` | programming words | Words to spell correctly, comma separated. |
| `SHEPHRD_STT_TIMEOUT` | `60` | Seconds per provider. |
| `SHEPHRD_STT_LOCAL_MODELS` | `large-v3-turbo,small` | Local Whisper models, in order. |
| `SHEPHRD_STT_LOCAL_TIMEOUT` | `600` | Seconds per local model. |

## Files and connections

You rarely need these: setup writes the socket path, and the rest have safe defaults.

| Variable | Default | |
|---|---|---|
| `SHEPHRD_ENV_FILE` | `~/.config/herdr/shephrd.env` | This file. Only as an environment variable. |
| `SHEPHRD_DATA_DIR` | `~/.local/share/shephrd` | WhatsApp session, sockets, registry, bridge cache. |
| `SHEPHRD_REGISTRY_FILE` | `<data dir>/registry.json` | Which chat belongs to which agent, and what was already sent. |
| `SHEPHRD_MEDIA_DIR` | `~/.cache/shephrd/media` | Files received on Telegram and Discord. |
| `SHEPHRD_LOG_FILE` | `~/.config/herdr/shephrd.log` | The daemon's log, also in the journal. |
| `SHEPHRD_LOG_LEVEL` | `INFO` | `DEBUG` for much more detail. |
| `SHEPHRD_WEBHOOK_SOCKET` | written by setup | Unix socket where Shephrd receives messages from the bridge. |
| `SHEPHRD_WEBHOOK_PORT`, `SHEPHRD_WEBHOOK_URL` | `3150` | The older TCP setup, used when there is no socket. It then needs the token in `SHEPHRD_WEBHOOK_TOKEN_FILE` (generated) or `SHEPHRD_WEBHOOK_TOKEN`. |
| `HERDR_SOCK_PATH` | `~/.config/herdr/herdr.sock` | Herdr's socket. |
| `CLAUDE_CONFIG_DIR` | `~/.claude` | Where Claude Code keeps its transcripts. |

## Installer

The installer reads three variables of its own:

| Variable | Default | |
|---|---|---|
| `SHEPHRD_REF` | the latest release | A branch or tag to install instead, e.g. `master`. |
| `SHEPHRD_DIR` | `~/.local/share/shephrd/app` | Where the code goes. |
| `SHEPHRD_REPO` | the GitHub repository | Another clone URL, e.g. your fork. |

```bash
curl -fsSL https://raw.githubusercontent.com/Zezenta/Shephrd/master/install.sh | SHEPHRD_REF=master bash
```
