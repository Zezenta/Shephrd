"""
Configuration settings for Shepherd Coordinator.
"""

import os

COMMUNITY_JID = os.environ.get("SHEPHERD_COMMUNITY_JID", "120363000000000008@g.us")
USER_PHONE = os.environ.get("SHEPHERD_USER_PHONE", "15550000001@s.whatsapp.net")
USER_LID = os.environ.get("SHEPHERD_USER_LID", "10000000000001@lid")

BRIDGE_BASE_URL = os.environ.get("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:3100")
HERDR_SOCK_PATH = os.path.expanduser(os.environ.get("HERDR_SOCK_PATH", "~/.config/herdr/herdr.sock"))
REGISTRY_FILE = os.path.expanduser(
    os.environ.get("SHEPHERD_REGISTRY_FILE", "~/Desktop/Coding/herdr-whatsapp/shepherd_registry.json")
)

WEBHOOK_PORT = int(os.environ.get("SHEPHERD_WEBHOOK_PORT", 3150))
WEBHOOK_URL = os.environ.get("SHEPHERD_WEBHOOK_URL", f"http://127.0.0.1:{WEBHOOK_PORT}/webhook")

MAX_MESSAGE_CHUNK = int(os.environ.get("SHEPHERD_MAX_CHUNK", 3800))
TYPING_TIMEOUT_SECONDS = int(os.environ.get("SHEPHERD_TYPING_TIMEOUT", 180))
SYNC_INTERVAL_SECONDS = float(os.environ.get("SHEPHERD_SYNC_INTERVAL", 2.0))

LOG_LEVEL = os.environ.get("SHEPHERD_LOG_LEVEL", "INFO").upper()
LOG_FILE = os.path.expanduser(os.environ.get("SHEPHERD_LOG_FILE", "~/.config/herdr/shepherd.log"))
