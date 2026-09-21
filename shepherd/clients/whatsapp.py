"""
Asynchronous WhatsApp bridge HTTP client using aiohttp.
"""

import asyncio
import logging
import aiohttp

logger = logging.getLogger("shepherd.clients.whatsapp")


class WhatsAppClient:
    """Client for calling the WhatsApp bridge endpoints using aiohttp."""

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None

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
                return {"error": f"HTTP {resp.status}: {text}"}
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
                return {"error": f"HTTP {resp.status}: {text}"}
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
        for attempt in range(retries + 1):
            res = await self._post_json("/send", {"chatId": chat_id, "message": message})
            if res.get("success"):
                return True
            if attempt < retries:
                await asyncio.sleep(1.5 * (attempt + 1))
        return False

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
