import asyncio
import logging
import time

import aiohttp

from shephrd.clients.base import ChatClient, ChunksResult, SendStatus
from shephrd.config import WEBHOOK_SOCKET

logger = logging.getLogger("shephrd.clients.whatsapp")

# The bridge gives up on a send after 60s. Waiting longer than that gets a definite
# answer instead of a local timeout that leaves the outcome unknown.
SEND_TIMEOUT_SECONDS = 70


class WhatsAppClient(ChatClient):
    """Client for calling the WhatsApp bridge endpoints using aiohttp."""

    platform = "whatsapp"

    def __init__(self, base_url: str, min_send_interval: float = 0.35):
        super().__init__()
        # unix:/path/to/bridge.sock, or a plain URL
        self._socket_path = base_url.removeprefix("unix:") if base_url.startswith("unix:") else None
        self.base_url = "http://localhost" if self._socket_path else base_url.rstrip("/")
        self._webhook_path = "/shephrd/webhook"
        self._session: aiohttp.ClientSession | None = None
        self._send_lock = asyncio.Lock()
        self._last_send_time = 0.0
        self._min_send_interval = min_send_interval

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15, connect=5)
            connector = aiohttp.UnixConnector(path=self._socket_path) if self._socket_path else None
            self._session = aiohttp.ClientSession(timeout=timeout, connector=connector)
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    async def _post_json(self, endpoint: str, body: dict, timeout: float | None = None) -> dict:
        """POSTs JSON to the bridge.

        Error results carry `retryable`: True only when the bridge surely did not
        act on the request (connection refused, 429, 502-504). A timeout may mean
        the bridge already sent the message, so retrying it could duplicate it.
        """
        url = f"{self.base_url}{endpoint}"
        try:
            session = await self.get_session()
            kwargs = {"timeout": aiohttp.ClientTimeout(total=timeout, connect=5)} if timeout else {}
            async with session.post(url, json=body, **kwargs) as resp:
                if resp.status == 200:
                    return await resp.json()
                text = await resp.text()
                logger.warning(f"POST {url} returned {resp.status}: {text[:100]}")
                return {
                    "error": f"HTTP {resp.status}: {text}",
                    "status": resp.status,
                    "retryable": resp.status in (429, 502, 503, 504),
                }
        except aiohttp.ClientConnectorError as e:
            logger.error(f"Bridge unreachable ({url}): {e}")
            return {"error": str(e), "retryable": True}
        except Exception as e:
            logger.error(f"HTTP request to bridge failed ({url}): {e!r}")
            return {"error": str(e) or repr(e), "retryable": False}

    async def _get_json(self, endpoint: str) -> dict:
        url = f"{self.base_url}{endpoint}"
        try:
            session = await self.get_session()
            async with session.get(url) as resp:
                if resp.status == 200:
                    return await resp.json()
                text = await resp.text()
                logger.warning(f"GET {url} returned {resp.status}: {text[:100]}")
                return {"error": f"HTTP {resp.status}: {text}", "status": resp.status}
        except Exception as e:
            logger.error(f"HTTP request to bridge failed ({url}): {e}")
            return {"error": str(e)}

    async def register_webhook(self, url: str) -> bool:
        body = {"url": url}
        if WEBHOOK_SOCKET:
            body["socketPath"] = WEBHOOK_SOCKET
        res = await self._post_json(self._webhook_path, body)
        if res.get("status") == 404 and self._webhook_path == "/shephrd/webhook":
            # A bridge from before the rename: use its path from now on
            self._webhook_path = "/shepherd/webhook"
            res = await self._post_json(self._webhook_path, body)
        return res.get("success", False)

    async def create_community_group(self, subject: str, participants: list[str], community_jid: str) -> dict:
        return await self._post_json("/community/create-group", {
            "subject": subject,
            "participants": participants,
            "communityJid": community_jid,
        })

    async def make_admin(self, chat_id: str, participants: list[str], community: bool = False) -> str:
        res = await self._post_json("/groups/promote", {
            "groupJid": chat_id, "participants": participants, "community": community,
        })
        if res.get("success"):
            return "done"
        error = str(res.get("error") or "")
        # The bot is not an admin there any more, or the group is gone
        if any(word in error for word in ("forbidden", "item-not-found", "not-authorized")):
            return "never"
        return "later"

    async def rename_group(self, chat_id: str, subject: str) -> bool:
        res = await self._post_json("/groups/subject", {"groupJid": chat_id, "subject": subject})
        return bool(res.get("success"))

    async def send_message(self, chat_id: str, message: str, retries: int = 2) -> SendStatus:
        """Sends a message with sequential locking and rate-limiting to prevent flood bans."""
        async with self._send_lock:
            # Enforce minimum spacing between outgoing messages
            now = time.monotonic()
            elapsed = now - self._last_send_time
            if elapsed < self._min_send_interval:
                await asyncio.sleep(self._min_send_interval - elapsed)

            for attempt in range(retries + 1):
                res = await self._post_json(
                    "/send", {"chatId": chat_id, "message": message}, timeout=SEND_TIMEOUT_SECONDS
                )
                self._last_send_time = time.monotonic()
                if res.get("success"):
                    return SendStatus.SENT

                if not res.get("retryable"):
                    logger.warning(f"send_message to {chat_id} failed without safe retry: {res.get('error')}")
                    return self._failure_status(res)

                status = res.get("status")
                # If rate limited (HTTP 429) or bridge busy, apply exponential backoff
                backoff = 2.0 * (attempt + 1) if status == 429 else 1.0 * (attempt + 1)
                if attempt < retries:
                    logger.warning(f"send_message to {chat_id} failed (attempt {attempt + 1}/{retries + 1}), retrying in {backoff}s...")
                    await asyncio.sleep(backoff)

            return SendStatus.NOT_SENT

    @staticmethod
    def _failure_status(res: dict) -> SendStatus:
        """Classifies a failed /send that is not worth retrying right away."""
        status = res.get("status")
        timed_out = "timed out" in str(res.get("error", "")).lower()
        if status is None or (status >= 500 and timed_out):
            return SendStatus.UNKNOWN
        return SendStatus.NOT_SENT

    async def send_typing(self, chat_id: str, status: str = "composing") -> bool:
        res = await self._post_json("/typing", {"chatId": chat_id, "status": status})
        return res.get("success", False)

    async def get_groups(self) -> dict:
        return await self._get_json("/groups")

    async def health_check(self) -> bool:
        """Checks that the bridge answers and its WhatsApp session is connected."""
        try:
            res = await self._get_json("/health")
        except Exception:
            return False
        if "error" in res:
            return False
        return res.get("status") in ("ok", "healthy", "connected") or res.get("success") is True


__all__ = ["ChunksResult", "SendStatus", "WhatsAppClient"]
