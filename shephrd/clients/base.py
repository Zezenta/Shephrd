"""
What every chat platform client (WhatsApp, Telegram, Discord) offers the coordinator.

A "group" is wherever one agent's conversation lives: a WhatsApp group, a Telegram forum
topic or a Discord channel. Its id is a string the client understands.
"""

import asyncio
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Callable

logger = logging.getLogger("shephrd.clients")


class SendStatus(Enum):
    """Outcome of a send. Only SENT is truthy."""

    SENT = "sent"
    NOT_SENT = "not_sent"  # surely not delivered: safe to send again
    UNKNOWN = "unknown"    # may have been delivered: sending again could duplicate it

    def __bool__(self) -> bool:
        return self is SendStatus.SENT


@dataclass
class ChunksResult:
    """Outcome of a chunked send. Truthy when no chunk is left to send."""

    done: int  # leading chunks that must not be sent again (delivered, or possibly delivered)
    total: int

    def __bool__(self) -> bool:
        return self.done >= self.total


# Receives an incoming message as the WhatsApp bridge describes it:
# {chatId, senderId, body, mediaType, mediaUrls, mime}. Returns whether Shephrd owns it.
MessageHandler = Callable[[dict], bool]


def surely_not_sent(error: BaseException) -> bool:
    """True when a failed HTTP request never reached the server, so sending again is safe."""
    import aiohttp

    if isinstance(error, aiohttp.ClientConnectorError):
        return True
    return isinstance(error, aiohttp.ClientOSError) and "write request body" in str(error)


class ChatClient:
    """Base for the platform clients. Subclasses implement the methods that raise."""

    platform = "chat"
    # Platforms where messages arrive by polling the client rather than through the webhook
    polls = False

    def __init__(self):
        self.on_message: MessageHandler | None = None

    async def send_message(self, chat_id: str, message: str, retries: int = 2) -> SendStatus:
        raise NotImplementedError

    async def send_typing(self, chat_id: str, status: str = "composing") -> bool:
        raise NotImplementedError

    async def create_community_group(self, subject: str, participants: list[str], community_jid: str) -> dict:
        """Creates an agent's group. Returns {"success": True, "group": {"id": ...}} or {"error": ...}."""
        raise NotImplementedError

    async def make_admin(self, chat_id: str, participants: list[str], community: bool = False) -> str:
        """Makes the human an admin of a group or of the community: "done", "later" (try
        again in a while) or "never" (the bot cannot, e.g. it is no longer admin there).
        Platforms where the human already owns the chats have nothing to do."""
        return "done"

    async def rename_group(self, chat_id: str, subject: str) -> bool:
        """Renames an agent's group, when its Herdr workspace is renamed. True if it worked."""
        return False

    async def get_groups(self) -> dict:
        """Existing groups, to reuse one with the same name: {"success": True, "groups": {id: {...}}}."""
        return {"success": True, "groups": {}}

    async def register_webhook(self, url: str) -> bool:
        """Starts receiving messages (the webhook for WhatsApp, polling elsewhere)."""
        raise NotImplementedError

    async def health_check(self) -> bool:
        raise NotImplementedError

    async def close(self):
        pass

    async def send_message_chunks(self, chat_id: str, chunks: list[str], delay: float = 0.5) -> ChunksResult:
        """Sends chunks in order, stopping at the first one that surely was not delivered.

        The caller can resume later with chunks[result.done:]. A chunk with an unknown
        outcome counts as done, because repeating it could duplicate it.
        """
        for idx, chunk in enumerate(chunks):
            status = await self.send_message(chat_id, chunk)
            if not status:
                if status is not SendStatus.UNKNOWN:
                    return ChunksResult(done=idx, total=len(chunks))
                logger.warning(f"Chunk {idx + 1}/{len(chunks)} to {chat_id} has an unknown outcome; not resending it.")
            if idx < len(chunks) - 1:
                await asyncio.sleep(delay)
        return ChunksResult(done=len(chunks), total=len(chunks))

    def _deliver(self, data: dict) -> bool:
        if not self.on_message:
            return False
        try:
            return bool(self.on_message(data))
        except Exception:
            logger.exception("Error handing an incoming message to Shephrd")
            return False


__all__ = ["ChatClient", "ChunksResult", "MessageHandler", "SendStatus"]
