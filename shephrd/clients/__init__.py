"""
Clients for Herdr and for the chat platforms (WhatsApp bridge, Telegram, Discord).
"""

from shephrd.clients.base import ChatClient, ChunksResult, SendStatus
from shephrd.clients.herdr import HerdrClient
from shephrd.clients.whatsapp import WhatsAppClient


def make_chat_client(bridge_base_url: str) -> ChatClient:
    """The client of the platform chosen with SHEPHRD_PLATFORM."""
    from shephrd import config

    if config.CHAT_PLATFORM == "telegram":
        from shephrd.clients.telegram import TelegramClient

        return TelegramClient(config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID)
    if config.CHAT_PLATFORM == "discord":
        from shephrd.clients.discord import DiscordClient

        return DiscordClient(config.DISCORD_BOT_TOKEN, config.DISCORD_GUILD_ID, config.DISCORD_CATEGORY_ID)
    if config.CHAT_PLATFORM != "whatsapp":
        raise ValueError(f"Unknown SHEPHRD_PLATFORM {config.CHAT_PLATFORM!r}: use whatsapp, telegram or discord")
    return WhatsAppClient(bridge_base_url)


__all__ = ["ChatClient", "ChunksResult", "HerdrClient", "SendStatus", "WhatsAppClient", "make_chat_client"]
