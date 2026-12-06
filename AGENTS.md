# AGENTS.md

Instructions for AI coding agents working on this repository. People should start with the [README](README.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## The project

Shephrd connects the AI coding agents running in [Herdr](https://herdr.dev) to WhatsApp, Telegram or Discord: one chat per agent, both ways. Python 3.10+ (asyncio, aiohttp) for the daemon, Node for the WhatsApp bridge in `bridge/`. How it fits together: [docs/architecture.md](docs/architecture.md).

## Check your work

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pyflakes
.venv/bin/python -m unittest discover tests
.venv/bin/python -m pyflakes shephrd onboard.py shephrd_daemon.py
(cd bridge && for f in *.js; do node --check "$f"; done)
shellcheck install.sh
```

These are what CI runs (Python 3.10 to 3.14). The tests need neither Herdr nor a chat platform. Run them before saying a change is done.

## Rules

- **Do not touch the user's running Shephrd.** Never restart, stop or reconfigure `shephrd.service` or `shephrd-bridge.service`, never edit `~/.config/herdr/shephrd*.env`, `~/.local/share/shephrd/` or the WhatsApp session, and never run `./onboard.py` or `install.sh` without being asked: they change live services, and setup is interactive.
- **No real identifiers.** Never write real phone numbers, LIDs, chat or user ids, tokens or transcripts into code, tests, fixtures, logs or commits.
- **Tests with every change.** A bug fix comes with a test that fails without it.
- **English everywhere**: user-facing text, code, comments, docs and commits. Commit messages say what changes and why, in the imperative.
- **Security matters here**: a chat message can make agents run commands on the user's machine. Keep the sender check (`is_authorized_sender`, the bridge allowlist) and the workspace limit of `/read` intact, and read [SECURITY.md](SECURITY.md) before changing anything that handles incoming messages.
- **The bridge is vendored** from Hermes Agent. Keep changes to it small and list them in `bridge/README.md`.
- **Never send a message twice, never lose one.** Respect `SendStatus` (`NOT_SENT` may be retried, `UNKNOWN` must not) and record sent ids in the registry.
- **Keep the docs true.** A change to a command, setting or setup step updates `README.md` and the page in `docs/`; user-visible changes get a line in `CHANGELOG.md` under *Unreleased*.

## Where things are

| Change | Start in |
|---|---|
| A new agent with a transcript | `shephrd/parsers/history.py` (`_PARSERS`, `history_source_paths`) |
| A chat command | `shephrd/commands.py` (`@command`), `shephrd/constants.py` (`BARE_COMMANDS`) |
| Permission, question and plan dialogs | `shephrd/dialogs.py`, real screens in `tests/fixtures/claude_dialogs/` |
| Formatting for the phone | `shephrd/wa_format.py`, `shephrd/chat_format.py` |
| A platform | `shephrd/clients/` (`ChatClient` in `base.py`) |
| Settings | `shephrd/config.py`, documented in `docs/configuration.md` |
| Setup | `onboard.py`, `install.sh` |
