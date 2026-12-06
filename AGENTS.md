# AGENTS.md

Instructions for AI coding agents working on this repository. People should start with the [README](README.md) and [CONTRIBUTING.md](CONTRIBUTING.md). This is the only copy: `CLAUDE.md` imports it.

Shephrd connects the AI coding agents running in [Herdr](https://herdr.dev) to WhatsApp, Telegram or Discord: one chat per agent, both ways. Python 3.10+ (asyncio, aiohttp) for the daemon; Node for the WhatsApp bridge in `bridge/`. How it fits together: [docs/architecture.md](docs/architecture.md).

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pyflakes
.venv/bin/python -m unittest discover tests              # all tests; no Herdr, chat or network needed
.venv/bin/python -m unittest tests.test_dialogs          # one module while iterating
.venv/bin/python -m pyflakes shephrd onboard.py shephrd_daemon.py
(cd bridge && for f in *.js; do node --check "$f"; done)
shellcheck install.sh
```

This is what CI runs, on Python 3.10 to 3.14. Run the tests and pyflakes before saying a change is done. Never assume a failure was already there: `master` is green.

## Skills

Skills live in `.agents/skills/<name>/SKILL.md` (linked into `.claude/skills/`).

| When | Read |
|---|---|
| Before running any `herdr` command, or changing how Shephrd talks to Herdr (agents, sessions, prompts, keys, screens) | [`herdr`](.agents/skills/herdr/SKILL.md) |

## Never

- **Never touch the user's running Shephrd.** Do not restart, stop or reconfigure `shephrd.service` or `shephrd-bridge.service`; do not edit `~/.config/herdr/shephrd*.env`, `~/.local/share/shephrd/` or the WhatsApp session; do not run `./onboard.py` or `install.sh` unless asked. They change live services, and setup is interactive.
- **Never start agents or send input in the user's Herdr session.** Shephrd watches it: an agent you start there gets a chat on the user's phone, and your prompts are forwarded to it. Use an isolated session; see the `herdr` skill.
- **Never write real identifiers**: phone numbers, LIDs, chat or user ids, tokens, transcripts, or paths with the user's name, in code, tests, fixtures, logs or commits.
- **Never weaken who can give orders.** A chat message can make agents run commands on the user's machine. Keep the sender check (`is_authorized_sender`, the bridge's allowlist) and `/read`'s workspace limit intact. Read [SECURITY.md](SECURITY.md) before changing anything that handles incoming messages.
- **Never send a message twice or lose one.** `SendStatus.NOT_SENT` may be retried, `UNKNOWN` must not; record sent ids in the registry.
- **Never commit or push unless asked.**

## Traps

- Herdr's `agent list` returning `None` means Herdr did not answer, not that there are no agents. Treat it as unknown state, never as "all offline".
- Agents report their session id seconds after starting (OpenCode only after its first prompt). Code that names or reconnects chats must wait for it.
- Dialogs are read from the visible screen, not the transcript. Keys sent together can be lost: send them one at a time. Re-read the screen before pressing an answer.
- A chat message is a prompt unless it parses as a command. A new command that takes free-form arguments must not be added to `BARE_COMMANDS`, or prompts like "run the tests" become commands.
- `bridge/` is vendored from Hermes Agent. Keep changes small and list them in `bridge/README.md`.
- Settings are read once, at import, in `shephrd/config.py`, and the coordinator's modules import them by name. A test that changes one patches it where it is used, with `patch_coordinator` from `tests/helpers.py`; setting an environment variable does nothing.

## Conventions

- One change per commit or pull request, with tests. A bug fix comes with a test that fails without it, in the existing test module for that code. Fix real bugs, not theoretical ones found only by reading code.
- English everywhere: user-facing text, code, comments, docs, commits. Commit messages say what changes and why, in the imperative ("Retry Telegram sends after a 429").
- Comments explain why, not what. Do not leak the conversation that produced a change into comments or commit messages: write for a reader who has not seen it.
- Keep the docs true. A change to a command, setting or setup step updates `README.md` and the page in `docs/`. User-visible changes get a line in `CHANGELOG.md` under *Unreleased*.

## Changing this file

Rules here are read by every session, so the bar is high. Add one only when it is non-obvious, has come up more than once, and says exactly what to do. Rules are traps to avoid, not maps of the code: the code and `docs/architecture.md` hold the map. When you notice a pattern worth a rule, propose it to the user instead of adding it during unrelated work.
