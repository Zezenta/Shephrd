"""
Core Shepherd Coordinator orchestrating Herdr terminal agents and WhatsApp Community chats.
"""

import asyncio
import logging
import os
import signal
import time

from shepherd.config import (
    ALLOWED_SENDER_IDS,
    COMMUNITY_JID,
    IGNORED_CWDS,
    USER_PHONE,
    bare_whatsapp_id,
    BRIDGE_BASE_URL,
    HERDR_SOCK_PATH,
    REGISTRY_FILE,
    TYPING_TIMEOUT_SECONDS,
    MAX_MESSAGE_CHUNK,
    LOG_FILE,
    WEBHOOK_URL,
)
from shepherd.registry import ShepherdRegistry
from shepherd.clients.herdr import HerdrClient
from shepherd.clients.whatsapp import WhatsAppClient
from shepherd.parsers.history import fetch_recent_history, get_agent_history_mtime
from shepherd.parsers.terminal import (
    is_terminal_idle_prompt,
    is_terminal_still_working,
    extract_desktop_prompt,
    extract_question_dialog,
    extract_latest_response,
)
from shepherd.utils import norm_hash, chunk_markdown, append_synced_ids

logger = logging.getLogger("shepherd.coordinator")

# Every command Shepherd handles itself. Anything else goes to the agent untouched.
SHEPHERD_COMMANDS = {
    "stop", "cancel", "interrupt", "quit", "exit",
    "clear", "reset", "status", "list", "agents",
    "ping", "help", "history", "git", "diff", "read", "cat", "cwd",
    "prune", "metrics", "logs", "log", "mute", "unmute", "mode",
    "sh", "run", "exec", "keys", "key", "ctrl", "raw",
}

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
    clean_kind = (agent_kind or "agent").capitalize()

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


