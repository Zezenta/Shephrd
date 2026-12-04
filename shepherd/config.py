"""
Configuration settings for Shepherd Coordinator.

Personal identifiers (phone, LID, community) are read from the environment or
from a local env file (default ~/.config/herdr/shepherd.env), never from code.
"""

import os
import secrets
from urllib.parse import urlencode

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


# Where the agents' chats live: whatsapp (a community), telegram (a forum group) or discord (a server)
CHAT_PLATFORM = os.environ.get("SHEPHERD_PLATFORM", "whatsapp").strip().lower() or "whatsapp"
PLATFORM_NAMES = {"whatsapp": "WhatsApp", "telegram": "Telegram", "discord": "Discord"}
PLATFORM_NAME = PLATFORM_NAMES.get(CHAT_PLATFORM, CHAT_PLATFORM)

# Telegram: a bot that is an admin of a group with topics; one topic per agent
TELEGRAM_BOT_TOKEN = (
    os.environ.get("SHEPHERD_TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or ""
).strip()
TELEGRAM_CHAT_ID = os.environ.get("SHEPHERD_TELEGRAM_CHAT_ID", "").strip()
TELEGRAM_USER_ID = os.environ.get("SHEPHERD_TELEGRAM_USER_ID", "").strip()
TELEGRAM_API_URL = os.environ.get("SHEPHERD_TELEGRAM_API_URL", "https://api.telegram.org").rstrip("/")

# Discord: a bot in a server; one channel per agent, inside a category
DISCORD_BOT_TOKEN = (
    os.environ.get("SHEPHERD_DISCORD_BOT_TOKEN") or os.environ.get("DISCORD_BOT_TOKEN") or ""
).strip()
DISCORD_GUILD_ID = os.environ.get("SHEPHERD_DISCORD_GUILD_ID", "").strip()
DISCORD_CATEGORY_ID = os.environ.get("SHEPHERD_DISCORD_CATEGORY_ID", "").strip()
DISCORD_USER_ID = os.environ.get("SHEPHERD_DISCORD_USER_ID", "").strip()
DISCORD_API_URL = os.environ.get("SHEPHERD_DISCORD_API_URL", "https://discord.com/api/v10").rstrip("/")

# Files received on Telegram or Discord (voice notes, images), readable by this user only
MEDIA_DIR = os.path.expanduser(os.environ.get("SHEPHERD_MEDIA_DIR", "~/.cache/shepherd/media"))
# Received voice notes and images are deleted after this many days (0 keeps them)
MEDIA_RETENTION_DAYS = float(os.environ.get("SHEPHERD_MEDIA_RETENTION_DAYS", 7))

# Prefixes of sender and chat ids outside WhatsApp
PLATFORM_ID_PREFIXES = ("tg:", "dc:")


def bare_whatsapp_id(value: str) -> str:
    """'593...:12@s.whatsapp.net' -> '593...'; device suffix and domain removed.

    Telegram and Discord ids ("tg:123", "dc:456") are kept whole."""
    value = (value or "").strip()
    if value.startswith(PLATFORM_ID_PREFIXES):
        return value
    return value.split("@", 1)[0].split(":", 1)[0]


def is_group_chat(chat_id: str) -> bool:
    """True for the chats agents live in: WhatsApp groups, Telegram topics, Discord channels."""
    return bool(chat_id) and (chat_id.endswith("@g.us") or chat_id.startswith(PLATFORM_ID_PREFIXES))


# Only these senders may prompt agents or run commands (/sh included).
ALLOWED_SENDER_IDS = {
    bare_whatsapp_id(v)
    for v in [
        USER_PHONE, USER_LID, *os.environ.get("SHEPHERD_ALLOWED_SENDERS", "").split(","),
        f"tg:{TELEGRAM_USER_ID}" if TELEGRAM_USER_ID else "",
        f"dc:{DISCORD_USER_ID}" if DISCORD_USER_ID else "",
    ]
    if bare_whatsapp_id(v)
}

# Commands turned off on this machine, e.g. "sh" so no shell command can be run from the chat.
# Their aliases (run, exec) are turned off with them.
DISABLED_COMMANDS = {
    c.strip().lower().lstrip("/") for c in os.environ.get("SHEPHERD_DISABLED_COMMANDS", "").split(",") if c.strip()
}

# A URL, or unix:/path/to/bridge.sock when other users share the machine
BRIDGE_BASE_URL = os.environ.get("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:3100")
HERDR_SOCK_PATH = os.path.expanduser(os.environ.get("HERDR_SOCK_PATH", "~/.config/herdr/herdr.sock"))
CLAUDE_PROJECTS_DIR = os.path.join(
    os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR", "~/.claude")), "projects"
)
# Shepherd's own data: WhatsApp session, sockets, received media, the registry
DATA_DIR = os.path.expanduser(os.environ.get("SHEPHERD_DATA_DIR", "~/.local/share/shepherd"))
DEFAULT_REGISTRY_FILE = os.path.join(DATA_DIR, "registry.json")
# Where the registry was kept before: inside the code folder
LEGACY_REGISTRY_FILE = os.path.join(PROJECT_ROOT, "shepherd_registry.json")
REGISTRY_FILE = os.path.expanduser(
    os.environ.get("SHEPHERD_REGISTRY_FILE", DEFAULT_REGISTRY_FILE)
)

# Agents started in these directories never get a WhatsApp group (default: your home folder)
IGNORED_CWDS = {
    os.path.realpath(os.path.expanduser(p.strip()))
    for p in os.environ.get("SHEPHERD_IGNORED_CWDS", "~").split(",")
    if p.strip()
}

WEBHOOK_PORT = int(os.environ.get("SHEPHERD_WEBHOOK_PORT", 3150))
WEBHOOK_URL = os.environ.get("SHEPHERD_WEBHOOK_URL", f"http://127.0.0.1:{WEBHOOK_PORT}/webhook")

# Unix socket to listen on instead of the port; its folder must be private (0700)
WEBHOOK_SOCKET = os.path.expanduser(os.environ.get("SHEPHERD_WEBHOOK_SOCKET", "").strip())
if WEBHOOK_SOCKET:
    WEBHOOK_URL = "http://localhost/webhook"

WEBHOOK_TOKEN_FILE = os.path.expanduser(
    os.environ.get("SHEPHERD_WEBHOOK_TOKEN_FILE", "~/.config/herdr/shepherd_webhook.token")
)
_webhook_token: str | None = None


def get_webhook_token() -> str:
    """Secret the bridge must present to /webhook; generated on first use (mode 0600).

    SHEPHERD_WEBHOOK_TOKEN overrides the file.
    """
    global _webhook_token
    if _webhook_token:
        return _webhook_token
    token = os.environ.get("SHEPHERD_WEBHOOK_TOKEN", "").strip()
    if not token:
        try:
            with open(WEBHOOK_TOKEN_FILE, "r", encoding="utf-8") as f:
                token = f.read().strip()
        except FileNotFoundError:
            pass
    if not token:
        token = secrets.token_urlsafe(32)
        os.makedirs(os.path.dirname(WEBHOOK_TOKEN_FILE), exist_ok=True)
        fd = os.open(WEBHOOK_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token + "\n")
    _webhook_token = token
    return token


def authenticated_webhook_url() -> str:
    """Webhook URL handed to the bridge. It carries the token, so never log it."""
    separator = "&" if "?" in WEBHOOK_URL else "?"
    return f"{WEBHOOK_URL}{separator}{urlencode({'token': get_webhook_token()})}"


MAX_MESSAGE_CHUNK = int(os.environ.get("SHEPHERD_MAX_CHUNK", 3800))
TYPING_TIMEOUT_SECONDS = int(os.environ.get("SHEPHERD_TYPING_TIMEOUT", 180))
SYNC_INTERVAL_SECONDS = float(os.environ.get("SHEPHERD_SYNC_INTERVAL", 2.0))

# A starting agent reports its session a few seconds late. Until then its chat is unknown,
# so no group is created or reconnected for it during this time.
SESSION_WAIT_SECONDS = float(os.environ.get("SHEPHERD_SESSION_WAIT", 20))

# Images (and texts sent right after them) are grouped until this many quiet seconds pass
IMAGE_WAIT_SECONDS = float(os.environ.get("SHEPHERD_IMAGE_WAIT", 5))

# Voice notes: the providers with a key, in order, then the local models
OPENAI_API_KEY = (os.environ.get("SHEPHERD_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
OPENAI_BASE_URL = os.environ.get("SHEPHERD_OPENAI_BASE_URL", "https://api.openai.com/v1")
STT_OPENAI_MODEL = os.environ.get("SHEPHERD_STT_OPENAI_MODEL", "whisper-1")
STT_OPENAI_TIMEOUT_SECONDS = float(os.environ.get("SHEPHERD_STT_OPENAI_TIMEOUT", 60))

# Other voice providers. Each one is used when its key is set; SHEPHERD_STT_PROVIDERS sets
# the order (e.g. "groq,openai,local"). "local" is always tried last unless left out on purpose.
STT_PROVIDER_ORDER = ["openai", "groq", "mistral", "deepgram", "elevenlabs", "assemblyai", "gemini"]
_STT_KEY_NAMES = {
    "openai": [],  # OPENAI_API_KEY above
    "groq": ["SHEPHERD_GROQ_API_KEY", "GROQ_API_KEY"],
    "mistral": ["SHEPHERD_MISTRAL_API_KEY", "MISTRAL_API_KEY"],
    "deepgram": ["SHEPHERD_DEEPGRAM_API_KEY", "DEEPGRAM_API_KEY"],
    "elevenlabs": ["SHEPHERD_ELEVENLABS_API_KEY", "ELEVENLABS_API_KEY"],
    "assemblyai": ["SHEPHERD_ASSEMBLYAI_API_KEY", "ASSEMBLYAI_API_KEY"],
    "gemini": ["SHEPHERD_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"],
}
STT_DEFAULT_MODELS = {
    "openai": "whisper-1",
    "groq": "whisper-large-v3-turbo",
    "mistral": "voxtral-mini-latest",
    "deepgram": "nova-3",
    "elevenlabs": "scribe_v2",
    "assemblyai": "",  # the account's default model
    "gemini": "gemini-2.5-flash",
}


def stt_key(provider: str) -> str:
    if provider == "openai":
        return OPENAI_API_KEY
    return next((os.environ[n].strip() for n in _STT_KEY_NAMES.get(provider, []) if os.environ.get(n, "").strip()), "")


def stt_model(provider: str) -> str:
    if provider == "openai":
        return STT_OPENAI_MODEL
    return os.environ.get(f"SHEPHERD_STT_{provider.upper()}_MODEL", STT_DEFAULT_MODELS.get(provider, "")).strip()


STT_PROVIDERS = [
    p.strip().lower() for p in os.environ.get("SHEPHERD_STT_PROVIDERS", "").split(",") if p.strip()
] or [*STT_PROVIDER_ORDER, "local"]
STT_TIMEOUT_SECONDS = float(os.environ.get("SHEPHERD_STT_TIMEOUT", os.environ.get("SHEPHERD_STT_OPENAI_TIMEOUT", 60)))

STT_LOCAL_MODELS = [
    m.strip() for m in os.environ.get("SHEPHERD_STT_LOCAL_MODELS", "large-v3-turbo,small").split(",") if m.strip()
]
STT_LOCAL_TIMEOUT_SECONDS = float(os.environ.get("SHEPHERD_STT_LOCAL_TIMEOUT", 600))
STT_LANGUAGE = os.environ.get("SHEPHERD_STT_LANGUAGE", "").strip()  # e.g. "es"; empty detects it
# Vocabulary hint, so technical words in a Spanish voice note are spelled correctly
STT_PROMPT = os.environ.get(
    "SHEPHERD_STT_PROMPT",
    "commit, push, pull request, branch, merge, deploy, tests, bug, script, backend, frontend",
)

LOG_LEVEL = os.environ.get("SHEPHERD_LOG_LEVEL", "INFO").upper()
LOG_FILE = os.path.expanduser(os.environ.get("SHEPHERD_LOG_FILE", "~/.config/herdr/shepherd.log"))


def config_problems() -> list[str]:
    """What is missing for the chosen platform to work, as messages for the log."""
    problems = []
    if CHAT_PLATFORM == "whatsapp":
        if not (USER_PHONE or USER_LID):
            problems.append("SHEPHERD_USER_PHONE / SHEPHERD_USER_LID are not set: every message will be ignored")
        if not COMMUNITY_JID:
            problems.append("SHEPHERD_COMMUNITY_JID is not set: new groups cannot be created")
    elif CHAT_PLATFORM == "telegram":
        for name, value in [("SHEPHERD_TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN),
                            ("SHEPHERD_TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID),
                            ("SHEPHERD_TELEGRAM_USER_ID", TELEGRAM_USER_ID)]:
            if not value:
                problems.append(f"{name} is not set")
    elif CHAT_PLATFORM == "discord":
        for name, value in [("SHEPHERD_DISCORD_BOT_TOKEN", DISCORD_BOT_TOKEN),
                            ("SHEPHERD_DISCORD_GUILD_ID", DISCORD_GUILD_ID),
                            ("SHEPHERD_DISCORD_USER_ID", DISCORD_USER_ID)]:
            if not value:
                problems.append(f"{name} is not set")
    else:
        problems.append(f"SHEPHERD_PLATFORM={CHAT_PLATFORM!r} is not whatsapp, telegram or discord")
    return problems


def media_dirs() -> list[str]:
    """Folders holding media Shepherd received: its own and the bridge's caches."""
    cache = os.path.join(DATA_DIR, "cache")
    return [MEDIA_DIR, *(os.path.join(cache, sub) for sub in ("images", "documents", "audio"))]


def migrate_legacy_registry() -> str | None:
    """Moves the registry out of the code folder, where older versions kept it.

    Only when the default location is in use and still empty. Returns the new path if moved.
    """
    if os.environ.get("SHEPHERD_REGISTRY_FILE") or REGISTRY_FILE != DEFAULT_REGISTRY_FILE:
        return None
    if os.path.exists(REGISTRY_FILE) or not os.path.isfile(LEGACY_REGISTRY_FILE):
        return None
    import shutil

    os.makedirs(os.path.dirname(REGISTRY_FILE), mode=0o700, exist_ok=True)
    shutil.move(LEGACY_REGISTRY_FILE, REGISTRY_FILE)
    os.chmod(REGISTRY_FILE, 0o600)
    return REGISTRY_FILE
