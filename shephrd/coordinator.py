"""
Core Shephrd Coordinator orchestrating Herdr terminal agents and WhatsApp Community chats.
"""

import asyncio
import logging
import time

from shephrd.config import (
    ALLOWED_SENDER_IDS,
    bare_whatsapp_id,
    BRIDGE_BASE_URL,
    PLATFORM_NAME,
    HERDR_SOCK_PATH,
    REGISTRY_FILE,
    MAX_MESSAGE_CHUNK,
    authenticated_webhook_url,
)
from shephrd import __version__
from shephrd.commands import CommandHandlers
from shephrd.registry import ShephrdRegistry
from shephrd.clients.herdr import HerdrClient
from shephrd.clients import make_chat_client
from shephrd.images import ImageBatch
from shephrd.transcription import Transcriber
from shephrd.utils import chunk_markdown

from shephrd.dialog_flow import DialogFlow
from shephrd.inbound import InboundMessages
from shephrd.sync_groups import AGENT_LABELS, GroupSync, generate_agent_group_title
from shephrd.sync_history import HistorySync
from shephrd.turns import TurnWatcher

# Kept importable from here
__all__ = ["AGENT_LABELS", "ShephrdCoordinator", "generate_agent_group_title"]

logger = logging.getLogger("shephrd.coordinator")


class ShephrdCoordinator(CommandHandlers, GroupSync, HistorySync, InboundMessages, DialogFlow, TurnWatcher):
    def __init__(
        self,
        registry_file: str = REGISTRY_FILE,
        herdr_sock_path: str = HERDR_SOCK_PATH,
        bridge_base_url: str = BRIDGE_BASE_URL,
    ):
        self.registry = ShephrdRegistry(registry_file)
        self.registry.deduplicate_by_group_jid()
        self.herdr = HerdrClient(herdr_sock_path)
        self.chat = make_chat_client(bridge_base_url)
        # Telegram and Discord deliver messages from the client itself, not through the webhook
        self.chat.on_message = self.accept_message
        self.last_seen_output = {}  # pane_id -> text
        self.last_seen_status = {}  # pane_id -> status
        self.last_seen_seq = {}     # pane_id -> seq
        self.last_seen_mtime = {}   # pane_id -> float
        self.last_sync_time = {}    # pane_id -> float
        self.transcriber = Transcriber()
        self.start_time = time.time()
        self.messages_forwarded = 0
        self.commands_executed = 0
        self.bridge_connected = True
        self.last_bridge_check = 0
        self._group_create_backoff = {}  # fingerprint -> (failures, next_attempt_ts)
        self._admins_next_at = 0.0  # when to make the human admin of the groups still missing
        self._admins_running = False
        self._group_rename_retry_at = {}  # group id -> when to try a failed rename again
        self._send_backoff = {}  # group_jid -> (failures, next_attempt_ts)
        self.herdr_connected = True
        self._bg_tasks: set[asyncio.Task] = set()
        self._prompt_locks: dict[str, asyncio.Lock] = {}  # group_jid -> keeps prompts in order
        self._sessionless_since: dict[tuple[str, str], float] = {}  # (pane_id, kind) -> first seen
        self._image_batches: dict[str, ImageBatch] = {}  # group_jid -> images waiting to be sent
        self._dialogs: dict[str, str] = {}  # group_jid -> signature of the dialog last shown in the chat
        self._answering: set[str] = set()  # group_jids whose dialog is being answered right now
        self._dialog_keyed: set[str] = set()  # group_jids that sent keys to the dialog shown in them
        self._dialog_first_seen: dict[str, tuple[str, float]] = {}  # group_jid -> (screen signature, time)
        self._state_changed_at: dict[str, float] = {}  # pane_id -> last change of agent state
        # pane_id -> (screen when the turn started, prompt sent from WhatsApp), for agents read from the screen
        self._turn_screens: dict[str, tuple[str, str | None]] = {}
        self._last_screens: dict[str, str] = {}  # pane_id -> screen at the end of the last turn

    def _spawn(self, coro) -> asyncio.Task:
        """Starts a fire-and-forget task and keeps a reference so it is not garbage collected."""
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def drain(self, timeout: float):
        """Waits for background work (messages already acknowledged to the bridge) to finish."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while self._bg_tasks and loop.time() < deadline:
            # Repeated: a running task may start others or receive more images
            for batch in self._image_batches.values():
                batch.flush()
            await asyncio.wait(
                list(self._bg_tasks), timeout=max(0, deadline - loop.time()), return_when=asyncio.FIRST_COMPLETED
            )

    async def _list_agents(self) -> list[dict] | None:
        """Lists Herdr agents, logging once when Herdr stops or resumes answering."""
        agents = await self.herdr.list_agents()
        connected = agents is not None
        if connected != self.herdr_connected:
            self.herdr_connected = connected
            if connected:
                logger.info("Herdr is responding again.")
            else:
                logger.warning("Herdr is not responding; keeping the last known agent state.")
        return agents

    async def _reply(self, chat_id: str, text: str) -> bool:
        """Sends a reply, splitting it into chunks when it exceeds the WhatsApp limit."""
        chunks = chunk_markdown(text, max_chunk=MAX_MESSAGE_CHUNK)
        if len(chunks) == 1:
            return await self.chat.send_message(chat_id, chunks[0])
        return await self.chat.send_message_chunks(chat_id, chunks, delay=0.4)

    @staticmethod
    def is_authorized_sender(data: dict) -> bool:
        """True only for messages sent by the configured owner (phone number or LID)."""
        sender = bare_whatsapp_id(data.get("senderId") or "")
        return bool(sender) and sender in ALLOWED_SENDER_IDS

    def get_metrics(self) -> dict:
        """Returns runtime coordinator metrics and health status."""
        now = time.time()
        uptime = now - self.start_time
        agents = self.registry.data.get("agents", {})
        online_count = sum(1 for a in agents.values() if a.get("status") == "online")
        return {
            "version": __version__,
            "status": "healthy" if self.bridge_connected and self.herdr_connected else "degraded",
            "bridge_connected": self.bridge_connected,
            "herdr_connected": self.herdr_connected,
            "uptime_seconds": round(uptime, 2),
            "uptime_human": f"{int(uptime // 3600)}h {int((uptime % 3600) // 60)}m {int(uptime % 60)}s",
            "total_registered_agents": len(agents),
            "online_agents": online_count,
            "offline_agents": len(agents) - online_count,
            "messages_forwarded": self.messages_forwarded,
            "commands_executed": self.commands_executed,
        }

    async def _admin_sweep(self):
        """Makes the human admin of every group; what fails is tried again in a while."""
        done = await self.ensure_human_admin()
        self._admins_next_at = float("inf") if done else time.time() + 900

    async def check_bridge_health(self) -> bool:
        """Verifies WhatsApp Bridge connectivity and ensures webhook is actively registered."""
        self.last_bridge_check = time.time()
        is_alive = await self.chat.health_check()
        if is_alive:
            if not self.bridge_connected:
                logger.info(f"{PLATFORM_NAME} connection is back; registering for messages again.")
                self.bridge_connected = True
            # Always ensure webhook registration is active in case bridge process restarted in background
            await self.chat.register_webhook(authenticated_webhook_url())
            if time.time() >= self._admins_next_at:
                self._admins_next_at = float("inf")
                self._spawn(self._admin_sweep())
        else:
            if self.bridge_connected:
                logger.warning(f"{PLATFORM_NAME} is unreachable.")
            self.bridge_connected = False
        return self.bridge_connected
