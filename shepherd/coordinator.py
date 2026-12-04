"""
Core Shepherd Coordinator orchestrating Herdr terminal agents and WhatsApp Community chats.
"""

import asyncio
import logging
import os
import time

from shepherd.config import (
    ALLOWED_SENDER_IDS,
    COMMUNITY_JID,
    IGNORED_CWDS,
    USER_PHONE,
    IMAGE_WAIT_SECONDS,
    SESSION_WAIT_SECONDS,
    bare_whatsapp_id,
    BRIDGE_BASE_URL,
    HERDR_SOCK_PATH,
    REGISTRY_FILE,
    TYPING_TIMEOUT_SECONDS,
    MAX_MESSAGE_CHUNK,
    authenticated_webhook_url,
)
from shepherd.commands import COMMAND_METHODS, CommandHandlers
from shepherd.dialogs import (
    Dialog,
    answer_hint,
    answer_label,
    format_dialog,
    parse_answer,
    parse_dialog,
    pick_tool_use,
    plan_answer_keys,
)
from shepherd.registry import ShepherdRegistry
from shepherd.clients.herdr import HerdrClient, image_prompt_text
from shepherd.clients.whatsapp import WhatsAppClient
from shepherd.images import ImageBatch, image_caption, image_path, is_image_message, strip_image_markers
from shepherd.parsers.history import (
    fetch_recent_history,
    get_agent_history_mtime,
    get_claude_pending_tool_uses,
    get_claude_plan,
    has_transcript,
)
from shepherd.parsers.terminal import (
    is_terminal_still_working,
    extract_desktop_prompt,
    extract_question_dialog,
    extract_latest_response,
    extract_screen_answer,
)
from shepherd.transcription import Transcriber, TranscriptionError
from shepherd.utils import norm_hash, chunk_markdown, append_synced_ids
from shepherd.wa_format import markdown_to_whatsapp

logger = logging.getLogger("shepherd.coordinator")

# Every command Shepherd handles itself. Anything else goes to the agent untouched.
SHEPHERD_COMMANDS = frozenset(COMMAND_METHODS)

# Commands that also work without a prefix, but only when sent as the whole message
# ("status", "history 5"). Commands with free-form arguments (sh, read, keys...) always
# need a prefix so a prompt like "run the tests" is never mistaken for one.
BARE_COMMANDS = {
    "stop", "cancel", "interrupt", "quit", "exit",
    "clear", "reset", "status", "list", "agents",
    "ping", "help", "history", "git", "diff", "cwd",
    "metrics", "logs", "log", "mute", "unmute",
}
BARE_NUMERIC_ARG_COMMANDS = {"history", "logs", "log"}

# Pending WhatsApp prompts not seen in the transcript after this long are forgotten
PENDING_PROMPT_TTL_SECONDS = 3600

# Agents that report a session id to Herdr some seconds after starting
SESSION_AGENT_KINDS = {"claude", "agy", "codex", "hermes", "pi"}  # OpenCode reports it on the first prompt

# WhatsApp voice notes ("ptt") and audio files
VOICE_MEDIA_TYPES = ("ptt", "audio")

# Commands that also drop images still waiting to be sent
DISCARD_IMAGES_COMMANDS = {"stop", "cancel", "interrupt", "quit", "exit", "clear", "reset"}

# How far back a sync looks for the last message already sent, to recover a backlog
HISTORY_WINDOW = 200

# Pause before retrying a group whose last send failed (doubles on each failure)
SEND_BACKOFF_BASE_SECONDS = 15.0
SEND_BACKOFF_MAX_SECONDS = 300.0

# Time for a dialog to react to an answer before checking that it did
DIALOG_SETTLE_SECONDS = 1.5

# Claude writes the tool call of a dialog to its transcript a moment after showing it.
# Until then the dialog is held back, so it is sent once and with its full context.
DIALOG_CONTEXT_WAIT_SECONDS = 4.0

# Herdr may report an agent showing a dialog as idle (Claude's plan approval), so the screen
# is also checked for a while after every state change, and while a dialog is open
DIALOG_RECHECK_SECONDS = 15.0


# Agent kinds Herdr detects, as shown in group names (others are capitalized)
AGENT_LABELS = {
    "opencode": "OpenCode", "omp": "OMP", "mastracode": "Mastra Code", "qodercli": "Qoder",
    "copilot": "Copilot", "kiro": "Kiro", "cline": "Cline", "devin": "Devin",
}


def generate_agent_group_title(
    ws_label: str,
    agent_kind: str,
    tab_id: str | None = None,
    tab_info: dict | None = None,
    multi_tab: bool = False,
    pane_id: str | None = None,
) -> str:
    """
    Generates a descriptive and unique WhatsApp group subject for an agent.

    Examples:
      - Single tab in demo-app:
          '📁 demo-app (Agy)'
      - Tab 2 in demo-app:
          '📁 demo-app · Tab 2 (Agy)'
      - Tab labeled 'analyze' in data-pipeline:
          '📁 data-pipeline · analyze (Agy)'
      - Tab labeled 'facebook' in data-pipeline:
          '📁 data-pipeline · facebook (Agy)'
      - Second agent in the same tab (pane_id given to disambiguate):
          '📁 HOLY WAR · Tab 4 · p4 (Claude)'
    """
    clean_ws = ws_label or "workspace"
    clean_kind = AGENT_LABELS.get(agent_kind) or (agent_kind or "agent").capitalize()

    tab_label = (tab_info or {}).get("label")
    tab_num = (tab_info or {}).get("number")

    # If tab_num is not in tab_info, extract from tab_id (e.g. 'wK:t2' -> 2)
    if tab_num is None and tab_id:
        tag = tab_id.split(":")[-1]
        num_part = tag.lstrip("t")
        if num_part.isdigit():
            tab_num = int(num_part)

    discriminator = None

    # Check if there is a custom user-defined label for the tab (not just a generic digit or ws name)
    if tab_label:
        tl_str = str(tab_label).strip()
        is_generic_num = tl_str.isdigit() or (tab_num is not None and tl_str == str(tab_num))
        is_same_as_ws = tl_str.lower() == clean_ws.lower()
        if not is_generic_num and not is_same_as_ws:
            discriminator = tl_str

    if not discriminator:
        # If tab index > 1, add Tab number discriminator
        if tab_num is not None and tab_num > 1:
            discriminator = f"Tab {tab_num}"
        elif tab_id and not (tab_id.endswith(":t1") or tab_id == "t1"):
            tag = tab_id.split(":")[-1]
            num_part = tag.lstrip("t")
            if num_part.isdigit() and int(num_part) > 1:
                discriminator = f"Tab {num_part}"
            elif not num_part.isdigit():
                discriminator = tag

    if pane_id:
        pane_tag = pane_id.split(":")[-1]
        discriminator = f"{discriminator} · {pane_tag}" if discriminator else pane_tag

    if discriminator:
        title = f"📁 {clean_ws} · {discriminator} ({clean_kind})"
    else:
        title = f"📁 {clean_ws} ({clean_kind})"

    # Safety clamp to avoid WhatsApp group subject limit (100 chars max)
    if len(title) > 85:
        title = title[:82] + "..."

    return title


