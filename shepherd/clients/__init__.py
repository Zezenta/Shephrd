"""
Clients for Herdr and for the chat platforms (WhatsApp bridge, Telegram, Discord).
"""

from shepherd.clients.base import ChatClient, ChunksResult, SendStatus
from shepherd.clients.herdr import HerdrClient
from shepherd.clients.whatsapp import WhatsAppClient


def make_chat_client(bridge_base_url: str) -> ChatClient:
    """The client of the platform chosen with SHEPHERD_PLATFORM."""
    from shepherd import config

    if config.CHAT_PLATFORM == "telegram":
        from shepherd.clients.telegram import TelegramClient

        return TelegramClient(config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID)
    if config.CHAT_PLATFORM == "discord":
        from shepherd.clients.discord import DiscordClient

        return DiscordClient(config.DISCORD_BOT_TOKEN, config.DISCORD_GUILD_ID, config.DISCORD_CATEGORY_ID)
    if config.CHAT_PLATFORM != "whatsapp":
        raise ValueError(f"Unknown SHEPHERD_PLATFORM {config.CHAT_PLATFORM!r}: use whatsapp, telegram or discord")
    return WhatsAppClient(bridge_base_url)


__all__ = ["ChatClient", "ChunksResult", "HerdrClient", "SendStatus", "WhatsAppClient", "make_chat_client"]
