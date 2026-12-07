"""
Telegram client: one forum topic per agent, inside a group the bot administers.

Messages arrive by long polling (getUpdates), so nothing has to be reachable from the
internet and no bridge process is needed. Chat ids look like "tg:<group id>:<topic id>".
"""

import asyncio
import logging
import mimetypes
import os
import time

import aiohttp

from shephrd.chat_format import whatsapp_to_telegram_html
from shephrd.clients.base import ChatClient, SendStatus, surely_not_sent
from shephrd.config import MEDIA_DIR, TELEGRAM_API_URL

logger = logging.getLogger("shephrd.clients.telegram")

POLL_TIMEOUT_SECONDS = 50
REQUEST_TIMEOUT_SECONDS = 30
MAX_TOPIC_NAME = 128
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024  # the Bot API serves files up to 20 MB
# Telegram allows about 20 messages a minute in one group; it answers 429 with the wait
MAX_RETRY_AFTER_SECONDS = 60


def topic_chat_id(chat_id: str | int, thread_id: int) -> str:
    return f"tg:{chat_id}:{thread_id}"


def parse_chat_id(chat_id: str) -> tuple[str, int | None]:
    """'tg:-100123:45' -> ('-100123', 45)."""
    body = chat_id.removeprefix("tg:")
    group, _, thread = body.rpartition(":")
    if not group:
        return body, None
    return group, int(thread) if thread.lstrip("-").isdigit() else None


