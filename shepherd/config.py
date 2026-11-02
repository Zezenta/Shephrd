"""
Configuration settings for Shepherd Coordinator.

Personal identifiers (phone, LID, community) are read from the environment or
from a local env file (default ~/.config/herdr/shepherd.env), never from code.
"""

import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_env_file(path: str) -> None:
    """Loads KEY=VALUE lines into os.environ without overriding variables already set."""
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export "):].strip()
                value = value.strip().strip('"').strip("'")
                if key:
                    os.environ.setdefault(key, value)
    except OSError:
        pass


ENV_FILE = os.path.expanduser(os.environ.get("SHEPHERD_ENV_FILE", "~/.config/herdr/shepherd.env"))
_load_env_file(ENV_FILE)

COMMUNITY_JID = os.environ.get("SHEPHERD_COMMUNITY_JID", "")
USER_PHONE = os.environ.get("SHEPHERD_USER_PHONE", "")
USER_LID = os.environ.get("SHEPHERD_USER_LID", "")


def bare_whatsapp_id(value: str) -> str:
    """'593...:12@s.whatsapp.net' -> '593...'; device suffix and domain removed."""
    return (value or "").strip().split("@", 1)[0].split(":", 1)[0]


# Only these senders may prompt agents or run commands (/sh included).
ALLOWED_SENDER_IDS = {
    bare_whatsapp_id(v)
    for v in [USER_PHONE, USER_LID, *os.environ.get("SHEPHERD_ALLOWED_SENDERS", "").split(",")]
    if bare_whatsapp_id(v)
}

BRIDGE_BASE_URL = os.environ.get("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:3100")
HERDR_SOCK_PATH = os.path.expanduser(os.environ.get("HERDR_SOCK_PATH", "~/.config/herdr/herdr.sock"))
CLAUDE_PROJECTS_DIR = os.path.join(
    os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR", "~/.claude")), "projects"
)
REGISTRY_FILE = os.path.expanduser(
    os.environ.get("SHEPHERD_REGISTRY_FILE", os.path.join(PROJECT_ROOT, "shepherd_registry.json"))
)

# Agents started in these directories never get a WhatsApp group (default: your home folder)
IGNORED_CWDS = {
    os.path.realpath(os.path.expanduser(p.strip()))
    for p in os.environ.get("SHEPHERD_IGNORED_CWDS", "~").split(",")
    if p.strip()
}

WEBHOOK_PORT = int(os.environ.get("SHEPHERD_WEBHOOK_PORT", 3150))
WEBHOOK_URL = os.environ.get("SHEPHERD_WEBHOOK_URL", f"http://127.0.0.1:{WEBHOOK_PORT}/webhook")

MAX_MESSAGE_CHUNK = int(os.environ.get("SHEPHERD_MAX_CHUNK", 3800))
TYPING_TIMEOUT_SECONDS = int(os.environ.get("SHEPHERD_TYPING_TIMEOUT", 180))
SYNC_INTERVAL_SECONDS = float(os.environ.get("SHEPHERD_SYNC_INTERVAL", 2.0))

LOG_LEVEL = os.environ.get("SHEPHERD_LOG_LEVEL", "INFO").upper()
LOG_FILE = os.path.expanduser(os.environ.get("SHEPHERD_LOG_FILE", "~/.config/herdr/shepherd.log"))
