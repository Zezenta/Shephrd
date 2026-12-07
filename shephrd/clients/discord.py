"""
Discord client: one text channel per agent, inside a category of a server the bot is in.

Messages are sent with the REST API and received over the Gateway (a WebSocket the client
keeps open and resumes after a disconnect). Chat ids look like "dc:<channel id>".
"""

import asyncio
import logging
import os
import random
import re
import time

import aiohttp

from shephrd.chat_format import whatsapp_to_discord
from shephrd.clients.base import ChatClient, SendStatus, surely_not_sent
from shephrd.config import DISCORD_API_URL, MEDIA_DIR
from shephrd.utils import chunk_markdown

logger = logging.getLogger("shephrd.clients.discord")

USER_AGENT = "DiscordBot (https://github.com/Zezenta/Shephrd, 0.1)"
MAX_MESSAGE_CHARS = 2000
CHUNK_CHARS = 1900  # room for the closing of a code block
MAX_CHANNEL_NAME = 100
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 30
MAX_RETRY_AFTER_SECONDS = 60

# Gateway intents: servers, their messages, and the text of those messages (privileged:
# enable "Message Content Intent" for the bot in the Developer Portal)
INTENTS = (1 << 0) | (1 << 9) | (1 << 15)
VOICE_MESSAGE_FLAG = 1 << 13


def channel_chat_id(channel_id: str | int) -> str:
    return f"dc:{channel_id}"


def channel_name(subject: str) -> str:
    """A valid text channel name for a group title: lowercase words joined by dashes."""
    name = re.sub(r"[^\w]+", "-", subject.lower(), flags=re.UNICODE).strip("-_")
    return (name or "agent")[:MAX_CHANNEL_NAME]


