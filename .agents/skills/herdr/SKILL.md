---
name: herdr
description: "How Shephrd uses Herdr, and how to inspect or experiment with Herdr safely while working on this repository. Use when a change touches shephrd/clients/herdr.py, agent detection, sessions, prompts, keys or screen reading, when reproducing a bug that depends on Herdr's output, or before running any herdr command from this repo."
---

# Herdr for Shephrd

Shephrd is a client of [Herdr](https://herdr.dev): it lists the agents Herdr runs, reads their screens, and types prompts and keys into their panes. Everything it does with Herdr goes through `shephrd/clients/herdr.py`.

Herdr ships its own general skill: `herdr --skill` prints it. Read it for anything this page does not cover. The installed binary is the authority on syntax: run a command group without a subcommand (`herdr agent`, `herdr pane`) to see its usage. Never run bare `herdr`: it opens the TUI.

## The trap: the user's Herdr is live, and Shephrd is watching it

You may well be running inside the user's Herdr (`HERDR_ENV=1`), in the **default session**, which their Shephrd service watches.

- **Any agent you start in the default session gets a chat on the user's phone**, unless its folder is in `SHEPHRD_IGNORED_CWDS`. Prompts you send to it, and its replies, are forwarded to their WhatsApp, Telegram or Discord.
- **Never prompt, send keys to, or close the user's agents or panes.** Other panes may be the user's own work, or other agents mid-task.
- Read-only commands on the default session are fine: `herdr agent list`, `herdr agent get`, `herdr agent read`, `herdr pane list`, `herdr api snapshot`, `herdr session list`.
- Never run `herdr server stop`, `herdr session stop default`, or `herdr update`.

For anything that creates panes, starts agents or sends input, use an isolated session (below).

## An isolated session for experiments

A named session is a separate server with its own socket. Shephrd only watches the default session (`HERDR_SOCK_PATH`, `~/.config/herdr/herdr.sock`), so nothing in a named session reaches the user's phone.

```bash
H="herdr --session shephrd-dev"
(herdr --session shephrd-dev server >/dev/null 2>&1 &)   # headless server, no TUI
sleep 1 && herdr session list                              # shephrd-dev: running

$H workspace create --cwd /tmp --label dev --no-focus      # → .result.root_pane.pane_id, e.g. w1:p1
$H pane run w1:p1 "echo ready"
$H pane wait-output w1:p1 --match ready --timeout 5000
$H pane read w1:p1 --source recent-unwrapped --lines 40

herdr session stop shephrd-dev && herdr session delete shephrd-dev   # always clean up
```

Every command takes the same `--session shephrd-dev` prefix. Read ids from the JSON responses instead of guessing them.

### Faking an agent

`pane report-agent` makes Herdr treat a pane as an agent in a given state, which is how agent integrations report themselves. It lets you check what `herdr agent list` returns without starting a real agent:

```bash
$H pane report-agent w1:p1 --source dev --agent claude --state working
$H agent list           # the pane now appears with "agent": "claude", "agent_status": "working"
$H pane release-agent w1:p1 --source dev --agent claude
```

A faked agent has no transcript, so Shephrd would treat it as a screen-read agent. In Herdr 0.9.5, `report-agent-session` on a faked agent did not make `agent_session` appear in `agent list`; to test session handling, start a real agent.

### A real agent

Only when the task needs one, and only in the isolated session. It costs the user tokens; ask first.

```bash
$H agent start dev --kind claude --pane w1:p1
$H agent prompt dev "Reply with OK." --wait --timeout 120000
$H agent read dev --source recent-unwrapped --lines 60
```

## What Shephrd calls

| Shephrd method (`clients/herdr.py`) | Herdr call | Notes |
|---|---|---|
| `list_agents` | `herdr agent list` | `None` when Herdr fails, which is not the same as no agents: never mark agents offline on `None`. |
| `get_snapshot` | socket method `session.snapshot` | Workspaces, tabs and panes, for naming chats. Same data as `herdr api snapshot`. |
| `prompt_agent` | `herdr agent prompt <pane> <text>` | Falls back to `herdr pane run` when the agent command fails. |
| `_paste` | `herdr pane send-text` with bracketed paste | Multi-line text and image prompts. |
| `send_keys_agent` | `herdr agent send-keys <pane> <key>…` | `/keys`, `/stop`, dialog answers. Keys are sent one at a time, because keys sent together can be lost. |
| `read_agent` | `herdr agent read --source recent-unwrapped --lines N` | Replies of agents without a transcript. |
| `read_screen` | `herdr agent read --source visible` | Dialogs: only the visible screen shows the options as drawn. |
| `type_text` | `herdr pane send-text` | Text typed into a dialog's text field. |

Fields of `herdr agent list` that Shephrd relies on: `pane_id`, `agent` (the kind), `agent_status` (`idle`, `working`, `blocked`, `done`, `unknown`), `state_change_seq`, `agent_session.value` (the session id; missing until the agent reports it, and OpenCode reports it only after the first prompt), `cwd`, `tab_id`, `workspace_id`.

Facts that explain Shephrd's code:

- Agents report their session a few seconds after starting, so Shephrd waits (`SHEPHRD_SESSION_WAIT`) before creating a chat, to reconnect the right one.
- Herdr can report an agent showing a dialog as `idle` (Claude's plan approval), so Shephrd also checks the screen after state changes.
- `idle` and `done` do not prove a turn finished for agents with background work (Antigravity, Grok).
- Pane ids (`w1:p1`) are never reused, but a moved pane gets a new id. Agents are matched by session first, pane second.
- `herdr integration status` lists the agent integrations; `./onboard.py --check` reports outdated ones.

## Herdr output in tests

Tests never call Herdr. They replace the coordinator's `herdr` methods with async fakes (`coordinator.herdr.list_agents = …`, as in `tests/test_coordinator.py`), and real screens live in `tests/fixtures/`. When Herdr's output changes, capture the new output from an isolated session, **remove anything personal** (paths with the user's name, project names, prompts), and add it as a fixture next to a failing test.

The Herdr version in use: `herdr --version`. Shephrd was last checked against 0.9.5.
