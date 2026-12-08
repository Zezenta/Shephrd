# Dialogs

When an agent asks for permission, asks you a question or proposes a plan, the dialog arrives in its chat with the options numbered, and you answer it from there.

```text
Shephrd   🔐 [Permission]
          Bash command
          npm test -- auth
          1. Yes
          2. Yes, and don't ask again for npm test commands
          3. No
          Reply with the number. To add instructions: 3 <text>.
```

For Claude Code the dialog comes with its full context, read from the transcript: the whole command, the diff of an edit, or the plan. For other agents Shephrd sends what is on the screen.

## Answering

| You send | What happens |
|---|---|
| `2` | Chooses option 2. |
| `two`, `second`, `option 2` | The same. Spanish works too (`dos`, `la segunda`). |
| `1 3` | Chooses several options in a multiple choice question. |
| `3 use the staging database` | Chooses option 3 and adds the instructions, where the dialog accepts them (Claude's permissions do on any option). |
| `yes`, `ok`, `approve` | Chooses the option labelled "Yes". If several options start with "Yes", Shephrd asks for the number. |
| `no`, `deny`, `reject` | Chooses the option labelled "No", in the same way. |
| `no, use b.txt` | Rejects, with "use b.txt" as the reason. |
| Plain text | Fills "Type something", tells Claude what to change in a plan, or rejects a permission with your text as the reason. |
| A voice note | Transcribed, then read as any of the above. |
| `/keys esc` | Cancels the dialog. |

If you send a number that is not an option, text to an option that takes none, or a bare number for an option that needs text, Shephrd tells you and presses nothing.

If you answer the dialog on the computer instead, the chat says `✅ Answered in Herdr`, so you know it no longer waits for you.

## Safety

Before pressing anything, Shephrd checks that the dialog on screen is still the one you answered. If it changed (the agent moved on, or another dialog appeared) you receive the new one and nothing is pressed.

Shephrd never answers a dialog by itself. Read what you approve: the full command, diff or plan is sent for that reason.

## Other agents

Dialogs are understood best for Claude Code, whose screens are tested in `tests/fixtures/claude_dialogs/`. For other agents, a numbered list with a dialog footer ("enter to select", "esc to cancel"…) is recognised and numbered the same way. When Shephrd does not recognise a dialog, it sends the screen; your text is typed into the agent, and `/keys` presses any key you need.