class TelegramClient(ChatClient):
    platform = "telegram"
    polls = True

    def __init__(self, token: str, group_id: str, api_url: str = TELEGRAM_API_URL,
                 media_dir: str = MEDIA_DIR, min_send_interval: float = 0.5):
        super().__init__()
        self.token = token
        self.group_id = str(group_id)
        self.api_url = api_url.rstrip("/")
        self.media_dir = media_dir
        self._session: aiohttp.ClientSession | None = None
        self._send_lock = asyncio.Lock()
        self._last_send_time = 0.0
        self._min_send_interval = min_send_interval
        self._offset: int | None = None
        self._poll_task: asyncio.Task | None = None

    # --- HTTP ------------------------------------------------------------------

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self):
        if self._poll_task:
            self._poll_task.cancel()
            await asyncio.gather(self._poll_task, return_exceptions=True)
            self._poll_task = None
        if self._session and not self._session.closed:
            await self._session.close()

    async def _call(self, method: str, params: dict | None = None, timeout: float = REQUEST_TIMEOUT_SECONDS) -> dict:
        """Calls a Bot API method. Raises aiohttp/asyncio errors; Telegram errors come back as ok=False."""
        session = await self._get_session()
        async with session.post(
            f"{self.api_url}/bot{self.token}/{method}",
            json=params or {},
            timeout=aiohttp.ClientTimeout(total=timeout, connect=10),
        ) as resp:
            try:
                return await resp.json(content_type=None)
            except Exception:
                return {"ok": False, "error_code": resp.status, "description": f"HTTP {resp.status}"}

    # --- Sending ---------------------------------------------------------------

    async def send_message(self, chat_id: str, message: str, retries: int = 2) -> SendStatus:
        group, thread = parse_chat_id(chat_id)
        params = {
            "chat_id": group,
            "text": whatsapp_to_telegram_html(message),
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if thread:
            params["message_thread_id"] = thread

        async with self._send_lock:
            for attempt in range(retries + 1):
                wait = self._min_send_interval - (time.monotonic() - self._last_send_time)
                if wait > 0:
                    await asyncio.sleep(wait)
                try:
                    res = await self._call("sendMessage", params)
                except (asyncio.TimeoutError, aiohttp.ClientError) as e:
                    if surely_not_sent(e):
                        logger.warning(f"Telegram unreachable sending to {chat_id}: {e!r}")
                        return SendStatus.NOT_SENT
                    logger.warning(f"Telegram send to {chat_id} has an unknown outcome: {e!r}")
                    return SendStatus.UNKNOWN
                finally:
                    self._last_send_time = time.monotonic()

                if res.get("ok"):
                    return SendStatus.SENT
                code, description = res.get("error_code"), str(res.get("description", ""))
                if code == 400 and "parse" in description.lower() and params.get("parse_mode"):
                    # Formatting Telegram does not accept: the same text without it
                    params = {k: v for k, v in params.items() if k != "parse_mode"} | {"text": message}
                    continue
                if code == 429 and attempt < retries:
                    retry_after = (res.get("parameters") or {}).get("retry_after", 5)
                    await asyncio.sleep(min(float(retry_after), MAX_RETRY_AFTER_SECONDS))
                    continue
                if code is not None and code >= 500 and attempt < retries:
                    await asyncio.sleep(1.0 * (attempt + 1))
                    continue
                logger.warning(f"Telegram refused a message to {chat_id}: {code} {description}")
                return SendStatus.NOT_SENT
        return SendStatus.NOT_SENT

    async def send_typing(self, chat_id: str, status: str = "composing") -> bool:
        if status != "composing":
            return True  # Telegram's indicator stops by itself after 5 seconds
        group, thread = parse_chat_id(chat_id)
        params = {"chat_id": group, "action": "typing"}
        if thread:
            params["message_thread_id"] = thread
        try:
            return bool((await self._call("sendChatAction", params, timeout=10)).get("ok"))
        except (asyncio.TimeoutError, aiohttp.ClientError):
            return False

    async def create_community_group(self, subject: str, participants: list[str], community_jid: str) -> dict:
        try:
            res = await self._call("createForumTopic", {"chat_id": self.group_id, "name": subject[:MAX_TOPIC_NAME]})
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            return {"error": str(e)}
        if not res.get("ok"):
            return {"error": res.get("description") or "createForumTopic failed"}
        thread = res["result"]["message_thread_id"]
        return {"success": True, "group": {"id": topic_chat_id(self.group_id, thread), "subject": subject}}

    async def rename_group(self, chat_id: str, subject: str) -> bool:
        group, thread = parse_chat_id(chat_id)
        if not thread:
            return False
        try:
            res = await self._call("editForumTopic", {
                "chat_id": group, "message_thread_id": thread, "name": subject[:MAX_TOPIC_NAME],
            })
        except (asyncio.TimeoutError, aiohttp.ClientError):
            return False
        return bool(res.get("ok"))

    async def health_check(self) -> bool:
        try:
            return bool((await self._call("getMe", timeout=10)).get("ok"))
        except (asyncio.TimeoutError, aiohttp.ClientError):
            return False

    # --- Receiving -------------------------------------------------------------

    async def register_webhook(self, url: str) -> bool:
        """Telegram has no webhook here: this starts polling, once."""
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_forever())
        return True

    async def _poll_forever(self):
        failures = 0
        while True:
            try:
                params = {"timeout": POLL_TIMEOUT_SECONDS, "allowed_updates": ["message"]}
                if self._offset is not None:
                    params["offset"] = self._offset
                res = await self._call("getUpdates", params, timeout=POLL_TIMEOUT_SECONDS + 15)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                failures += 1
                logger.warning(f"Telegram polling failed: {e!r}")
                await asyncio.sleep(min(5 * failures, 60))
                continue

            if not res.get("ok"):
                failures += 1
                code = res.get("error_code")
                if code == 409:
                    logger.error("Another program is reading this bot's messages (Telegram 409). "
                                 "Each Shephrd needs its own bot, and the bot must not have a webhook.")
                elif code == 401:
                    logger.error("Telegram rejected the bot token (401). Check SHEPHRD_TELEGRAM_BOT_TOKEN.")
                else:
                    logger.warning(f"Telegram polling error: {code} {res.get('description')}")
                await asyncio.sleep(min(5 * failures, 60))
                continue

            failures = 0
            for update in res.get("result") or []:
                self._offset = update["update_id"] + 1
                message = update.get("message")
                if not message:
                    continue
                try:
                    data = await self._event(message)
                except Exception:
                    logger.exception("Could not read a Telegram message")
                    continue
                if data:
                    self._deliver(data)

    async def _event(self, message: dict) -> dict | None:
        """A Telegram message in the shape of a WhatsApp bridge event, or None to skip it."""
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        thread = message.get("message_thread_id")
        if str(chat.get("id")) != self.group_id or not thread or not message.get("is_topic_message"):
            return None  # other chats, and the group's General topic
        if sender.get("is_bot"):
            return None

        data = {
            "chatId": topic_chat_id(self.group_id, thread),
            "senderId": f"tg:{sender.get('id')}",
            "body": message.get("text") or message.get("caption") or "",
            "messageId": str(message.get("message_id")),
        }
        media = None
        if message.get("voice"):
            media = ("ptt", message["voice"], ".ogg")
        elif message.get("audio"):
            media = ("audio", message["audio"], None)
        elif message.get("photo"):
            media = ("image", message["photo"][-1], ".jpg")  # the largest size
        elif message.get("document"):
            media = ("document", message["document"], None)
        if media:
            kind, file, ext = media
            data["mediaType"] = kind
            data["mime"] = file.get("mime_type") or ("image/jpeg" if kind == "image" else "")
            ext = ext or os.path.splitext(file.get("file_name") or "")[1] or mimetypes.guess_extension(data["mime"]) or ""
            path = await self._download(file, ext.lower())
            data["mediaUrls"] = [path] if path else []
            if not data["body"]:
                data["body"] = f"[{kind} received]"
        return data

    async def _download(self, file: dict, ext: str) -> str | None:
        if (file.get("file_size") or 0) > MAX_DOWNLOAD_BYTES:
            return None
        try:
            res = await self._call("getFile", {"file_id": file["file_id"]})
            if not res.get("ok"):
                return None
            session = await self._get_session()
            url = f"{self.api_url}/file/bot{self.token}/{res['result']['file_path']}"
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=120)) as resp:
                if resp.status != 200:
                    return None
                content = await resp.read()
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            logger.warning(f"Could not download a Telegram file: {e!r}")
            return None
        os.makedirs(self.media_dir, mode=0o700, exist_ok=True)
        name = "".join(c for c in str(file.get("file_unique_id") or file["file_id"]) if c.isalnum() or c in "-_")
        path = os.path.join(self.media_dir, f"tg_{name}{ext}")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        return path
