"""
Timings and command sets shared by the parts of the coordinator.
"""

from shepherd.commands import COMMAND_METHODS

# Every command Shepherd handles itself. Anything else goes to the agent untouched.
SHEPHERD_COMMANDS = frozenset(COMMAND_METHODS)

# Commands that also work without a prefix, but only when sent as the whole message
# ("status", "history 5"). Commands with free-form arguments (sh, read, keys...) always
# need a prefix so a prompt like "run the tests" is never mistaken for one.
BARE_COMMANDS = {
    "stop", "cancel", "interrupt", "quit", "exit",
    "clear", "reset", "status", "list", "agents",
    "ping", "help", "history", "git", "diff", "cwd",
    "metrics", "logs", "log", "mute", "unmute",
}
BARE_NUMERIC_ARG_COMMANDS = {"history", "logs", "log"}

# Pending WhatsApp prompts not seen in the transcript after this long are forgotten
PENDING_PROMPT_TTL_SECONDS = 3600

# Agents that report a session id to Herdr some seconds after starting
SESSION_AGENT_KINDS = {"claude", "agy", "codex", "hermes", "pi"}  # OpenCode reports it on the first prompt

# WhatsApp voice notes ("ptt") and audio files
VOICE_MEDIA_TYPES = ("ptt", "audio")

# Commands that also drop images still waiting to be sent
DISCARD_IMAGES_COMMANDS = {"stop", "cancel", "interrupt", "quit", "exit", "clear", "reset"}

# How far back a sync looks for the last message already sent, to recover a backlog
HISTORY_WINDOW = 200

# Pause before retrying a group whose last send failed (doubles on each failure)
SEND_BACKOFF_BASE_SECONDS = 15.0
SEND_BACKOFF_MAX_SECONDS = 300.0

# Time for a dialog to react to an answer before checking that it did
DIALOG_SETTLE_SECONDS = 1.5

# Claude writes the tool call of a dialog to its transcript a moment after showing it.
# Until then the dialog is held back, so it is sent once and with its full context.
DIALOG_CONTEXT_WAIT_SECONDS = 4.0

# Herdr may report an agent showing a dialog as idle (Claude's plan approval), so the screen
# is also checked for a while after every state change, and while a dialog is open
DIALOG_RECHECK_SECONDS = 15.0
