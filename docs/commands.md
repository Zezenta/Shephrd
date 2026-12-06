# Commands

Anything you write in an agent's chat goes to the agent as a prompt, unless it is a Shephrd command.

## How a command is recognised

- **With a prefix**: `/status`, `-status` or `!status`. The prefix must be followed directly by a command name, so `- item` (a Markdown list) or `/ something` stays a prompt.
- **Without a prefix**, only when the word is the whole message: `status`, `stop`, `git`, `clear`… `history`, `logs` and `log` also take a number (`history 5`). Commands with free-form arguments (`sh`, `read`, `keys`, `mode`, `prune`) always need a prefix, so a prompt like "run the tests" is never taken for `/run`.
- **Unknown commands** go to the agent unchanged: `/model`, `/compact`, `/init`.
- **`//command`** sends `/command` to the agent even when Shephrd has a command of that name, e.g. `//clear` clears Claude's context instead of Shephrd's state.

Voice notes are never treated as commands.

## Reference

| Command | Aliases | What it does |
|---|---|---|
| `/stop` | `cancel`, `interrupt`, `quit`, `exit` | Presses Ctrl+C in the agent's pane and drops images still waiting to be sent. |
| `/clear` | `reset` | Resets the typing indicator and the "waiting for a reply" state, and drops images still waiting. Does not touch the agent. |
| `/status` | | Workspace, agent, pane, state, mute, mode, session id and folder. |
| `/history [N]` | | The last N messages of the session, 5 by default, at most 20, each cut at 300 characters. Only for agents with a transcript; for the others, the last answer sent. |
| `/git` | | `git status -s` in the workspace. |
| `/diff` | `/git diff` | `git diff --stat` in the workspace. |
| `/read <path>` | `cat` | The first 60 lines (at most 3000 characters) of a file, or the first 30 entries of a folder. Only inside the agent's workspace, symlinks resolved. |
| `/cwd` | | The workspace name and folder. |
| `/sh <command>` | `run`, `exec` | Runs a shell command in the workspace, with no input and a 20-second timeout (the whole process group is killed). Output is cut at 3200 characters. |
| `/keys <key>…` | `key`, `raw` | Sends keys to the pane, one after another: `/keys esc`, `/keys down enter`, `/keys C-c`. |
| `/ctrl <letter>` | | Shortcut for `/keys C-<letter>`: `/ctrl c`. |
| `/mute` | | Stops sending the agent's replies to this chat. Dialogs that need an answer still arrive. |
| `/unmute` | | Resumes them. |
| `/mode compact` | | Only finished turns reach the chat. |
| `/mode full` | | Also echoes prompts typed on the computer, as `[PROMPT]`. The default. |
| `/list` | `agents` | Every agent in Herdr: pane, folder, kind and state. |
| `/prune [hours]` | | Forgets agents that have been offline longer than that, 72 hours by default, at least 1. |
| `/metrics` | | Version, health, uptime, agents online and offline, commands run, messages forwarded. |
| `/logs [N]` | `log` | The last N lines of the daemon log, 20 by default, between 5 and 100. |
| `/ping` | | Checks that Shephrd answers. |
| `/help` | | The list of commands, and which are turned off. |

## Turning commands off

List them in `SHEPHRD_DISABLED_COMMANDS`, comma separated, and restart Shephrd:

```bash
SHEPHRD_DISABLED_COMMANDS=sh,read
```

A command is turned off together with its aliases (`sh` also turns off `run` and `exec`). A turned-off command is answered with a refusal and is **not** passed to the agent. Setup asks whether to allow `/sh`.

Keep in mind that your agents can run commands anyway, if you approve them.