class ShepherdCoordinator(CommandHandlers):
    def __init__(
        self,
        registry_file: str = REGISTRY_FILE,
        herdr_sock_path: str = HERDR_SOCK_PATH,
        bridge_base_url: str = BRIDGE_BASE_URL,
    ):
        self.registry = ShepherdRegistry(registry_file)
        self.registry.deduplicate_by_group_jid()
        self.herdr = HerdrClient(herdr_sock_path)
        self.whatsapp = WhatsAppClient(bridge_base_url)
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
        self._send_backoff = {}  # group_jid -> (failures, next_attempt_ts)
        self.herdr_connected = True
        self._bg_tasks: set[asyncio.Task] = set()
        self._prompt_locks: dict[str, asyncio.Lock] = {}  # group_jid -> keeps prompts in order
        self._sessionless_since: dict[tuple[str, str], float] = {}  # (pane_id, kind) -> first seen
        self._image_batches: dict[str, ImageBatch] = {}  # group_jid -> images waiting to be sent
        self._dialogs: dict[str, str] = {}  # group_jid -> signature of the dialog last shown in the chat
        self._answering: set[str] = set()  # group_jids whose dialog is being answered right now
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
            return await self.whatsapp.send_message(chat_id, chunks[0])
        return await self.whatsapp.send_message_chunks(chat_id, chunks, delay=0.4)

    @staticmethod
    def is_authorized_sender(data: dict) -> bool:
        """True only for messages sent by the configured owner (phone number or LID)."""
        sender = bare_whatsapp_id(data.get("senderId") or "")
        return bool(sender) and sender in ALLOWED_SENDER_IDS

    @staticmethod
    def _sync_keys(msg: dict) -> list[str]:
        """Keys recorded in synced_msg_ids for a message.

        Transcript messages have a unique id, so only the id is stored: two
        different messages with the same text ("ok", "Done.") stay distinct.
        Messages without an id (raw pane fallback) fall back to their text hash.
        """
        if msg.get("id"):
            return [msg["id"]]
        if msg.get("hash"):
            return [msg["hash"], f"{msg.get('role')}:{msg['hash']}"]
        return []

    @staticmethod
    def _is_synced(synced_ids: set, msg: dict) -> bool:
        if msg.get("id"):
            return msg["id"] in synced_ids
        m_hash = msg.get("hash")
        return bool(m_hash) and (m_hash in synced_ids or f"{msg.get('role')}:{m_hash}" in synced_ids)

    @staticmethod
    def _prompt_hash(msg: dict) -> str | None:
        """Hash of a transcript prompt without the "[Image #1]" markers agents add for attachments."""
        text = msg.get("text") or ""
        stripped = strip_image_markers(text)
        return msg.get("hash") if stripped == text.strip() else norm_hash(stripped)

    @staticmethod
    def _consume_pending_prompt(entry: dict, m_hash: str | None) -> bool:
        """Removes one pending WhatsApp prompt matching m_hash; True if one was found."""
        now = time.time()
        pending = [
            p for p in entry.get("pending_wa_prompts", [])
            if now - p.get("ts", 0) < PENDING_PROMPT_TTL_SECONDS
        ]
        found = False
        for i, p in enumerate(pending):
            if m_hash and p.get("hash") == m_hash:
                del pending[i]
                found = True
                break
        entry["pending_wa_prompts"] = pending
        return found

    async def _migrate_legacy_dedup(self, entry: dict):
        """One-time move from text-hash dedup to id dedup for an existing registry entry.

        Messages whose text hash was recorded under the old scheme get their id marked
        as synced, so nothing already sent is replayed. An entry that never synced
        anything (an agent kind without a parser until now) is seeded with its current
        history instead of dumping old messages into the chat.
        """
        legacy = set(entry.get("synced_msg_ids", []))
        legacy_texts = {
            t.strip()
            for t in [entry.get("last_sent_response"), entry.get("last_dispatched_prompt"), *entry.get("wa_prompts", [])]
            if t and t.strip()
        }
        for text in legacy_texts:
            h = norm_hash(text)
            legacy.update({h, f"user:{h}", f"agent:{h}"})

        history = await fetch_recent_history(
            self.herdr, entry.get("agent_kind"), entry.get("session_id"),
            entry.get("active_pane_id"), extract_latest_response, limit=50,
        )
        seed_all = not legacy
        to_mark = []
        for msg in history:
            m_hash = msg.get("hash")
            already_sent = (
                (m_hash and (m_hash in legacy or f"{msg.get('role')}:{m_hash}" in legacy))
                or (msg.get("text") or "").strip() in legacy_texts
            )
            if seed_all or already_sent:
                to_mark.extend(self._sync_keys(msg))
        entry["synced_msg_ids"] = append_synced_ids(entry.get("synced_msg_ids", []), to_mark, max_bound=1000)
        entry.pop("wa_prompts", None)
        entry["dedup_v2"] = True
        self.registry.save()

    def get_metrics(self) -> dict:
        """Returns runtime coordinator metrics and health status."""
        now = time.time()
        uptime = now - self.start_time
        agents = self.registry.data.get("agents", {})
        online_count = sum(1 for a in agents.values() if a.get("status") == "online")
        return {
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

    async def check_bridge_health(self) -> bool:
        """Verifies WhatsApp Bridge connectivity and ensures webhook is actively registered."""
        self.last_bridge_check = time.time()
        is_alive = await self.whatsapp.health_check()
        if is_alive:
            if not self.bridge_connected:
                logger.info("WhatsApp Bridge reconnected! Re-registering webhook...")
                self.bridge_connected = True
            # Always ensure webhook registration is active in case bridge process restarted in background
            await self.whatsapp.register_webhook(authenticated_webhook_url())
        else:
            if self.bridge_connected:
                logger.warning("WhatsApp Bridge is unreachable.")
            self.bridge_connected = False
        return self.bridge_connected

    def compute_fingerprint(self, agent_dict: dict, workspace_dict: dict = None) -> str:
        """Computes a stable fingerprint for an agent."""
        agent_kind = agent_dict.get("agent") or "unknown"
        agent_session = agent_dict.get("agent_session") or {}
        sess_val = agent_session.get("value")

        if sess_val:
            return f"{agent_kind}:{sess_val}"

        cwd = agent_dict.get("cwd") or (workspace_dict.get("label") if workspace_dict else "general")
        tab_id = agent_dict.get("tab_id") or "t1"
        return f"{agent_kind}:{cwd}:{tab_id}"

    generate_agent_group_title = staticmethod(generate_agent_group_title)

    def find_existing_agent_entry(
        self,
        agent_dict: dict,
        ws_dict: dict,
        fp: str,
        expected_title: str | None = None,
        live_pane_ids: set[str] | None = None,
    ) -> tuple[str | None, dict | None]:
        """Finds an existing registry entry across multiple identifiers to prevent duplicate groups."""
        agent_kind = agent_dict.get("agent") or "unknown"
        agent_session = agent_dict.get("agent_session") or {}
        sess_val = agent_session.get("value")
        cwd = agent_dict.get("cwd", "")
        ws_id = agent_dict.get("workspace_id")
        tab_id = agent_dict.get("tab_id")
        pane_id = agent_dict.get("pane_id")
        ws_label = ws_dict.get("label") or os.path.basename(cwd) or "workspace"

        if not expected_title:
            expected_title = generate_agent_group_title(
                ws_label=ws_label,
                agent_kind=agent_kind,
                tab_id=tab_id,
            )

        agents = self.registry.data.get("agents", {})

        def is_eligible(candidate: dict) -> bool:
            # 1. Do not match if candidate is actively tied to a different live pane
            other_pane = candidate.get("active_pane_id")
            if other_pane and other_pane != pane_id and live_pane_ids and other_pane in live_pane_ids:
                return False
            # 2. Agent kind must match
            cand_kind = candidate.get("agent_kind")
            if cand_kind and cand_kind != agent_kind:
                return False
            return True

        # 1. Direct fingerprint match
        entry = self.registry.get_by_fingerprint(fp)
        if entry and is_eligible(entry):
            return fp, entry

        # 2. Match by session ID if present
        if sess_val:
            for existing_fp, existing in agents.items():
                if existing.get("session_id") == sess_val and is_eligible(existing):
                    return existing_fp, existing

        # 3. Match by active_pane_id if this pane was already registered for this agent kind
        if pane_id:
            for existing_fp, existing in agents.items():
                if existing.get("active_pane_id") == pane_id and is_eligible(existing):
                    return existing_fp, existing

        # 4. Match by tab_id within the workspace
        if tab_id:
            for existing_fp, existing in agents.items():
                if (
                    existing.get("tab_id") == tab_id
                    and (
                        (ws_id and existing.get("workspace_id") == ws_id)
                        or (cwd and existing.get("cwd") == cwd)
                        or (ws_label and existing.get("workspace") == ws_label)
                    )
                    and is_eligible(existing)
                ):
                    return existing_fp, existing

        # 5. Match by exact group name if title matches
        if expected_title:
            for existing_fp, existing in agents.items():
                if existing.get("group_name") == expected_title and is_eligible(existing):
                    e_tab = existing.get("tab_id")
                    if not e_tab or not tab_id or e_tab == tab_id:
                        return existing_fp, existing

        # 6. Fallback match by exact cwd / workspace ONLY IF tab_id does not conflict
        for existing_fp, existing in agents.items():
            if not is_eligible(existing):
                continue
            e_tab = existing.get("tab_id")
            if e_tab and tab_id and e_tab != tab_id:
                continue
            if cwd and existing.get("cwd") == cwd:
                return existing_fp, existing
            if ws_id and existing.get("workspace_id") == ws_id:
                return existing_fp, existing
            if ws_label and existing.get("workspace") == ws_label:
                return existing_fp, existing

        return None, None

    async def seed_known_history(self, entry: dict):
        """Marks all current messages in the agent's history as synced to prevent replaying past messages."""
        if not has_transcript(entry.get("agent_kind"), entry.get("session_id")):
            return
        history = await fetch_recent_history(
            self.herdr, entry.get("agent_kind"), entry.get("session_id"),
            entry.get("active_pane_id"), extract_latest_response, limit=50,
        )
        if not history:
            return
        to_add = []
        for msg in history:
            to_add.extend(self._sync_keys(msg))
        entry["synced_msg_ids"] = append_synced_ids(entry.get("synced_msg_ids", []), to_add, max_bound=1000)
        self.registry.save()

    def _select_missing(self, history: list[dict], synced_ids: set, recent: int) -> list[dict]:
        """Unsynced messages to deliver: those after the last synced one, plus any among the last `recent`.

        With nothing synced in the window there is no reference point, so only the recent
        ones are sent instead of dumping the whole transcript into the chat.
        """
        last_synced = max((i for i, m in enumerate(history) if self._is_synced(synced_ids, m)), default=None)
        start = max(0, len(history) - recent)
        if last_synced is not None:
            start = min(start, last_synced + 1)
        return [m for m in history[start:] if not self._is_synced(synced_ids, m)]

    async def sync_missing_history(self, entry: dict, limit: int = 10) -> int:
        """Sends messages missing from WhatsApp, in order. Stops at the first failed send and resumes later."""
        group_jid = entry.get("group_jid")
        if not group_jid:
            return 0

        failures, next_attempt = self._send_backoff.get(group_jid, (0, 0.0))
        if time.monotonic() < next_attempt:
            return 0

        # An agent read from its screen is sent only when its turn ends: the screen may
        # show a splash or a half-written answer, never something to forward as is
        if not has_transcript(entry.get("agent_kind"), entry.get("session_id")):
            return 0

        if not entry.get("dedup_v2"):
            await self._migrate_legacy_dedup(entry)

        history = await fetch_recent_history(
            self.herdr, entry.get("agent_kind"), entry.get("session_id"),
            entry.get("active_pane_id"), extract_latest_response, limit=HISTORY_WINDOW,
        )
        missing = self._select_missing(history, set(entry.get("synced_msg_ids", [])), limit)

        def mark_synced(msg: dict):
            # Saved per message, so a restart in the middle of a batch repeats nothing
            entry["synced_msg_ids"] = append_synced_ids(
                entry.get("synced_msg_ids", []), self._sync_keys(msg), max_bound=1000
            )
            entry.pop("partial_send", None)
            self.registry.save()

        attempted = 0
        for msg in missing:
            role = msg.get("role")
            text = (msg.get("text") or "").strip()
            # A prompt sent from WhatsApp shows up in the transcript; don't echo it back
            if role == "user" and self._consume_pending_prompt(entry, self._prompt_hash(msg)):
                mark_synced(msg)
                continue

            attempted += 1
            if not text:
                mark_synced(msg)
                continue

            if role == "user":
                formatted = f"[PROMPT]\n{text}"
                should_send = not entry.get("muted") and entry.get("notification_mode") != "compact"
            else:
                formatted = markdown_to_whatsapp(text)
                should_send = not entry.get("muted")

            if should_send:
                logger.info(f"Sending missing {role} message to WhatsApp ({group_jid})...")
                chunks = chunk_markdown(formatted, max_chunk=MAX_MESSAGE_CHUNK)
                # Chunks delivered by an earlier attempt at this same text are not repeated
                key = {"id": msg.get("id"), "hash": msg.get("hash")}
                partial = entry.get("partial_send") or {}
                done = partial.get("done", 0) if partial.get("msg") == key else 0
                result = await self.whatsapp.send_message_chunks(group_jid, chunks[done:], delay=0.4)
                if not result:
                    entry["partial_send"] = {"msg": key, "done": done + getattr(result, "done", 0)}
                    failures += 1
                    delay = min(SEND_BACKOFF_MAX_SECONDS, SEND_BACKOFF_BASE_SECONDS * (2 ** min(failures - 1, 10)))
                    self._send_backoff[group_jid] = (failures, time.monotonic() + delay)
                    logger.warning(f"Delivery to {group_jid} failed; retrying in {delay:.0f}s.")
                    self.registry.save()
                    break
                failures = 0
                self._send_backoff.pop(group_jid, None)

            if role == "user":
                entry["last_dispatched_prompt"] = text
            elif role == "agent":
                # Turn completion is decided by the poll loop (agent idle + last reply synced);
                # an intermediate message must not end the turn or stop the typing indicator.
                entry["last_sent_response"] = text
            mark_synced(msg)

        return attempted

    def _is_waiting_for_session(self, pane_id: str, agent_kind: str, sess_val: str | None) -> bool:
        """True while an agent that just started may still report the session that identifies its chat."""
        key = (pane_id, agent_kind)
        if sess_val or agent_kind not in SESSION_AGENT_KINDS:
            self._sessionless_since.pop(key, None)
            return False
        first_seen = self._sessionless_since.setdefault(key, time.monotonic())
        return time.monotonic() - first_seen < SESSION_WAIT_SECONDS

    async def sync_agents(self):
        """Discovers running Herdr agents, registers them, and provisions WhatsApp groups without duplication."""
        if time.time() - self.last_bridge_check > 15:
            await self.check_bridge_health()

        agents = await self._list_agents()
        if agents is None:
            return
        snapshot = await self.herdr.get_snapshot()
        workspaces = {w["workspace_id"]: w for w in snapshot.get("workspaces", [])}
        tabs = {t["tab_id"]: t for t in snapshot.get("tabs", [])}
        live_pane_ids = {a.get("pane_id") for a in agents if a.get("pane_id")}
        # An agent that left its pane starts a new wait if it comes back
        live_agents = {(a.get("pane_id"), a.get("agent") or "agent") for a in agents}
        self._sessionless_since = {k: t for k, t in self._sessionless_since.items() if k in live_agents}

        # Count tabs and agents per workspace to detect multi-tab setups
        ws_tabs_count = {}
        for t in snapshot.get("tabs", []):
            w_id = t.get("workspace_id")
            ws_tabs_count[w_id] = ws_tabs_count.get(w_id, 0) + 1
        ws_agents_count = {}
        for a in agents:
            w_id = a.get("workspace_id")
            ws_agents_count[w_id] = ws_agents_count.get(w_id, 0) + 1

        # Agents sharing one tab (split panes) need a pane tag to get distinct group names
        tab_agent_count = {}
        for a in agents:
            if a.get("tab_id"):
                tab_agent_count[a["tab_id"]] = tab_agent_count.get(a["tab_id"], 0) + 1

        for agent in agents:
            pane_id = agent.get("pane_id")
            if not pane_id:
                continue
            entry = None

            cwd = agent.get("cwd", "")
            ws_id = agent.get("workspace_id")
            ws = workspaces.get(ws_id, {})
            ws_label = ws.get("label") or os.path.basename(cwd) or "workspace"
            agent_kind = agent.get("agent") or "agent"
            sess_val = (agent.get("agent_session") or {}).get("value")
            tab_id = agent.get("tab_id")

            fp = self.compute_fingerprint(agent, ws)

            # Ignore sessions started in ignored folders (home by default) or blacklisted fingerprints
            ignored_fps = self.registry.data.get("ignored_fingerprints", [])
            if (cwd and os.path.realpath(cwd) in IGNORED_CWDS) or ws_label == "~":
                continue
            if (
                fp in ignored_fps
                or (sess_val and f"{agent_kind}:{sess_val}" in ignored_fps)
                or (sess_val and sess_val in ignored_fps)
            ):
                continue

            is_multi_tab = (ws_tabs_count.get(ws_id, 0) > 1) or (ws_agents_count.get(ws_id, 0) > 1)
            tab_info = tabs.get(tab_id)
            group_title = generate_agent_group_title(
                ws_label=ws_label,
                agent_kind=agent_kind,
                tab_id=tab_id,
                tab_info=tab_info,
                multi_tab=is_multi_tab,
            )

            existing_fp, existing = self.find_existing_agent_entry(
                agent_dict=agent,
                ws_dict=ws,
                fp=fp,
                expected_title=group_title,
                live_pane_ids=live_pane_ids,
            )

            if self._is_waiting_for_session(pane_id, agent_kind, sess_val):
                attached = (
                    existing
                    and existing.get("status") == "online"
                    and existing.get("active_pane_id") == pane_id
                )
                if not attached:
                    continue

            if existing:
                # If existing entry has a session_id and Herdr did not return one on this tick,
                # do not downgrade the fingerprint to the fallback cwd:tab_id key
                if not sess_val and existing.get("session_id"):
                    fp = existing_fp

                # Update fingerprint alias if session was discovered
                if existing_fp != fp:
                    if existing_fp in self.registry.data.get("agents", {}):
                        del self.registry.data["agents"][existing_fp]
                    existing["fingerprint"] = fp
                    self.registry.register_agent(fp, existing)

                if sess_val and existing.get("session_id") != sess_val:
                    existing["session_id"] = sess_val
                    # Pre-seed existing messages from the new session as known so they aren't replayed
                    await self.seed_known_history(existing)

                if existing.get("active_pane_id") != pane_id or existing.get("status") == "offline":
                    old_status = existing.get("status")
                    existing["active_pane_id"] = pane_id
                    existing["workspace_id"] = ws_id
                    existing["tab_id"] = tab_id
                    existing["cwd"] = cwd
                    existing["status"] = "online"
                    existing["last_active_at"] = time.time()
                    self.registry.save()

                    if old_status == "offline":
                        await self.whatsapp.send_message(
                            existing["group_jid"],
                            f"🟢 *[Shepherd]* Agent reconnected in workspace *{ws_label}* (pane `{pane_id}`). Direct link active."
                        )
            else:
                if not snapshot:
                    # Without the snapshot, workspace and tab names are unknown and the group
                    # would get the wrong title. Try again on the next tick.
                    logger.warning(f"Herdr snapshot unavailable; postponing group creation for {fp}.")
                    continue
                failures, next_attempt = self._group_create_backoff.get(fp, (0, 0.0))
                if time.time() < next_attempt:
                    continue

                taken_titles = {
                    a.get("group_name") for a in self.registry.data.get("agents", {}).values()
                }
                if group_title in taken_titles or tab_agent_count.get(tab_id, 0) > 1:
                    group_title = generate_agent_group_title(
                        ws_label=ws_label,
                        agent_kind=agent_kind,
                        tab_id=tab_id,
                        tab_info=tab_info,
                        multi_tab=is_multi_tab,
                        pane_id=pane_id,
                    )

                # Safety check: see if an unassigned WhatsApp group with this exact title already exists on WhatsApp
                # (also catches a group whose creation succeeded but whose response was lost)
                claimed_jids = {
                    a.get("group_jid")
                    for a in self.registry.data.get("agents", {}).values()
                    if a.get("group_jid")
                }
                existing_wa_jid = None
                groups_res = await self.whatsapp.get_groups()
                if groups_res.get("success"):
                    for g_jid, g_info in groups_res.get("groups", {}).items():
                        # Another Shepherd may use this WhatsApp account with its own community
                        if (
                            g_info.get("subject") == group_title
                            and g_info.get("linkedParent") == COMMUNITY_JID
                            and g_jid not in claimed_jids
                        ):
                            existing_wa_jid = g_jid
                            logger.info(f"Reusing existing unassigned WhatsApp group '{group_title}' ({g_jid}) instead of creating duplicate.")
                            break

                if existing_wa_jid:
                    group_jid = existing_wa_jid
                else:
                    logger.info(f"Provisioning new WhatsApp group '{group_title}' for fingerprint: {fp}")
                    res = await self.whatsapp.create_community_group(
                        subject=group_title,
                        participants=[USER_PHONE],
                        community_jid=COMMUNITY_JID,
                    )
                    group = res.get("group")
                    group_jid = group.get("id") if group else None

                if group_jid:
                    entry = {
                        "group_jid": group_jid,
                        "group_name": group_title,
                        "workspace": ws_label,
                        "workspace_id": ws_id,
                        "cwd": cwd,
                        "tab_id": tab_id,
                        "active_pane_id": pane_id,
                        "agent_kind": agent_kind,
                        "session_id": sess_val,
                        "fingerprint": fp,
                        "status": "online",
                        "created_at": time.time(),
                        "last_active_at": time.time(),
                        "synced_msg_ids": [],
                        "dedup_v2": True,
                    }
                    self.registry.register_agent(fp, entry)
                    self._group_create_backoff.pop(fp, None)

                    await self.whatsapp.send_message(
                        group_jid,
                        f"🐑 *[Shepherd]* Direct line established with *{group_title}*.\n"
                        f"• Workspace: `{cwd}`\n"
                        f"• Pane: `{pane_id}`\n\n"
                        f"Messages sent here route directly to this agent. When you type on your computer, desktop prompts will appear with `[PROMPT]`."
                    )

                    await self.sync_missing_history(entry, limit=10)
                else:
                    failures += 1
                    delay = min(600.0, 15.0 * (2 ** (failures - 1)))
                    self._group_create_backoff[fp] = (failures, time.time() + delay)
                    logger.error(
                        f"Failed to create community group for {group_title} "
                        f"(attempt {failures}); retrying in {delay:.0f}s"
                    )

            # Ensure exclusive pane assignment: detach pane_id from any other agent entry
            target_entry = existing or entry
            if target_entry:
                for other_fp, other_entry in list(self.registry.data.get("agents", {}).items()):
                    if other_entry is not target_entry and other_entry.get("active_pane_id") == pane_id:
                        logger.info(
                            f"Pane '{pane_id}' reassigned from '{other_entry.get('group_name')}' ({other_fp}) "
                            f"to '{target_entry.get('group_name')}' ({fp}). Marking previous session offline."
                        )
                        other_entry["active_pane_id"] = None
                        other_entry["status"] = "offline"
                        other_entry["last_typing_sent"] = 0
                        other_entry["awaiting_turn_completion"] = False
                        other_entry["wa_in_flight"] = False
                        if other_entry.get("group_jid"):
                            self._spawn(self.whatsapp.send_typing(other_entry["group_jid"], "paused"))
                self.registry.save()
        self.registry.deduplicate_by_group_jid()

    @staticmethod
    def parse_command(body: str) -> tuple[str, list[str]] | None:
        """Parses a Shepherd command from message text, or returns None for a normal prompt.

        - `/cmd`, `-cmd`, `!cmd` (prefix glued to a known command name).
        - A bare keyword only when it is the whole message, e.g. `status` or `history 5`.
        Unknown commands (`/compact`, `/model`...) return None so they reach the agent.
        """
        text = body.strip()
        if not text:
            return None

        if text[0] in "/-!":
            rest = text[1:]
            # "- item" (markdown list) or "/ something" is not a command
            if not rest or not rest[0].isalnum():
                return None
            parts = rest.split()
            cmd = parts[0].lower()
            if cmd in SHEPHERD_COMMANDS:
                return cmd, parts[1:]
            return None

        parts = text.split()
        cmd = parts[0].lower()
        if cmd not in BARE_COMMANDS:
            return None
        if len(parts) == 1:
            return cmd, []
        if len(parts) == 2 and cmd in BARE_NUMERIC_ARG_COMMANDS and parts[1].isdigit():
            return cmd, parts[1:]
        return None

    def accept_whatsapp_message(self, data: dict) -> bool:
        """Says at once whether Shepherd owns this message, and processes it in the background."""
        chat_id = data.get("chatId")
        if not chat_id or not chat_id.endswith("@g.us"):
            return False
        if not self.registry.get_by_group_jid(chat_id)[1]:
            return False
        self._spawn(self._process_whatsapp_message(chat_id, data))
        return True

    async def _process_whatsapp_message(self, chat_id: str, data: dict):
        try:
            await self.handle_whatsapp_message(data)
        except Exception:
            logger.exception(f"Error processing WhatsApp message from {chat_id}")
            await self.whatsapp.send_message(
                chat_id, "❌ *[Shepherd]* Internal error processing that message. Check `/logs`."
            )

    async def handle_whatsapp_message(self, data: dict) -> bool:
        """Handles incoming messages sent from WhatsApp into one of the agent groups."""
        chat_id = data.get("chatId")
        if not chat_id or not chat_id.endswith("@g.us"):
            return False

        fp, entry = self.registry.get_by_group_jid(chat_id)
        if not entry:
            return False

        body = (data.get("body") or "").strip()
        if not body and data.get("mediaType") not in VOICE_MEDIA_TYPES:
            return True

        if not self.is_authorized_sender(data):
            # Handled (so the bridge does not forward it elsewhere) but never acted upon
            logger.warning(
                f"Ignoring message in '{entry.get('group_name')}' from unauthorized sender "
                f"'…{bare_whatsapp_id(data.get('senderId') or '')[-4:]}'"
            )
            return True

        if data.get("mediaType") in VOICE_MEDIA_TYPES:
            await self._handle_voice_message(chat_id, data)
            return True

        if is_image_message(data):
            await self._handle_image_message(chat_id, data)
            return True

        # "//cmd" sends "/cmd" straight to the agent (e.g. //clear for Claude's own /clear)
        if body.startswith("//"):
            body = body[1:]
            parsed = None
        else:
            # Check for commands (/cmd, -cmd, !cmd, or bare keyword)
            parsed = self.parse_command(body)
        if parsed:
            cmd, args = parsed
            self.commands_executed += 1
            if cmd in DISCARD_IMAGES_COMMANDS:
                await self._discard_image_batch(chat_id)
            await self.run_command(cmd, chat_id, entry, args)
            return True

        batch = self._image_batches.get(chat_id)
        if batch and body.startswith("/"):
            # A command of the agent itself (/compact): the images go first, on their own
            batch.flush()
            await asyncio.wait([batch.task])
        elif batch:
            self._extend_batch(batch, text=body)
            return True

        async with self._prompt_locks.setdefault(chat_id, asyncio.Lock()):
            await self._route_prompt(chat_id, body)
        return True

    async def _reply_offline(self, chat_id: str, entry: dict):
        await self.whatsapp.send_message(
            chat_id,
            f"⚠️ *[Shepherd]* Agent *{entry.get('group_name')}* is currently offline (no active terminal pane attached).\n"
            f"Start or resume this agent in Herdr to reconnect."
        )

    async def _handle_voice_message(self, chat_id: str, data: dict):
        """Transcribes a voice note and sends the text to the agent.

        The text is always a prompt, never a Shepherd command: a misheard word must
        not interrupt an agent or change its settings.
        """
        batch = self._image_batches.get(chat_id)
        if batch:
            # Goes together with the images, which wait for the transcription
            batch.holds += 1
            text = None
            try:
                text = await self._transcribe_voice(chat_id, data)
            finally:
                batch.holds -= 1
                self._extend_batch(batch, text=text)
            return

        # Held while transcribing, so a text sent right after the voice note stays behind it
        async with self._prompt_locks.setdefault(chat_id, asyncio.Lock()):
            text = await self._transcribe_voice(chat_id, data)
            if text:
                await self._route_prompt(chat_id, text)

    async def _transcribe_voice(self, chat_id: str, data: dict) -> str | None:
        """Text of a voice note, or None after telling the user why there is none."""
        _, entry = self.registry.get_by_group_jid(chat_id)
        if not entry:
            return None
        if entry.get("status", "offline") == "offline" or not entry.get("active_pane_id"):
            await self._reply_offline(chat_id, entry)
            return None

        path = next(iter(data.get("mediaUrls") or []), None)
        if not path:
            await self.whatsapp.send_message(
                chat_id, "❌ *[Shepherd]* The audio could not be downloaded from WhatsApp. Please send it again."
            )
            return None

        self._spawn(self.whatsapp.send_typing(chat_id, "composing"))
        started = time.monotonic()
        try:
            transcript = await self.transcriber.transcribe(path)
        except TranscriptionError as e:
            logger.error(f"Could not transcribe voice note for {chat_id}: {e}")
            self._spawn(self.whatsapp.send_typing(chat_id, "paused"))
            await self.whatsapp.send_message(
                chat_id, f"❌ *[Shepherd]* Could not transcribe the audio: {e}. It was not sent to the agent."
            )
            return None

        # One line: a line break could submit the prompt early in the agent's terminal
        text = " ".join(transcript.text.split())
        logger.info(f"Transcribed voice note with {transcript.engine} in {time.monotonic() - started:.1f}s")
        if not text:
            self._spawn(self.whatsapp.send_typing(chat_id, "paused"))
            await self.whatsapp.send_message(
                chat_id, "🎙️ *[Shepherd]* No speech detected in the audio. It was not sent to the agent."
            )
            return None

        # Shown before routing, so a mishearing is visible and the text is never lost
        await self._reply(chat_id, f"🎙️ _{transcript.engine}_\n{text}")
        return text

    async def _handle_image_message(self, chat_id: str, data: dict):
        """Adds an image to the chat's batch, sent as one prompt after a quiet interval.

        WhatsApp delivers an album as separate messages, so each one restarts the wait.
        """
        path = image_path(data)
        caption = image_caption(data)
        # No await before this point: images and texts keep their arrival order
        if path or caption:
            batch = self._image_batches.get(chat_id)
            if path and not batch:
                batch = self._image_batches[chat_id] = ImageBatch()
                self._extend_batch(batch, text=caption, image=path)
                batch.task = self._spawn(self._send_image_batch(chat_id, batch))
                self._spawn(self.whatsapp.send_typing(chat_id, "composing"))
            elif batch:
                self._extend_batch(batch, text=caption, image=path)
        if not path:
            logger.warning(f"Unusable image for {chat_id} ({data.get('mime')}, {len(data.get('mediaUrls') or [])} files)")
            await self.whatsapp.send_message(
                chat_id,
                "❌ *[Shepherd]* One image could not be downloaded or has an unsupported format "
                "(JPG, PNG, WebP and GIF work). Please send it again."
            )

    @staticmethod
    def _extend_batch(batch: ImageBatch, text: str | None = None, image: str | None = None):
        if image:
            batch.images.append(image)
        if text:
            batch.texts.append(text)
        batch.deadline = asyncio.get_running_loop().time() + IMAGE_WAIT_SECONDS
        batch.wake.set()

    async def _send_image_batch(self, chat_id: str, batch: ImageBatch):
        await batch.wait_until_ready()
        if self._image_batches.get(chat_id) is batch:
            del self._image_batches[chat_id]
        if not batch.images:
            return  # discarded
        try:
            async with self._prompt_locks.setdefault(chat_id, asyncio.Lock()):
                await self._route_prompt(chat_id, batch.text, batch.images)
        except Exception:
            logger.exception(f"Error sending images to the agent of {chat_id}")
            await self.whatsapp.send_message(chat_id, "❌ *[Shepherd]* Internal error sending the images. Check `/logs`.")

    async def _discard_image_batch(self, chat_id: str):
        batch = self._image_batches.pop(chat_id, None)
        if not batch:
            return
        count = len(batch.images)
        batch.images.clear()
        batch.flush()
        await self.whatsapp.send_message(chat_id, f"🗑️ *[Shepherd]* Discarded {count} image(s) waiting to be sent.")

    async def _route_prompt(self, chat_id: str, body: str, images: list[str] | None = None):
        """Delivers a prompt to the agent bound to a group, after checking it is the right one."""
        # Looked up again: the entry may have changed while waiting for an earlier prompt
        _, entry = self.registry.get_by_group_jid(chat_id)
        if not entry:
            return
        target_pane = entry.get("active_pane_id")

        # Verify if entry is offline or has no active pane
        entry_status = entry.get("status", "offline")
        expected_kind = entry.get("agent_kind")

        if entry_status == "offline" or not target_pane:
            await self._reply_offline(chat_id, entry)
            return

        # Safety check: verify live agent in target_pane matches expected agent_kind
        agents = await self._list_agents()
        if agents is None:
            await self.whatsapp.send_message(
                chat_id, "⚠️ *[Shepherd]* Herdr is not responding. The prompt was not sent; try again shortly."
            )
            return
        live_agent = next((a for a in agents if a.get("pane_id") == target_pane), None)
        if not live_agent or (expected_kind and live_agent.get("agent") and live_agent.get("agent") != expected_kind):
            entry["status"] = "offline"
            entry["active_pane_id"] = None
            self.registry.save()
            running_what = live_agent.get("agent") if live_agent else "nothing"
            await self.whatsapp.send_message(
                chat_id,
                f"⚠️ *[Shepherd]* Agent *{entry.get('group_name')}* is no longer active in pane `{target_pane}` "
                f"(currently running: *{running_what}*).\n"
                f"Prompt was not sent to prevent misrouting."
            )
            return

        # Also when Herdr says idle: it misses some dialogs, and a prompt typed into one would answer it
        if not images and await self._answer_dialog(chat_id, entry, target_pane, live_agent, body):
            return

        if images and live_agent.get("agent_status") == "blocked":
            await self.whatsapp.send_message(
                chat_id,
                f"⚠️ *[Shepherd]* The agent is waiting for an answer, so {len(images)} image(s) were not sent. "
                f"Answer it first and send them again."
            )
            return

        logger.info(
            f"Routing WhatsApp message from '{chat_id}' to pane '{target_pane}'"
            f"{f' with {len(images)} image(s)' if images else ''}: {body}"
        )

        clean_body = body.strip()
        agent_kind = live_agent.get("agent") or expected_kind
        if images:
            clean_body = image_prompt_text(agent_kind, images, clean_body)
        self.messages_forwarded += 1
        entry["wa_in_flight"] = True
        entry["awaiting_turn_completion"] = True
        entry["turn_seen_working"] = False
        entry["turn_started_at"] = time.time()
        entry["last_typing_sent"] = time.time()
        entry["last_wa_message"] = clean_body
        entry["last_wa_timestamp"] = time.time()
        entry["last_dispatched_prompt"] = clean_body
        # Remembered until the prompt appears in the transcript, so it is not echoed back as [PROMPT]
        p_hash = norm_hash(clean_body)
        pending = entry.setdefault("pending_wa_prompts", [])
        pending.append({"hash": p_hash, "ts": time.time()})
        del pending[:-30]
        self.registry.save()

        # Immediately set writing presence so user sees feedback right away
        self._spawn(self.whatsapp.send_typing(chat_id, "composing"))

        if not has_transcript(agent_kind, entry.get("session_id")):
            # Its answer will be what appears on screen after this point
            self._turn_screens[target_pane] = (await self.herdr.read_agent(target_pane, lines=120), clean_body)

        if images:
            ok = await self.herdr.prompt_agent_with_images(target_pane, agent_kind, images, body.strip())
        else:
            ok = await self.herdr.prompt_agent(target_pane, body)
        if ok and images:
            await self.whatsapp.send_message(chat_id, f"🖼️ _{len(images)} image(s) sent to the agent_")
        elif not ok:
            logger.error(f"Failed to deliver WhatsApp prompt to pane '{target_pane}'")
            entry["wa_in_flight"] = False
            entry["awaiting_turn_completion"] = False
            entry["last_typing_sent"] = 0
            self._consume_pending_prompt(entry, p_hash)
            self.registry.save()
            self._spawn(self.whatsapp.send_typing(chat_id, "paused"))
            await self.whatsapp.send_message(
                chat_id,
                f"❌ *[Shepherd]* Could not deliver the prompt to pane `{target_pane}`. "
                f"Check the agent in Herdr and try again."
            )

    async def _read_dialog(
        self, pane_id: str, agent_kind: str | None, session_id: str | None
    ) -> tuple[Dialog | None, dict | None, str]:
        """The dialog on the agent's screen, its tool call (Claude) and its signature.

        The signature comes from the screen alone: Claude may write the tool call to its
        transcript only later, and that must not make the same dialog look new.
        """
        dialog = parse_dialog(await self.herdr.read_screen(pane_id))
        if not dialog:
            return None, None, ""
        tool_use = None
        if agent_kind == "claude":
            tool_use = pick_tool_use(dialog, get_claude_pending_tool_uses(session_id))
            if dialog.kind == "plan":
                # The plan file holds the plan as shown, edits included, before the call is in the transcript
                plan = get_claude_plan(session_id)
                if plan:
                    tool_use = {**(tool_use or {"name": "ExitPlanMode"}), "input": {"plan": plan}}
        return dialog, tool_use, dialog.signature()

    def _waiting_for_context(self, group_jid: str, dialog: Dialog, tool_use: dict | None, agent_kind: str | None) -> bool:
        """True for a short while when Claude's dialog has no tool call in the transcript yet."""
        if agent_kind != "claude" or tool_use or dialog.kind not in ("permission", "plan", "question"):
            return False
        screen_sig = dialog.signature()
        seen_sig, since = self._dialog_first_seen.get(group_jid, ("", 0.0))
        if seen_sig != screen_sig:
            since = time.monotonic()
            self._dialog_first_seen[group_jid] = (screen_sig, since)
        return time.monotonic() - since < DIALOG_CONTEXT_WAIT_SECONDS

    async def _show_dialog(
        self, group_jid: str, pane_id: str, agent_kind: str | None, session_id: str | None, first: bool
    ):
        """Sends the agent's dialog to its chat, once per distinct dialog."""
        dialog, tool_use, sig = await self._read_dialog(pane_id, agent_kind, session_id)
        if dialog:
            if self._dialogs.get(group_jid) == sig or self._waiting_for_context(group_jid, dialog, tool_use, agent_kind):
                return
            self._dialogs[group_jid] = sig
            logger.info(f"Pane '{pane_id}' shows a {dialog.kind} dialog; sending it to WhatsApp ({group_jid})")
            await self._reply(group_jid, format_dialog(dialog, tool_use))
        else:
            self._dialogs.pop(group_jid, None)
            self._dialog_first_seen.pop(group_jid, None)
        if not dialog and first:
            # Not a list of choices Shepherd understands: show the screen as it is
            screen = await self.herdr.read_screen(pane_id)
            logger.info(f"Pane '{pane_id}' blocked on an unrecognized dialog; sending its screen ({group_jid})")
            await self._reply(
                group_jid,
                f"⚠️ *[Aprobación pendiente]*\n\n{extract_question_dialog(screen)}\n\n"
                f"_(Lo que respondas se escribe en el agente. Teclas: `/keys enter`, `/keys esc`, `/keys down`)_"
            )

    async def _answer_dialog(self, chat_id: str, entry: dict, pane_id: str, live_agent: dict, body: str) -> bool:
        """Answers the dialog the agent shows with a WhatsApp reply. False if there is no dialog to answer."""
        agent_kind = live_agent.get("agent") or entry.get("agent_kind")
        session_id = (live_agent.get("agent_session") or {}).get("value") or entry.get("session_id")
        self._answering.add(chat_id)
        try:
            dialog, tool_use, sig = await self._read_dialog(pane_id, agent_kind, session_id)
            if not dialog:
                return False
            if self._dialogs.get(chat_id) != sig:
                # The reply was written for another dialog: never apply it to this one
                self._dialogs[chat_id] = sig
                await self._reply(
                    chat_id,
                    "⚠️ *[Shepherd]* El agente ahora pregunta otra cosa, así que tu mensaje no se usó. "
                    "Responde esto:\n\n" + format_dialog(dialog, tool_use),
                )
                return True

            answer = parse_answer(body, dialog)
            if isinstance(answer, str):
                await self.whatsapp.send_message(chat_id, f"⚠️ *[Shepherd]* {answer}\n\n{answer_hint(dialog)}")
                return True

            steps = plan_answer_keys(dialog, answer, agent_kind)
            logger.info(f"Answering {dialog.kind} dialog in pane '{pane_id}' with {answer.choices}: {steps}")
            if not await self.herdr.run_key_steps(pane_id, steps):
                await self.whatsapp.send_message(
                    chat_id, f"❌ *[Shepherd]* No se pudo enviar la respuesta al panel `{pane_id}`. Reinténtalo o usa `/keys`."
                )
                return True

            # A dialog looking the same next time (a revised plan) is a new one: wait for its context again
            self._dialog_first_seen.pop(chat_id, None)
            # The next screen (another question, the review) is looked for even if Herdr calls it idle
            self._state_changed_at[pane_id] = time.time()
            entry["awaiting_turn_completion"] = True
            entry["turn_seen_working"] = False
            entry["turn_started_at"] = time.time()
            entry["last_typing_sent"] = time.time()
            self.registry.save()
            await self.whatsapp.send_message(chat_id, f"✅ *[Shepherd]* Respondido: *{answer_label(dialog, answer)}*")
            self._spawn(self.whatsapp.send_typing(chat_id, "composing"))

            # A dialog still showing the same choices did not take the answer
            await asyncio.sleep(DIALOG_SETTLE_SECONDS)
            after, after_tool, after_sig = await self._read_dialog(pane_id, agent_kind, session_id)
            if after and after_sig == sig and after.cursor == dialog.cursor and (
                [o.checked for o in after.options] == [o.checked for o in dialog.options]
            ):
                await self._reply(
                    chat_id,
                    "⚠️ *[Shepherd]* The dialog did not change; the answer may not have registered. "
                    "It is still waiting:\n\n" + format_dialog(after, after_tool),
                )
            else:
                # Answered: the same question asked again later (the same command) is sent again
                self._dialogs.pop(chat_id, None)
            return True
        finally:
            self._answering.discard(chat_id)

    async def poll_agent_terminal_changes(self):
        """Polls active agent panes in Herdr for state transitions, questions, and completions."""
        agents = await self._list_agents()
        if agents is None:
            return  # unknown state: do not mark anyone offline
        active_pane_ids = set()
        live_pane_kinds = {}

        for agent in agents:
            pane_id = agent.get("pane_id")
            if not pane_id:
                continue
            active_pane_ids.add(pane_id)
            agent_kind = agent.get("agent")
            sess_val = (agent.get("agent_session") or {}).get("value")
            if agent_kind:
                live_pane_kinds[pane_id] = agent_kind

            status = agent.get("agent_status")
            seq = agent.get("state_change_seq", 0)
            prev_status = self.last_seen_status.get(pane_id)
            prev_seq = self.last_seen_seq.get(pane_id, -1)

            entry = None
            for fp_key, e in self.registry.data.get("agents", {}).items():
                if e.get("active_pane_id") == pane_id:
                    e_kind = e.get("agent_kind")
                    e_sess = e.get("session_id")
                    if sess_val and e_sess and e_sess == sess_val:
                        entry = e
                        break
                    if e_kind and agent_kind and e_kind == agent_kind:
                        entry = e
                        break

            if not entry:
                continue

            group_jid = entry.get("group_jid")
            now = time.time()

            # Determine whether to sync history from transcript:
            curr_mtime = get_agent_history_mtime(agent_kind, sess_val or entry.get("session_id"))
            prev_mtime = self.last_seen_mtime.get(pane_id, 0.0)
            status_changed = (status != prev_status)
            seq_changed = (seq != prev_seq)
            is_active_turn = (status == "working" or entry.get("awaiting_turn_completion", False))
            mtime_changed = (curr_mtime > prev_mtime)
            is_first_check = (pane_id not in self.last_seen_mtime)
            periodic_check = (now - self.last_sync_time.get(pane_id, 0.0) > 60.0)

            should_sync = (
                is_first_check
                or mtime_changed
                or is_active_turn
                or status_changed
                or seq_changed
                or periodic_check
            )

            sent_count = 0
            if should_sync:
                sent_count = await self.sync_missing_history(entry, limit=10)
                self.last_seen_mtime[pane_id] = curr_mtime
                self.last_sync_time[pane_id] = now
            if mtime_changed and not is_first_check:
                # The agent is still writing its transcript: the turn is alive
                entry["turn_last_activity"] = now

            # 1. A permission, question or plan dialog waits for an answer. Checked on every
            # tick while blocked, as the next dialog may follow without leaving "blocked".
            if status_changed or seq_changed:
                self._state_changed_at[pane_id] = now
            check_dialog = status == "blocked" or (
                status != "working"
                and (group_jid in self._dialogs or now - self._state_changed_at.get(pane_id, 0) < DIALOG_RECHECK_SECONDS)
            )
            if status == "blocked" and prev_status != "blocked":
                entry["awaiting_turn_completion"] = False
                entry["last_typing_sent"] = 0
                self._spawn(self.whatsapp.send_typing(group_jid, "paused"))
            if check_dialog and group_jid not in self._answering:
                await self._show_dialog(
                    group_jid, pane_id, agent_kind, sess_val or entry.get("session_id"),
                    first=status == "blocked" and prev_status != "blocked",
                )
            elif status == "working":
                self._dialogs.pop(group_jid, None)
                self._dialog_first_seen.pop(group_jid, None)

            from_screen = not has_transcript(agent_kind, entry.get("session_id"))
            if from_screen and pane_id not in self._last_screens and status in ("idle", "done"):
                # Reference for the first turn typed on the computer
                self._last_screens[pane_id] = await self.herdr.read_agent(pane_id, lines=120)
            if status == "working":
                entry["turn_seen_working"] = True
                if from_screen and pane_id not in self._turn_screens:
                    # A prompt typed on the computer: the answer comes after the last turn's screen
                    self._turn_screens[pane_id] = (self._last_screens.get(pane_id, ""), None)
            elif (
                from_screen and seq_changed and prev_status in ("idle", "done") and status in ("idle", "done")
                and not entry.get("awaiting_turn_completion")
            ):
                # A whole turn ran between two checks: Herdr's state counter moved, the state did not
                entry["awaiting_turn_completion"] = True
                entry["turn_seen_working"] = True
                entry["turn_started_at"] = now
                self._turn_screens.setdefault(pane_id, (self._last_screens.get(pane_id, ""), None))

            # 2. When agent starts working (e.g. prompt entered on desktop)
            if status == "working" and prev_status not in ("working", None):
                entry["awaiting_turn_completion"] = True
                entry["turn_seen_working"] = True
                entry["turn_started_at"] = now
                entry["last_typing_sent"] = now
                self._spawn(self.whatsapp.send_typing(group_jid, "composing"))

                # Fallback for untracked raw panes without transcript session
                if sent_count == 0 and not has_transcript(entry.get("agent_kind"), entry.get("session_id")):
                    output = await self.herdr.read_agent(pane_id, lines=25)
                    prompt = extract_desktop_prompt(output)
                    if prompt:
                        prompt_clean = prompt.strip()
                        synced_ids = set(entry.get("synced_msg_ids", []))
                        p_hash = norm_hash(prompt_clean)
                        is_synced = (
                            p_hash in synced_ids
                            or f"user:{p_hash}" in synced_ids
                            or prompt_clean == entry.get("last_dispatched_prompt")
                        )
                        if not is_synced and not entry.get("wa_in_flight", False):
                            entry["last_dispatched_prompt"] = prompt_clean
                            entry["synced_msg_ids"] = append_synced_ids(
                                entry.get("synced_msg_ids", []),
                                [p_hash, f"user:{p_hash}"],
                                max_bound=1000,
                            )
                            self.registry.save()
                            if not entry.get("muted") and entry.get("notification_mode") != "compact":
                                logger.info(f"Dispatching raw desktop [PROMPT] to WhatsApp ({group_jid}): {prompt_clean[:50]}...")
                                await self.whatsapp.send_message(
                                    group_jid,
                                    f"[PROMPT]\n{prompt_clean}"
                                )

            # 3. Check turn completion and typing presence
            if entry.get("awaiting_turn_completion"):
                turn_finished = False

                # If status is idle or done, verify whether agent has completed response
                if status in ("idle", "done"):
                    if has_transcript(entry.get("agent_kind"), entry.get("session_id")):
                        history = await fetch_recent_history(
                            self.herdr, entry.get("agent_kind"), entry.get("session_id"), pane_id, extract_latest_response, limit=3
                        )
                        if history and history[-1].get("role") == "agent":
                            synced_ids = set(entry.get("synced_msg_ids", []))
                            if self._is_synced(synced_ids, history[-1]):
                                turn_finished = True
                        elif not history:
                            turn_finished = True
                    elif entry.get("turn_seen_working"):
                        # Read from the screen: done once Herdr saw it work and then stop.
                        # Idle right after a prompt only means the agent has not started yet.
                        turn_finished = True

                # Safety timeout cap, counted from the last sign of activity so long turns keep typing
                last_activity = max(entry.get("turn_started_at", 0), entry.get("turn_last_activity", 0))
                if now - last_activity > TYPING_TIMEOUT_SECONDS:
                    turn_finished = True

                if turn_finished:
                    entry["awaiting_turn_completion"] = False
                    entry["last_typing_sent"] = 0
                    entry["wa_in_flight"] = False
                    self._spawn(self.whatsapp.send_typing(group_jid, "paused"))

                    # Fallback for untracked raw panes without session ID if not sent yet
                    before, prompt = self._turn_screens.pop(pane_id, (None, None))
                    if not has_transcript(entry.get("agent_kind"), entry.get("session_id")):
                        output = await self.herdr.read_agent(pane_id, lines=120)
                        self._last_screens[pane_id] = output
                        if not is_terminal_still_working(output):
                            cleaned = markdown_to_whatsapp(extract_screen_answer(output, prompt, before))
                            if cleaned:
                                c_hash = norm_hash(cleaned)
                                synced_ids = set(entry.get("synced_msg_ids", []))
                                if (
                                    cleaned != entry.get("last_sent_response")
                                    and c_hash not in synced_ids
                                    and f"agent:{c_hash}" not in synced_ids
                                ):
                                    entry["last_sent_response"] = cleaned
                                    entry["synced_msg_ids"] = append_synced_ids(
                                        entry.get("synced_msg_ids", []),
                                        [c_hash, f"agent:{c_hash}"],
                                        max_bound=1000,
                                    )
                                    self.registry.save()
                                    logger.info(f"Sending fallback completed agent response to WhatsApp ({group_jid}): {cleaned[:60]}...")
                                    chunks = chunk_markdown(cleaned, max_chunk=MAX_MESSAGE_CHUNK)
                                    await self.whatsapp.send_message_chunks(group_jid, chunks, delay=0.4)
                else:
                    # Still actively working: refresh typing presence every 4s
                    if now - entry.get("last_typing_sent", 0) > 4:
                        entry["last_typing_sent"] = now
                        self._spawn(self.whatsapp.send_typing(group_jid, "composing"))
            else:
                # Not awaiting completion: ensure typing presence is stopped
                if entry.get("last_typing_sent", 0) > 0:
                    entry["last_typing_sent"] = 0
                    self._spawn(self.whatsapp.send_typing(group_jid, "paused"))

            self.last_seen_status[pane_id] = status
            self.last_seen_seq[pane_id] = seq

        for fp, entry in self.registry.data.get("agents", {}).items():
            active_pane = entry.get("active_pane_id")
            is_stale_pane = False
            if active_pane:
                if active_pane not in active_pane_ids:
                    is_stale_pane = True
                elif active_pane in live_pane_kinds and entry.get("agent_kind") and live_pane_kinds[active_pane] != entry.get("agent_kind"):
                    is_stale_pane = True

            if is_stale_pane and entry.get("status") == "online":
                entry["status"] = "offline"
                entry["active_pane_id"] = None
                entry["last_typing_sent"] = 0
                entry["awaiting_turn_completion"] = False
                entry["wa_in_flight"] = False
                self.registry.save()
                logger.info(f"Agent '{entry.get('group_name')}' went offline (pane vacated or agent changed).")
                if entry.get("group_jid"):
                    self._spawn(self.whatsapp.send_typing(entry["group_jid"], "paused"))