class DiscordClient(ChatClient):
    platform = "discord"
    polls = True

    def __init__(self, token: str, guild_id: str, category_id: str = "", api_url: str = DISCORD_API_URL,
                 media_dir: str = MEDIA_DIR, min_send_interval: float = 0.3):
        super().__init__()
        self.token = token
        self.guild_id = str(guild_id)
        self.category_id = str(category_id or "")
        self.api_url = api_url.rstrip("/")
        self.media_dir = media_dir
        self._session: aiohttp.ClientSession | None = None
        self._send_lock = asyncio.Lock()
        self._last_send_time = 0.0
        self._min_send_interval = min_send_interval
        self._gateway_task: asyncio.Task | None = None
        self._session_id: str | None = None
        self._resume_url: str | None = None
        self._seq: int | None = None
        self.bot_user_id: str | None = None
        self.connected = False

    # --- HTTP ------------------------------------------------------------------

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={
                "Authorization": f"Bot {self.token}",
                "User-Agent": USER_AGENT,
            })
        return self._session

    async def close(self):
        if self._gateway_task:
            self._gateway_task.cancel()
            await asyncio.gather(self._gateway_task, return_exceptions=True)
            self._gateway_task = None
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request(self, method: str, path: str, body: dict | None = None,
                       timeout: float = REQUEST_TIMEOUT_SECONDS) -> tuple[int, dict | list]:
        """Calls the REST API once. Raises aiohttp/asyncio errors."""
        session = await self._get_session()
        async with session.request(
            method, f"{self.api_url}{path}", json=body,
            timeout=aiohttp.ClientTimeout(total=timeout, connect=10),
        ) as resp:
            try:
                data = await resp.json(content_type=None)
            except Exception:
                data = {}
            return resp.status, data if data is not None else {}

    # --- Sending ---------------------------------------------------------------

    async def send_message(self, chat_id: str, message: str, retries: int = 2) -> SendStatus:
        channel = chat_id.removeprefix("dc:")
        parts = chunk_markdown(whatsapp_to_discord(message), max_chunk=CHUNK_CHARS) or [""]
        for index, part in enumerate(parts):
            status = await self._send_one(channel, part[:MAX_MESSAGE_CHARS], retries)
            if not status:
                # Part of the message is already in the channel: sending it again would repeat it
                return status if index == 0 else SendStatus.UNKNOWN
        return SendStatus.SENT

    async def _send_one(self, channel: str, content: str, retries: int) -> SendStatus:
        body = {"content": content, "allowed_mentions": {"parse": []}}
        async with self._send_lock:
            for attempt in range(retries + 1):
                wait = self._min_send_interval - (time.monotonic() - self._last_send_time)
                if wait > 0:
                    await asyncio.sleep(wait)
                try:
                    status, data = await self._request("POST", f"/channels/{channel}/messages", body)
                except (asyncio.TimeoutError, aiohttp.ClientError) as e:
                    if surely_not_sent(e):
                        logger.warning(f"Discord unreachable sending to {channel}: {e!r}")
                        return SendStatus.NOT_SENT
                    logger.warning(f"Discord send to {channel} has an unknown outcome: {e!r}")
                    return SendStatus.UNKNOWN
                finally:
                    self._last_send_time = time.monotonic()

                if status in (200, 201):
                    return SendStatus.SENT
                if status == 429 and attempt < retries:
                    retry_after = data.get("retry_after", 2) if isinstance(data, dict) else 2
                    await asyncio.sleep(min(float(retry_after), MAX_RETRY_AFTER_SECONDS))
                    continue
                if status >= 500 and attempt < retries:
                    await asyncio.sleep(1.0 * (attempt + 1))
                    continue
                message = data.get("message") if isinstance(data, dict) else ""
                logger.warning(f"Discord refused a message to {channel}: {status} {message}")
                return SendStatus.NOT_SENT
        return SendStatus.NOT_SENT

    async def send_typing(self, chat_id: str, status: str = "composing") -> bool:
        if status != "composing":
            return True  # the indicator stops by itself, or when the message arrives
        try:
            code, _ = await self._request("POST", f"/channels/{chat_id.removeprefix('dc:')}/typing", timeout=10)
            return code in (200, 204)
        except (asyncio.TimeoutError, aiohttp.ClientError):
            return False

    async def create_community_group(self, subject: str, participants: list[str], community_jid: str) -> dict:
        body = {"name": channel_name(subject), "type": 0, "topic": subject[:1024]}
        try:
            if self.category_id:
                body["parent_id"] = self.category_id
                # The category is private (only you and the bot): its channels must be too
                status, category = await self._request("GET", f"/channels/{self.category_id}")
                if status != 200 or not isinstance(category, dict):
                    return {"error": f"Could not read the category: HTTP {status}"}
                body["permission_overwrites"] = category.get("permission_overwrites") or []
            status, data = await self._request("POST", f"/guilds/{self.guild_id}/channels", body)
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            return {"error": str(e)}
        if status not in (200, 201) or not isinstance(data, dict) or "id" not in data:
            return {"error": f"HTTP {status}: {data.get('message') if isinstance(data, dict) else data}"}
        return {"success": True, "group": {"id": channel_chat_id(data["id"]), "subject": subject}}

    async def rename_group(self, chat_id: str, subject: str) -> bool:
        body = {"name": channel_name(subject), "topic": subject[:1024]}
        try:
            status, _ = await self._request("PATCH", f"/channels/{chat_id.removeprefix('dc:')}", body)
        except (asyncio.TimeoutError, aiohttp.ClientError):
            return False
        return status == 200

    async def health_check(self) -> bool:
        if self._gateway_task and not self.connected:
            return False
        try:
            status, data = await self._request("GET", "/users/@me", timeout=10)
        except (asyncio.TimeoutError, aiohttp.ClientError):
            return False
        if status == 200 and isinstance(data, dict):
            self.bot_user_id = data.get("id")
            return True
        return False

    # --- Receiving -------------------------------------------------------------

    async def register_webhook(self, url: str) -> bool:
        """Discord has no webhook here: this opens the Gateway connection, once."""
        if self._gateway_task is None or self._gateway_task.done():
            self._gateway_task = asyncio.create_task(self._gateway_forever())
        return True

    async def _gateway_url(self) -> str:
        if self._resume_url and self._session_id:
            return self._resume_url
        status, data = await self._request("GET", "/gateway/bot", timeout=15)
        if status != 200 or not isinstance(data, dict) or "url" not in data:
            raise ConnectionError(f"GET /gateway/bot answered {status}")
        return data["url"]

    async def _gateway_forever(self):
        failures = 0
        while True:
            try:
                url = await self._gateway_url()
                session = await self._get_session()
                async with session.ws_connect(f"{url}/?v=10&encoding=json", heartbeat=None, max_msg_size=0) as ws:
                    failures = 0 if await self._run_gateway(ws) else failures + 1
            except asyncio.CancelledError:
                raise
            except Exception as e:
                failures += 1
                logger.warning(f"Discord Gateway connection failed: {e!r}")
            self.connected = False
            await asyncio.sleep(min(2 ** failures, 60) * random.uniform(0.8, 1.2))

    async def _run_gateway(self, ws: aiohttp.ClientWebSocketResponse) -> bool:
        """Runs one Gateway connection until it closes. True if it got as far as receiving events."""
        hello = await ws.receive_json(timeout=30)
        interval = hello["d"]["heartbeat_interval"] / 1000
        acked = True

        async def heartbeat():
            nonlocal acked
            await asyncio.sleep(interval * random.random())
            while True:
                if not acked:
                    # A connection without acknowledgements is dead: reconnect and resume
                    await ws.close(code=4000)
                    return
                acked = False
                await ws.send_json({"op": 1, "d": self._seq})
                await asyncio.sleep(interval)

        beat = asyncio.create_task(heartbeat())
        received = False
        try:
            if self._session_id:
                await ws.send_json({"op": 6, "d": {"token": self.token, "session_id": self._session_id, "seq": self._seq}})
            else:
                await self._identify(ws)
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    break
                payload = msg.json()
                op, data = payload.get("op"), payload.get("d")
                if payload.get("s") is not None:
                    self._seq = payload["s"]
                if op == 11:
                    acked = True
                elif op == 1:
                    await ws.send_json({"op": 1, "d": self._seq})
                elif op == 7:
                    break  # Discord asks to reconnect and resume
                elif op == 9:
                    # Invalid session: resumable or not, as Discord says
                    if not data:
                        self._session_id = self._resume_url = None
                        self._seq = None
                    await asyncio.sleep(random.uniform(1, 5))
                    break
                elif op == 0:
                    received = True
                    await self._dispatch(payload.get("t"), data or {})
        finally:
            beat.cancel()
            await asyncio.gather(beat, return_exceptions=True)
            self.connected = False
        code = ws.close_code
        if code in (4004, 4010, 4011, 4012, 4013, 4014):
            # Not recoverable by reconnecting: wrong token, intents not allowed...
            hint = " Enable 'Message Content Intent' for the bot." if code in (4013, 4014) else ""
            logger.error(f"Discord closed the Gateway with code {code}.{hint}")
            await asyncio.sleep(300)
        return received

    async def _identify(self, ws: aiohttp.ClientWebSocketResponse):
        await ws.send_json({"op": 2, "d": {
            "token": self.token,
            "intents": INTENTS,
            "properties": {"os": "linux", "browser": "shephrd", "device": "shephrd"},
        }})

    async def _dispatch(self, event: str | None, data: dict):
        if event == "READY":
            self._session_id = data.get("session_id")
            self._resume_url = data.get("resume_gateway_url")
            self.bot_user_id = (data.get("user") or {}).get("id")
            self.connected = True
            logger.info("Connected to the Discord Gateway.")
        elif event == "RESUMED":
            self.connected = True
            logger.info("Resumed the Discord Gateway session.")
        elif event == "MESSAGE_CREATE":
            event_data = await self._event(data)
            if event_data:
                self._deliver(event_data)

    async def _event(self, message: dict) -> dict | None:
        """A Discord message in the shape of a WhatsApp bridge event, or None to skip it."""
        author = message.get("author") or {}
        if str(message.get("guild_id")) != self.guild_id or author.get("bot") or message.get("webhook_id"):
            return None
        data = {
            "chatId": channel_chat_id(message.get("channel_id")),
            "senderId": f"dc:{author.get('id')}",
            "body": message.get("content") or "",
            "messageId": str(message.get("id")),
        }
        attachment = next(iter(message.get("attachments") or []), None)
        if attachment:
            mime = attachment.get("content_type") or ""
            if mime.startswith("audio/"):
                kind = "ptt" if (message.get("flags") or 0) & VOICE_MESSAGE_FLAG else "audio"
            elif mime.startswith("image/"):
                kind = "image"
            else:
                kind = "document"
            data["mediaType"], data["mime"] = kind, mime
            path = await self._download(attachment)
            data["mediaUrls"] = [path] if path else []
            if not data["body"]:
                data["body"] = f"[{kind} received]"
        return data

    async def _download(self, attachment: dict) -> str | None:
        if (attachment.get("size") or 0) > MAX_DOWNLOAD_BYTES:
            return None
        try:
            # Attachment URLs are public CDN links: no token is sent to them
            async with aiohttp.ClientSession() as cdn:
                async with cdn.get(attachment["url"], timeout=aiohttp.ClientTimeout(total=120)) as resp:
                    if resp.status != 200:
                        return None
                    content = await resp.read()
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            logger.warning(f"Could not download a Discord attachment: {e!r}")
            return None
        os.makedirs(self.media_dir, mode=0o700, exist_ok=True)
        ext = os.path.splitext(attachment.get("filename") or "")[1].lower()
        name = "".join(c for c in str(attachment.get("id")) if c.isalnum())
        path = os.path.join(self.media_dir, f"dc_{name}{ext}")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        return path
