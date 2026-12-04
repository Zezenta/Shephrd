# Contributing

Thanks for helping. Issues and pull requests are welcome: bugs, support for another agent or platform, docs.

## Before you start

- **Bugs**: open an issue with the template. Include `./onboard.py --check`, your platform, the agent and the relevant part of `journalctl --user -u shepherd`. Remove phone numbers, ids and tokens from logs before pasting them.
- **Security problems**: never in a public issue. See [SECURITY.md](SECURITY.md).
- **Larger changes** (a new platform, a new kind of agent): open an issue first, so we agree on the approach before you write it.

## Development

```bash
git clone https://github.com/Zezenta/herdr-whatsapp.git && cd herdr-whatsapp
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pyflakes
.venv/bin/python -m unittest discover tests       # needs neither Herdr nor WhatsApp
.venv/bin/python -m pyflakes shepherd onboard.py shepherd_daemon.py
```

To run your copy against a real Herdr, stop the service (`systemctl --user stop shepherd`) and start `.venv/bin/python shepherd_daemon.py` from the folder.

Where things are:

- `shepherd/sync_groups.py`, `turns.py`, `inbound.py`, `dialog_flow.py`, `sync_history.py`: the parts of the coordinator.
- `shepherd/parsers/history.py`: reading each agent's transcript. A new agent with a readable transcript starts here (add it to `_PARSERS` and `history_source_paths`).
- `shepherd/clients/`: Herdr and the chat platforms. A new platform implements `ChatClient` from `clients/base.py` and delivers incoming messages in the shape the WhatsApp bridge uses.
- `shepherd/dialogs.py`: reading permission, question and plan dialogs from the screen. Real screens are in `tests/fixtures/claude_dialogs/`.
- `bridge/`: the WhatsApp bridge (Node). Keep changes to it small and listed in `bridge/README.md`.

## Pull requests

- One change per pull request, with tests. A bug fix comes with a test that fails without it.
- CI must pass: tests on Python 3.10 to 3.14, pyflakes, the bridge's syntax check and ShellCheck.
- Everything users see, and the code, comments and commits, is in English.
- Commit messages say what changes and why, in the imperative: "Retry Telegram sends after a 429".
- Never commit real phone numbers, chat ids, tokens or transcripts, not even in tests or fixtures.

By contributing you agree that your work is released under the [MIT license](LICENSE).