class ShepherdCoordinator:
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
        self.start_time = time.time()
        self.messages_forwarded = 0
        self.commands_executed = 0
        self.bridge_connected = True
        self.last_bridge_check = 0
        self._group_create_backoff = {}  # fingerprint -> (failures, next_attempt_ts)
        self._bg_tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> asyncio.Task:
        """Starts a fire-and-forget task and keeps a reference so it is not garbage collected."""
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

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
            "status": "healthy" if self.bridge_connected else "degraded",
            "bridge_connected": self.bridge_connected,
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
            await self.whatsapp.register_webhook(WEBHOOK_URL)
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

    async def sync_missing_history(self, entry: dict, limit: int = 10) -> int:
        """Fetches recent history and sends only missing messages individually to WhatsApp."""
        group_jid = entry.get("group_jid")
        if not group_jid:
            return 0

        if not entry.get("dedup_v2"):
            await self._migrate_legacy_dedup(entry)

        history = await fetch_recent_history(
            self.herdr, entry.get("agent_kind"), entry.get("session_id"),
            entry.get("active_pane_id"), extract_latest_response, limit=limit,
        )
        if not history:
            return 0

        synced_ids = set(entry.get("synced_msg_ids", []))
        missing_messages = []
        silently_synced = []

        for msg in history:
            if self._is_synced(synced_ids, msg):
                continue
            # A prompt sent from WhatsApp shows up in the transcript; don't echo it back
            if msg.get("role") == "user" and self._consume_pending_prompt(entry, msg.get("hash")):
                silently_synced.extend(self._sync_keys(msg))
                continue
            missing_messages.append(msg)

        if silently_synced:
            entry["synced_msg_ids"] = append_synced_ids(entry.get("synced_msg_ids", []), silently_synced, max_bound=1000)
            self.registry.save()

        if not missing_messages:
            return 0

        logger.info(f"Sending {len(missing_messages)} missing messages individually to WhatsApp ({group_jid})...")

        sent_ids = []
        for msg in missing_messages:
            role = msg.get("role")
            text = (msg.get("text") or "").strip()
            if not text:
                sent_ids.extend(self._sync_keys(msg))
                continue

            if role == "user":
                formatted = f"[PROMPT]\n{text}"
                should_send = not entry.get("muted") and entry.get("notification_mode") != "compact"
            else:
                formatted = text
                should_send = not entry.get("muted")

            sent_ok = True
            if should_send:
                chunks = chunk_markdown(formatted, max_chunk=MAX_MESSAGE_CHUNK)
                sent_ok = await self.whatsapp.send_message_chunks(group_jid, chunks, delay=0.4)

            if sent_ok:
                sent_ids.extend(self._sync_keys(msg))
                if role == "user":
                    entry["last_dispatched_prompt"] = text
                elif role == "agent":
                    # Turn completion is decided by the poll loop (agent idle + last reply synced);
                    # an intermediate message must not end the turn or stop the typing indicator.
                    entry["last_sent_response"] = text

        if sent_ids:
            entry["synced_msg_ids"] = append_synced_ids(entry.get("synced_msg_ids", []), sent_ids, max_bound=1000)
            self.registry.save()

        return len(missing_messages)

    async def sync_agents(self):
        """Discovers running Herdr agents, registers them, and provisions WhatsApp groups without duplication."""
        if time.time() - self.last_bridge_check > 15:
            await self.check_bridge_health()

        agents = await self.herdr.list_agents()
        snapshot = await self.herdr.get_snapshot()
        workspaces = {w["workspace_id"]: w for w in snapshot.get("workspaces", [])}
        tabs = {t["tab_id"]: t for t in snapshot.get("tabs", [])}
        live_pane_ids = {a.get("pane_id") for a in agents if a.get("pane_id")}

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
                        if g_info.get("subject") == group_title and g_jid not in claimed_jids:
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

    async def handle_whatsapp_message(self, data: dict) -> bool:
        """Handles incoming messages sent from WhatsApp into one of the agent groups."""
        chat_id = data.get("chatId")
        if not chat_id or not chat_id.endswith("@g.us"):
            return False

        fp, entry = self.registry.get_by_group_jid(chat_id)
        if not entry:
            return False

        body = (data.get("body") or "").strip()
        if not body:
            return True

        if not self.is_authorized_sender(data):
            # Handled (so the bridge does not forward it elsewhere) but never acted upon
            logger.warning(
                f"Ignoring message in '{entry.get('group_name')}' from unauthorized sender "
                f"'…{bare_whatsapp_id(data.get('senderId') or '')[-4:]}'"
            )
            return True

        target_pane = entry.get("active_pane_id")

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
            if cmd in ("stop", "cancel", "interrupt", "quit", "exit"):
                logger.info(f"Received stop/interrupt command '{cmd}' for pane {target_pane}")
                if target_pane:
                    await self.herdr.send_keys_agent(target_pane, "C-c")
                entry["wa_in_flight"] = False
                entry["awaiting_turn_completion"] = False
                entry["last_typing_sent"] = 0
                self.registry.save()
                self._spawn(self.whatsapp.send_typing(chat_id, "paused"))
                await self.whatsapp.send_message(
                    chat_id,
                    f"🛑 *[Shepherd]* Interrupt signal (`Ctrl+C`) sent to agent pane `{target_pane}`."
                )
                return True

            elif cmd in ("clear", "reset"):
                logger.info(f"Received clear/reset command for pane {target_pane}")
                entry["wa_in_flight"] = False
                entry["awaiting_turn_completion"] = False
                entry["last_typing_sent"] = 0
                self.registry.save()
                self._spawn(self.whatsapp.send_typing(chat_id, "paused"))
                await self.whatsapp.send_message(
                    chat_id,
                    f"🧹 *[Shepherd]* State reset for pane `{target_pane}`. In-flight flags and typing status cleared."
                )
                return True

            elif cmd == "history":
                limit = 5
                if args and args[0].isdigit():
                    limit = max(1, min(int(args[0]), 20))

                logger.info(f"Received history command (limit={limit}) for pane {target_pane}")
                agent_kind = entry.get("agent_kind")
                session_id = entry.get("session_id")
                history = await fetch_recent_history(
                    self.herdr, agent_kind, session_id, target_pane, extract_latest_response, limit=limit
                )
                if not history:
                    await self.whatsapp.send_message(chat_id, "📜 *[Shepherd]* No recent history found for this session.")
                else:
                    lines = [f"📜 *[Recent History ({len(history)} messages)]*"]
                    for msg in history:
                        role_tag = "👤 *User*" if msg.get("role") == "user" else "🤖 *Agent*"
                        content = msg.get("text", "").strip()
                        if len(content) > 300:
                            content = content[:300] + "..."
                        lines.append(f"\n{role_tag}:\n{content}")
                    await self._reply(chat_id, "\n".join(lines))
                return True

            elif cmd in ("keys", "key", "ctrl", "raw"):
                if not args:
                    await self.whatsapp.send_message(chat_id, "⚠️ *[Shepherd]* Usage: `/keys <key>` (e.g. `/keys C-c` or `/ctrl c`)")
                    return True
                keys_to_send = " ".join(args)
                if cmd == "ctrl" and len(args) == 1 and len(args[0]) == 1:
                    keys_to_send = f"C-{args[0]}"
                if target_pane:
                    await self.herdr.send_keys_agent(target_pane, keys_to_send)
                    await self.whatsapp.send_message(
                        chat_id,
                        f"⌨️ *[Shepherd]* Sent key(s) `{keys_to_send}` to agent pane `{target_pane}`."
                    )
                return True

            elif cmd == "status":
                ws_name = entry.get("workspace") or "unknown"
                agent_kind = entry.get("agent_kind") or "agent"
                status = entry.get("status") or "unknown"
                sess_id = entry.get("session_id") or "N/A"
                cwd = entry.get("cwd") or "N/A"
                in_flight = "Yes" if entry.get("wa_in_flight") or entry.get("awaiting_turn_completion") else "No"
                synced_count = len(entry.get("synced_msg_ids", []))
                muted_str = "Yes 🔕" if entry.get("muted") else "No 🔔"
                mode_str = entry.get("notification_mode", "full")
                msg = (
                    f"📊 *[Shepherd Status]*\n"
                    f"• *Workspace:* {ws_name}\n"
                    f"• *Agent:* {agent_kind}\n"
                    f"• *Pane:* `{target_pane}`\n"
                    f"• *Status:* {status}\n"
                    f"• *Muted:* {muted_str}\n"
                    f"• *Mode:* {mode_str}\n"
                    f"• *In-Flight / Busy:* {in_flight}\n"
                    f"• *Synced Msgs:* {synced_count}\n"
                    f"• *Session:* `{sess_id}`\n"
                    f"• *Path:* `{cwd}`"
                )
                await self.whatsapp.send_message(chat_id, msg)
                return True

            elif cmd == "mute":
                entry["muted"] = True
                self.registry.save()
                await self.whatsapp.send_message(
                    chat_id,
                    "🔕 *[Shepherd]* Agent muted. Turn broadcasts paused. You will still receive [Approval Needed] prompts."
                )
                return True

            elif cmd == "unmute":
                entry["muted"] = False
                self.registry.save()
                await self.whatsapp.send_message(
                    chat_id,
                    "🔔 *[Shepherd]* Agent unmuted. Normal message broadcasts resumed."
                )
                return True

            elif cmd == "mode":
                current_mode = entry.get("notification_mode", "full")
                if args and args[0].lower() in ("compact", "full"):
                    new_mode = args[0].lower()
                    entry["notification_mode"] = new_mode
                    self.registry.save()
                    if new_mode == "compact":
                        await self.whatsapp.send_message(
                            chat_id,
                            "🎛️ *[Shepherd Mode]* Notification mode set to *compact* (desktop prompt echoes disabled; only final turn completions will be sent)."
                        )
                    else:
                        await self.whatsapp.send_message(
                            chat_id,
                            "🎛️ *[Shepherd Mode]* Notification mode set to *full* (all desktop prompts and turn completions will be sent)."
                        )
                else:
                    await self.whatsapp.send_message(
                        chat_id,
                        f"🎛️ *[Shepherd Mode]* Current mode: *{current_mode}*. Usage: `/mode compact` or `/mode full`."
                    )
                return True

            elif cmd in ("list", "agents"):
                agents = await self.herdr.list_agents()
                if not agents:
                    await self.whatsapp.send_message(chat_id, "📋 *[Shepherd]* No active Herdr agents detected.")
                else:
                    lines = ["📋 *[Active Herdr Agents]*"]
                    for a in agents:
                        p = a.get("pane_id", "?")
                        k = a.get("agent", "agent")
                        s = a.get("agent_status", "unknown")
                        d = os.path.basename(a.get("cwd", "")) or "root"
                        lines.append(f"• `{p}` | *{d}* ({k}) — `{s}`")
                    await self._reply(chat_id, "\n".join(lines))
                return True

            elif cmd in ("git", "diff"):
                cwd = entry.get("cwd") or os.getcwd()
                if not os.path.exists(cwd):
                    await self.whatsapp.send_message(chat_id, f"⚠️ *[Shepherd]* Working directory `{cwd}` does not exist.")
                    return True

                subcmd = ["status", "-s"]
                if cmd == "diff" or (args and args[0] == "diff"):
                    subcmd = ["diff", "--stat"]

                try:
                    proc = await asyncio.create_subprocess_exec(
                        "git", *subcmd,
                        cwd=cwd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    stdout, stderr = await proc.communicate()
                    out = stdout.decode("utf-8", errors="replace").strip()
                    err = stderr.decode("utf-8", errors="replace").strip()

                    if proc.returncode != 0:
                        await self.whatsapp.send_message(chat_id, f"⚠️ *[Git Error]*\n`{err or 'Failed to run git'}`")
                    elif not out:
                        await self.whatsapp.send_message(chat_id, f"🌿 *[Git]* Working tree is clean (no uncommitted changes).")
                    else:
                        title = "📊 *[Git Diff Summary]*" if "diff" in subcmd else "🌿 *[Git Status]*"
                        await self.whatsapp.send_message(chat_id, f"{title}\n```\n{out[:2500]}\n```")
                except Exception as e:
                    await self.whatsapp.send_message(chat_id, f"⚠️ *[Git Error]*: {e}")
                return True

            elif cmd in ("read", "cat"):
                if not args:
                    await self.whatsapp.send_message(chat_id, "⚠️ *[Shepherd]* Usage: `/read <filename>` (e.g. `/read README.md`)")
                    return True

                cwd = entry.get("cwd")
                if not cwd or not os.path.isdir(cwd):
                    await self.whatsapp.send_message(chat_id, f"⚠️ *[Shepherd]* Working directory `{cwd}` does not exist.")
                    return True
                rel_path = " ".join(args).strip()
                root = os.path.realpath(cwd)
                target_path = os.path.realpath(os.path.join(root, os.path.expanduser(rel_path)))
                # Only files inside the agent's workspace (symlinks resolved) can be read
                if os.path.commonpath([root, target_path]) != root:
                    await self.whatsapp.send_message(
                        chat_id, f"⛔ *[Shepherd]* `{rel_path}` is outside the workspace `{cwd}`."
                    )
                    return True

                if not os.path.exists(target_path):
                    await self.whatsapp.send_message(chat_id, f"❌ *[Shepherd]* File not found: `{rel_path}`")
                    return True

                if os.path.isdir(target_path):
                    entries = os.listdir(target_path)[:30]
                    dir_list = "\n".join(f"• {e}/" if os.path.isdir(os.path.join(target_path, e)) else f"• {e}" for e in entries)
                    await self.whatsapp.send_message(chat_id, f"📁 *[Directory Contents ({rel_path})]*\n{dir_list}")
                    return True

                try:
                    with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                        lines = [f.readline() for _ in range(60)]
                        content = "".join(lines).strip()
                        if not content:
                            content = "_(File is empty)_"
                        elif len(content) > 3000:
                            content = content[:3000] + "\n... (truncated)"
                    ext = os.path.splitext(target_path)[1].lstrip(".") or ""
                    msg = f"📄 *[{os.path.basename(target_path)}]*\n```{ext}\n{content}\n```"
                    await self.whatsapp.send_message(chat_id, msg)
                except Exception as e:
                    await self.whatsapp.send_message(chat_id, f"⚠️ *[File Read Error]*: {e}")
                return True

            elif cmd == "cwd":
                cwd = entry.get("cwd") or "N/A"
                ws = entry.get("workspace") or "N/A"
                await self.whatsapp.send_message(chat_id, f"📁 *[Workspace Directory]*\n• *Name:* {ws}\n• *Path:* `{cwd}`")
                return True

            elif cmd == "prune":
                hours = 72.0
                if args:
                    try:
                        hours = max(1.0, float(args[0]))
                    except ValueError:
                        pass
                pruned = self.registry.prune_stale_agents(max_offline_hours=hours)
                await self.whatsapp.send_message(
                    chat_id,
                    f"🧹 *[Shepherd Prune]* Removed {pruned} stale offline agent session(s) (inactive > {hours:.1f}h)."
                )
                return True

            elif cmd == "metrics":
                m = self.get_metrics()
                msg = (
                    f"📈 *[Shepherd Metrics]*\n"
                    f"• *Status:* {m['status']}\n"
                    f"• *Uptime:* {m['uptime_human']}\n"
                    f"• *Agents:* {m['online_agents']} online / {m['offline_agents']} offline ({m['total_registered_agents']} total)\n"
                    f"• *Commands Executed:* {m['commands_executed']}\n"
                    f"• *Messages Forwarded:* {m['messages_forwarded']}"
                )
                await self.whatsapp.send_message(chat_id, msg)
                return True

            elif cmd in ("logs", "log"):
                limit = 20
                if args and args[0].isdigit():
                    limit = max(5, min(int(args[0]), 100))

                log_lines = []
                if os.path.exists(LOG_FILE):
                    try:
                        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                            all_lines = f.readlines()
                            log_lines = [l.rstrip() for l in all_lines[-limit:]]
                    except Exception as e:
                        logger.error(f"Failed to read log file {LOG_FILE}: {e}")

                if not log_lines:
                    try:
                        proc = await asyncio.create_subprocess_exec(
                            "journalctl", "--user", "-u", "shepherd.service", "-n", str(limit), "--no-pager",
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                        )
                        stdout, _ = await proc.communicate()
                        out = stdout.decode("utf-8", errors="replace").strip()
                        if out:
                            log_lines = out.splitlines()
                    except Exception:
                        pass

                if not log_lines:
                    await self.whatsapp.send_message(chat_id, "📜 *[Shepherd Logs]* No log entries available.")
                else:
                    joined = "\n".join(log_lines)
                    if len(joined) > 3500:
                        joined = joined[-3500:]
                    await self.whatsapp.send_message(
                        chat_id,
                        f"📜 *[Shepherd Daemon Logs (last {len(log_lines)} lines)]*\n```\n{joined}\n```"
                    )
                return True

            elif cmd == "ping":
                await self.whatsapp.send_message(chat_id, "🏓 *[Shepherd]* Pong! Daemon & bridge connection alive.")
                return True

            elif cmd in ("sh", "run", "exec"):
                if not args:
                    await self.whatsapp.send_message(chat_id, "⚠️ *[Shepherd]* Usage: `/sh <command>` (e.g. `/sh pytest` or `/sh git log -n 3`)")
                    return True

                cmd_str = " ".join(args).strip()
                cwd = entry.get("cwd") or os.getcwd()
                if not os.path.exists(cwd):
                    await self.whatsapp.send_message(chat_id, f"⚠️ *[Shepherd]* Working directory `{cwd}` does not exist.")
                    return True

                logger.info(f"Executing remote shell command in {cwd}: {cmd_str}")
                try:
                    proc = await asyncio.create_subprocess_shell(
                        cmd_str,
                        cwd=cwd,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        start_new_session=True,  # own process group, so a timeout kills children too
                    )
                    try:
                        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
                    except asyncio.TimeoutError:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        await proc.wait()
                        await self.whatsapp.send_message(chat_id, f"⏱️ *[Command Timed Out]* `/sh {cmd_str}` exceeded 20s timeout.")
                        return True

                    out = stdout.decode("utf-8", errors="replace").strip()
                    err = stderr.decode("utf-8", errors="replace").strip()
                    code = proc.returncode

                    result_lines = []
                    if out:
                        result_lines.append(out)
                    if err:
                        result_lines.append(f"[STDERR]\n{err}")
                    if not result_lines:
                        result_lines.append("_(Command completed with empty output)_")

                    full_output = "\n".join(result_lines)
                    if len(full_output) > 3200:
                        full_output = full_output[:3200] + "\n... (truncated)"

                    icon = "✅" if code == 0 else "❌"
                    reply = f"{icon} *[Shell: `{cmd_str}` (exit {code})]*\n```bash\n{full_output}\n```"
                    await self.whatsapp.send_message(chat_id, reply)
                except Exception as e:
                    await self.whatsapp.send_message(chat_id, f"⚠️ *[Shell Error]*: {e}")
                return True

            elif cmd == "help":
                msg = (
                    f"ℹ️ *[Shepherd Commands]*\n\n"
                    f"• `/stop` o `/quit`: Interrumpe la acción actual del agente (Ctrl+C).\n"
                    f"• `/clear`: Limpia el estado de escritura y banderas en espera.\n"
                    f"• `/status`: Muestra el estado del agente, pane, modo y sesión.\n"
                    f"• `/mute` o `/unmute`: Silencia o activa las alertas automáticas del agente.\n"
                    f"• `/mode [compact|full]`: Configura el modo de notificaciones.\n"
                    f"• `/sh <comando>`: Ejecuta un comando de shell en el workspace con timeout.\n"
                    f"• `/history [N]`: Muestra los últimos N mensajes de la sesión.\n"
                    f"• `/git` o `/diff`: Muestra el status o diff de git en el workspace.\n"
                    f"• `/read <archivo>`: Lee las primeras líneas de un archivo del workspace.\n"
                    f"• `/cwd`: Muestra la ruta actual del workspace del agente.\n"
                    f"• `/prune [horas]`: Limpia sesiones inactivas antiguas del registro.\n"
                    f"• `/metrics`: Muestra estadísticas de uptime y mensajes.\n"
                    f"• `/logs [N]`: Muestra las últimas N líneas del log del daemon.\n"
                    f"• `/keys <tecla>` o `/ctrl <letra>`: Envía teclas de control al terminal.\n"
                    f"• `/list`: Lista todos los agentes y panes activos en Herdr.\n"
                    f"• `/ping`: Verifica conectividad con el daemon.\n"
                    f"• `/help`: Muestra este mensaje de ayuda.\n\n"
                    f"_(También sirven los prefijos `-` y `!`, como `-git` o `!read`. Sin prefijo solo se reconocen "
                    f"mensajes de una palabra, como `status`, `git` o `clear`, y `history 5` / `logs 50`.)_\n\n"
                    f"• `//comando`: envía `/comando` al agente sin que Shepherd lo intercepte (ej. `//clear` en Claude).\n\n"
                    f"Cualquier otro mensaje se enviará directamente como prompt al agente."
                )
                await self.whatsapp.send_message(chat_id, msg)
                return True

        # Verify if entry is offline or has no active pane
        entry_status = entry.get("status", "offline")
        expected_kind = entry.get("agent_kind")

        if entry_status == "offline" or not target_pane:
            await self.whatsapp.send_message(
                chat_id,
                f"⚠️ *[Shepherd]* Agent *{entry.get('group_name')}* is currently offline (no active terminal pane attached).\n"
                f"Start or resume this agent in Herdr to reconnect."
            )
            return True

        # Safety check: verify live agent in target_pane matches expected agent_kind
        agents = await self.herdr.list_agents()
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
            return True

        logger.info(f"Routing WhatsApp message from '{chat_id}' to pane '{target_pane}': {body}")

        clean_body = body.strip()
        self.messages_forwarded += 1
        entry["wa_in_flight"] = True
        entry["awaiting_turn_completion"] = True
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

        ok = await self.herdr.prompt_agent(target_pane, body)
        if not ok:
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

        return True

    async def poll_agent_terminal_changes(self):
        """Polls active agent panes in Herdr for state transitions, questions, and completions."""
        agents = await self.herdr.list_agents()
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

            # 1. Check for blocked / approval state
            if status == "blocked" and prev_status != "blocked":
                entry["awaiting_turn_completion"] = False
                entry["last_typing_sent"] = 0
                self._spawn(self.whatsapp.send_typing(group_jid, "paused"))
                output = await self.herdr.read_agent(pane_id, lines=30)
                question = extract_question_dialog(output)
                logger.info(f"Pane '{pane_id}' blocked; sending approval request to WhatsApp ({group_jid})")
                await self.whatsapp.send_message(
                    group_jid,
                    f"⚠️ *[Approval Needed]*\n\n{question}\n\n_(Reply directly here to respond)_"
                )

            # 2. When agent starts working (e.g. prompt entered on desktop)
            elif status == "working" and prev_status not in ("working", None):
                entry["awaiting_turn_completion"] = True
                entry["turn_started_at"] = now
                entry["last_typing_sent"] = now
                self._spawn(self.whatsapp.send_typing(group_jid, "composing"))

                # Fallback for untracked raw panes without transcript session
                if sent_count == 0 and not entry.get("session_id"):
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
                    if entry.get("session_id"):
                        history = await fetch_recent_history(
                            self.herdr, entry.get("agent_kind"), entry.get("session_id"), pane_id, extract_latest_response, limit=3
                        )
                        if history and history[-1].get("role") == "agent":
                            synced_ids = set(entry.get("synced_msg_ids", []))
                            if self._is_synced(synced_ids, history[-1]):
                                turn_finished = True
                        elif not history:
                            turn_finished = True
                    else:
                        output = await self.herdr.read_agent(pane_id, lines=40)
                        if is_terminal_idle_prompt(output):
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
                    if not entry.get("session_id"):
                        output = await self.herdr.read_agent(pane_id, lines=80)
                        if not is_terminal_still_working(output):
                            cleaned = extract_latest_response(output)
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
