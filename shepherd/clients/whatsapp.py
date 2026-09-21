import asyncio
import logging
import time
import aiohttp

logger = logging.getLogger("shepherd.clients.whatsapp")


class WhatsAppClient:
    """Client for calling the WhatsApp bridge endpoints using aiohttp."""

    def __init__(self, base_url: str, min_send_interval: float = 0.35):
        self.base_url = base_url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None
        self._send_lock = asyncio.Lock()
        self._last_send_time = 0.0
        self._min_send_interval = min_send_interval

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15, connect=5)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    async def _post_json(self, endpoint: str, body: dict) -> dict:
        url = f"{self.base_url}{endpoint}"
        try:
            session = await self.get_session()
            async with session.post(url, json=body) as resp:
                if resp.status == 200:
                    return await resp.json()
                text = await resp.text()
                logger.warning(f"POST {url} returned {resp.status}: {text[:100]}")
                return {"error": f"HTTP {resp.status}: {text}", "status": resp.status}
        except Exception as e:
            logger.error(f"HTTP request to bridge failed ({url}): {e}")
            return {"error": str(e)}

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
        res = await self._post_json("/shepherd/webhook", {"url": url})
        return res.get("success", False)

    async def create_community_group(self, subject: str, participants: list[str], community_jid: str) -> dict:
        return await self._post_json("/community/create-group", {
            "subject": subject,
            "participants": participants,
            "communityJid": community_jid,
        })

    async def send_message(self, chat_id: str, message: str, retries: int = 2) -> bool:
        """Sends a message with sequential locking and rate-limiting to prevent flood bans."""
        async with self._send_lock:
            # Enforce minimum spacing between outgoing messages
            now = time.monotonic()
            elapsed = now - self._last_send_time
            if elapsed < self._min_send_interval:
                await asyncio.sleep(self._min_send_interval - elapsed)

            for attempt in range(retries + 1):
                res = await self._post_json("/send", {"chatId": chat_id, "message": message})
                self._last_send_time = time.monotonic()
                if res.get("success"):
                    return True

                status = res.get("status")
                # If rate limited (HTTP 429) or bridge busy, apply exponential backoff
                backoff = 2.0 * (attempt + 1) if status == 429 else 1.0 * (attempt + 1)
                if attempt < retries:
                    logger.warning(f"send_message to {chat_id} failed (attempt {attempt + 1}/{retries + 1}), retrying in {backoff}s...")
                    await asyncio.sleep(backoff)

            return False

    async def send_message_chunks(self, chat_id: str, chunks: list[str], delay: float = 0.5) -> bool:
        """Dispatches a list of message chunks sequentially with delay spacing."""
        all_ok = True
        for idx, chunk in enumerate(chunks):
            ok = await self.send_message(chat_id, chunk)
            if not ok:
                all_ok = False
            if idx < len(chunks) - 1:
                await asyncio.sleep(delay)
        return all_ok

    async def send_typing(self, chat_id: str, status: str = "composing") -> bool:
        res = await self._post_json("/typing", {"chatId": chat_id, "status": status})
        return res.get("success", False)

    async def get_groups(self) -> dict:
        return await self._get_json("/groups")

    async def health_check(self) -> bool:
        """Checks if the WhatsApp Bridge server is alive and responding."""
        try:
            res = await self._get_json("/health")
            if res.get("success") or res.get("status") in ("ok", "healthy"):
                return True
            groups_res = await self._get_json("/groups")
            return groups_res.get("success", False) or "groups" in groups_res
        except Exception:
            return False
