# Troubleshooting

Start with these two. Most problems show up in one of them.

```bash
cd ~/.local/share/shephrd/app && ./onboard.py --check   # what is missing; changes nothing
journalctl --user -u shephrd -n 100                     # the last lines of Shephrd's log
```

From the chat, `/ping`, `/metrics` and `/logs 50` tell you the same without the computer.

## Setup

**"Run it in a terminal".** Setup asks questions and shows a QR code, so it cannot run from a pipe or a script. Open a normal terminal or SSH session and run `./onboard.py` in the install folder.

**"user systemd" ❌.** Shephrd runs as a user service. Log in directly or over SSH as your user; `su` and `sudo -i` sessions have no user systemd.

**"No other Shephrd install" ❌.** A `shephrd` or `shephrd-bridge` unit exists that this setup did not create (an old manual install, another copy). Remove it from `~/.config/systemd/user/`, or keep using the copy that made it.

**"Folders only you can write" ❌.** Another user can write to a folder above `~/.local/share/shephrd/run`. Fix the permissions (`chmod go-w`) on the folders listed.

**"Socket path" ❌.** Unix socket paths are limited to about 100 characters, and your home folder is too deep. Set `SHEPHRD_DATA_DIR` to a shorter private folder.

**The services stop when I log out.** Setup turns on *linger* when it can. If it could not, run `sudo loginctl enable-linger $USER`.

## No chat appears for an agent

- **The folder is ignored.** Agents started in your home folder (or any folder in `SHEPHRD_IGNORED_CWDS`) get no chat. Open the agent in a project folder, or rename its workspace in Herdr.
- **The session is late.** Shephrd waits up to 20 seconds for a new agent to report its session, so it reconnects the right chat. OpenCode reports it only after the first prompt.
- **Herdr's integrations are outdated.** `./onboard.py --check` lists them under *Recommended*; running `./onboard.py` updates them.
- **Herdr is not running**, or Shephrd cannot reach its socket. `/metrics` shows "Herdr: not responding".
- **WhatsApp is slow to create groups.** Shephrd spaces group creation out and retries; look for "group" in the log.

## My messages are ignored

Only your account is obeyed.

- **WhatsApp**: the sender must match `SHEPHRD_USER_PHONE` or `SHEPHRD_USER_LID`. WhatsApp often sends your LID instead of your number; if the LID is missing, run `./onboard.py` again to find it.
- **Telegram**: `SHEPHRD_TELEGRAM_USER_ID` must be your id. Messages in the *General* topic are ignored on purpose.
- **Discord**: `SHEPHRD_DISCORD_USER_ID` must be your id.
- **Another chat.** Shephrd only reads the chats it created for its agents.

## Replies do not arrive

- **The chat is muted**: `/status` shows it; `/unmute`.
- **Compact mode** sends only finished turns: `/mode full` also sends prompts typed on the computer.
- **Agents read from the screen** (Gemini, Copilot, Cursor and others without a transcript) are read when their turn ends. If Herdr does not report the end, nothing is sent; `/history` shows the last answer.
- **Sends are failing.** The log shows the error; Shephrd retries with a growing pause (up to 5 minutes) and never sends a message twice.

## Telegram

- **409 Conflict in the log.** Another program is reading the same bot's messages. Stop it, or create a new bot for this machine.
- **Topics are not created.** The bot must be an admin with *Manage topics*, and *Topics* must be on in the group.

## Discord

- **Code 4014 in the log.** Turn on *Message Content Intent* for the bot in the Developer Portal, then restart Shephrd.
- **Channels are not created.** The bot needs *Manage Channels* in the server and in the category.

## WhatsApp

- **Disconnected.** `journalctl --user -u shephrd-bridge -n 100` says why. If the device was removed on the bot's phone, run `./onboard.py` again for a new QR.
- **"The linked number is yours".** You scanned the QR with your own WhatsApp. The bot needs a second account: remove the linked device on your phone, delete the session folder setup names, and scan with the bot's phone.
- **The bot number was banned.** WhatsApp can ban automated numbers. Shephrd keeps sends spaced out, but the risk remains; use a number you can lose, or move to Telegram or Discord with `./onboard.py --platform telegram`.

## WhatsApp shared with Hermes

- **Shephrd ignores your messages.** Hermes' bridge drops senders that are not in its `platforms.whatsapp.allow_from`. Add your number (`hermes config edit`) and restart Hermes' gateway.
- **`--check` says Hermes does not run Shephrd's bridge.** A Hermes update or a manual change replaced `bridge_script`. Run `./onboard.py` again.
- **Hermes' WhatsApp misbehaves after a Hermes update.** A newer Hermes may expect features its own bridge gained since. Run `./onboard.py` and choose to link Shephrd's own device: Hermes goes back to its own bridge.

## Voice notes

- **"No speech detected".** The audio was silent or too short; it was not sent.
- **Every provider failed.** The log says why for each one (bad key, quota, timeout). Without any key, only the local model is tried, and it needs `faster-whisper` installed. See [Voice notes](voice-notes.md).

## Reporting a bug

[Open an issue](https://github.com/Zezenta/Shephrd/issues/new/choose) with the output of `./onboard.py --check`, your platform, the agent, and the relevant lines of the log. **Remove phone numbers, ids and tokens first.** Security problems go privately: see [SECURITY.md](../SECURITY.md).
