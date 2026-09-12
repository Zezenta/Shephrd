#!/home/user/.hermes/hermes-agent/venv/bin/python
"""
Shepherd: Herdr-to-WhatsApp Community Multi-Agent Coordinator Daemon

Connects Herdr agents to dedicated WhatsApp group chats inside the "Shepherd"
Community container (120363000000000008@g.us).
- Automatically provisions WhatsApp groups for each detected agent in Herdr.
- Fingerprints agents by Session ID and workspace so resumes link to the same chat.
- Bi-directional routing: WhatsApp messages route to `herdr agent prompt`.
- Syncs desktop user prompts with `[PROMPT]` prefix.
- Notifies and handles approval dialogs when agents are `blocked`.
- Reports turn completions when agents become `done`.
"""

import asyncio
import glob
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from aiohttp import web

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [Shepherd] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("shepherd")

# Configuration
COMMUNITY_JID = "120363000000000008@g.us"
USER_PHONE = "15550000001@s.whatsapp.net"
USER_LID = "10000000000001@lid"
BRIDGE_BASE_URL = os.environ.get("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:3100")
HERDR_SOCK_PATH = os.path.expanduser("~/.config/herdr/herdr.sock")
REGISTRY_FILE = os.path.expanduser("~/Desktop/Coding/herdr-whatsapp/shepherd_registry.json")
WEBHOOK_PORT = int(os.environ.get("SHEPHERD_WEBHOOK_PORT", 3150))
WEBHOOK_URL = f"http://127.0.0.1:{WEBHOOK_PORT}/webhook"


class ShepherdRegistry:
    def __init__(self, filepath: str):
        self.filepath = filepath
        self.data = self._load()

    def _load(self) -> dict:
        if os.path.exists(self.filepath):
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Failed to load registry: {e}")
        return {"agents": {}, "community_jid": COMMUNITY_JID}

    def save(self):
        try:
            with open(self.filepath, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to save registry: {e}")

    def get_by_fingerprint(self, fp: str) -> dict | None:
        return self.data.get("agents", {}).get(fp)

    def get_by_group_jid(self, group_jid: str) -> tuple[str, dict] | tuple[None, None]:
        for fp, entry in self.data.get("agents", {}).items():
            if entry.get("group_jid") == group_jid:
                return fp, entry
        return None, None

    def register_agent(self, fp: str, entry: dict):
        if "agents" not in self.data:
            self.data["agents"] = {}
        self.data["agents"][fp] = entry
        self.save()


class HerdrClient:
    """Client for interacting with Herdr over UNIX domain socket and CLI."""

    def __init__(self, sock_path: str):
        self.sock_path = sock_path

    async def send_socket_request(self, method: str, params: dict, req_id: str = "shepherd_req") -> dict:
        reader, writer = await asyncio.open_unix_connection(self.sock_path)
        try:
            req = {"id": req_id, "method": method, "params": params}
            payload = (json.dumps(req) + "\n").encode("utf-8")
            writer.write(payload)
            await writer.drain()

            raw_data = await reader.readline()
            if not raw_data:
                return {}
            return json.loads(raw_data.decode("utf-8"))
        finally:
            writer.close()
            await writer.wait_closed()

    async def get_snapshot(self) -> dict:
        res = await self.send_socket_request("session.snapshot", {})
        return res.get("result", {}).get("snapshot", {})

    async def list_agents(self) -> list[dict]:
        proc = await asyncio.create_subprocess_exec(
            "herdr", "agent", "list",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        try:
            data = json.loads(stdout.decode("utf-8"))
            return data.get("result", {}).get("agents", [])
        except Exception:
            return []

    async def prompt_agent(self, target: str, text: str) -> bool:
        """Sends text to agent pane via herdr agent prompt."""
        proc = await asyncio.create_subprocess_exec(
            "herdr", "agent", "prompt", target, text,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            logger.warning(f"herdr agent prompt {target} failed: {stderr.decode('utf-8')}")
            # Fallback to pane run
            p_fallback = await asyncio.create_subprocess_exec(
                "herdr", "pane", "run", target, text,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await p_fallback.communicate()
            return p_fallback.returncode == 0
        return True

    async def send_keys_agent(self, target: str, *keys: str) -> bool:
        proc = await asyncio.create_subprocess_exec(
            "herdr", "agent", "send-keys", target, *keys,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        return proc.returncode == 0

    async def read_agent(self, target: str, lines: int = 60) -> str:
        proc = await asyncio.create_subprocess_exec(
            "herdr", "agent", "read", target, "--source", "recent-unwrapped", "--lines", str(lines),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        return stdout.decode("utf-8", errors="replace")


class WhatsAppClient:
    """Client for calling the WhatsApp bridge endpoints."""

    def __init__(self, base_url: str):
        self.base_url = base_url

    async def _post_json(self, endpoint: str, body: dict) -> dict:
        url = f"{self.base_url}{endpoint}"
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._sync_req, req)

    async def _get_json(self, endpoint: str) -> dict:
        url = f"{self.base_url}{endpoint}"
        req = urllib.request.Request(url, method="GET")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._sync_req, req)

    def _sync_req(self, req) -> dict:
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            logger.error(f"HTTP request to bridge failed ({req.full_url}): {e}")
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

    async def send_message(self, chat_id: str, message: str) -> bool:
        res = await self._post_json("/send", {"chatId": chat_id, "message": message})
        return res.get("success", False)

    async def send_typing(self, chat_id: str, status: str = "composing") -> bool:
        res = await self._post_json("/typing", {"chatId": chat_id, "status": status})
        return res.get("success", False)

    async def get_groups(self) -> dict:
        return await self._get_json("/groups")


class ShepherdCoordinator:
    def __init__(self):
        self.registry = ShepherdRegistry(REGISTRY_FILE)
        self.herdr = HerdrClient(HERDR_SOCK_PATH)
        self.whatsapp = WhatsAppClient(BRIDGE_BASE_URL)
        self.last_seen_output = {}  # pane_id -> text
        self.last_seen_status = {}  # pane_id -> status
        self.last_seen_seq = {}     # pane_id -> seq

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

    def find_existing_agent_entry(self, agent_dict: dict, ws_dict: dict, fp: str) -> tuple[str | None, dict | None]:
        """Finds an existing registry entry across multiple identifiers to prevent duplicate groups."""
        # 1. Direct fingerprint match
        entry = self.registry.get_by_fingerprint(fp)
        if entry:
            return fp, entry

        agent_kind = agent_dict.get("agent") or "unknown"
        agent_session = agent_dict.get("agent_session") or {}
        sess_val = agent_session.get("value")
        cwd = agent_dict.get("cwd", "")
        ws_id = agent_dict.get("workspace_id")
        ws_label = ws_dict.get("label") or os.path.basename(cwd) or "workspace"
        expected_title = f"📁 {ws_label} ({agent_kind.capitalize()})"

        agents = self.registry.data.get("agents", {})

        # 2. Match by session ID if present
        if sess_val:
            for existing_fp, existing in agents.items():
                if existing.get("session_id") == sess_val:
                    return existing_fp, existing

        # 3. Match by exact group name
        for existing_fp, existing in agents.items():
            if existing.get("group_name") == expected_title:
                return existing_fp, existing

        # 4. Match by exact cwd + agent_kind
        if cwd:
            for existing_fp, existing in agents.items():
                if existing.get("cwd") == cwd and existing.get("agent_kind") == agent_kind:
                    return existing_fp, existing

        # 5. Match by workspace label + agent_kind
        for existing_fp, existing in agents.items():
            if existing.get("workspace") == ws_label and existing.get("agent_kind") == agent_kind:
                return existing_fp, existing

        # 6. Match by workspace_id + agent_kind
        if ws_id:
            for existing_fp, existing in agents.items():
                if existing.get("workspace_id") == ws_id and existing.get("agent_kind") == agent_kind:
                    return existing_fp, existing

        return None, None

    def get_agy_history(self, session_id: str, limit: int = 10) -> list[dict]:
        """Retrieves recent conversation history from an Antigravity CLI transcript."""
        transcript_path = os.path.expanduser(
            f"~/.gemini/antigravity-cli/brain/{session_id}/.system_generated/logs/transcript.jsonl"
        )
        full_path = os.path.expanduser(
            f"~/.gemini/antigravity-cli/brain/{session_id}/.system_generated/logs/transcript_full.jsonl"
        )
        if not os.path.exists(transcript_path):
            return []

        full_lines = {}
        if os.path.exists(full_path):
            try:
                with open(full_path, "r", encoding="utf-8") as f:
                    for idx, line in enumerate(f):
                        try:
                            full_lines[idx] = json.loads(line)
                        except Exception:
                            pass
            except Exception as e:
                logger.warning(f"Error reading transcript_full {session_id}: {e}")

        messages = []
        try:
            with open(transcript_path, "r", encoding="utf-8") as f:
                for idx, line in enumerate(f):
                    try:
                        data = json.loads(line)
                    except Exception:
                        continue

                    source = data.get("source")
                    msg_type = data.get("type")

                    if source == "USER_EXPLICIT" and msg_type == "USER_INPUT":
                        content = data.get("content", "")
                        m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", content, re.DOTALL)
                        if m:
                            text = m.group(1).strip()
                        else:
                            text = re.sub(r"<[^>]+>.*?</[^>]+>", "", content, flags=re.DOTALL).strip()
                            if not text:
                                text = content.strip()
                        if text:
                            messages.append({"role": "user", "text": text})

                    elif source == "MODEL" and msg_type == "PLANNER_RESPONSE":
                        if "content" in data.get("truncated_fields", []):
                            full_data = full_lines.get(idx, {})
                            content = full_data.get("content", "")
                        else:
                            content = data.get("content", "")
                        if content and isinstance(content, str):
                            text = content.strip()
                            if text:
                                messages.append({"role": "agent", "text": text})
        except Exception as e:
            logger.error(f"Failed to read agy transcript {session_id}: {e}")

        return messages[-limit:]

    def get_codex_history(self, session_id: str, limit: int = 10) -> list[dict]:
        """Retrieves recent conversation history from a Codex session rollout."""
        pattern = os.path.expanduser(f"~/.codex/sessions/**/rollout-*{session_id}*.jsonl")
        matches = glob.glob(pattern, recursive=True)
        if not matches:
            return []
        session_file = matches[0]

        messages = []
        try:
            with open(session_file, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        item = json.loads(line)
                    except Exception:
                        continue

                    payload = item.get("payload", {})
                    if payload.get("type") != "message":
                        continue

                    role = payload.get("role")
                    content_list = payload.get("content", [])

                    if role == "user":
                        for c in content_list:
                            text = c.get("text", "")
                            if text.startswith("# AGENTS.md instructions") or text.startswith("<environment_context>"):
                                continue
                            if text.strip():
                                messages.append({"role": "user", "text": text.strip()})
                    elif role == "assistant":
                        for c in content_list:
                            text = c.get("text", "")
                            if text.strip():
                                if messages and messages[-1]["role"] == "agent":
                                    messages[-1]["text"] = text.strip()
                                else:
                                    messages.append({"role": "agent", "text": text.strip()})
        except Exception as e:
            logger.error(f"Failed to read codex session {session_id}: {e}")

        return messages[-limit:]

    async def fetch_recent_history(self, agent_kind: str, session_id: str | None, pane_id: str | None, limit: int = 10) -> list[dict]:
        """Fetches up to `limit` recent messages between user and agent."""
        if agent_kind == "agy" and session_id:
            h = self.get_agy_history(session_id, limit=limit)
            if h:
                return h
        elif agent_kind == "codex" and session_id:
            h = self.get_codex_history(session_id, limit=limit)
            if h:
                return h

        if pane_id:
            try:
                output = await self.herdr.read_agent(pane_id, lines=120)
                cleaned = self._extract_latest_response(output)
                if cleaned:
                    return [{"role": "agent", "text": cleaned}]
            except Exception:
                pass
        return []

    async def send_history_context(self, group_jid: str, messages: list[dict]):
        """Formats and sends recent conversation context to the agent WhatsApp group."""
        if not messages:
            return

        header = f"📜 *[Contexto Inicial - Últimos {len(messages)} mensajes]*\n" + "─" * 28 + "\n\n"
        max_len = 3500
        blocks = []
        current_block = header

        for idx, msg in enumerate(messages):
            role_icon = "👤 *User:*" if msg["role"] == "user" else "🤖 *Agent:*"
            text = msg["text"].strip()
            if len(text) > 1200:
                text = text[:1200] + "\n... _(texto truncado)_"

            item_str = f"{role_icon}\n{text}\n\n" + ("─" * 20 + "\n\n" if idx < len(messages) - 1 else "")

            if len(current_block) + len(item_str) > max_len:
                blocks.append(current_block.strip())
                current_block = item_str
            else:
                current_block += item_str

        if current_block.strip():
            blocks.append(current_block.strip())

        for block in blocks:
            await self.whatsapp.send_message(group_jid, block)
            await asyncio.sleep(0.5)

    async def sync_agents(self):
        """Discovers running Herdr agents, registers them, and provisions WhatsApp groups without duplication."""
        agents = await self.herdr.list_agents()
        snapshot = await self.herdr.get_snapshot()
        workspaces = {w["workspace_id"]: w for w in snapshot.get("workspaces", [])}

        for agent in agents:
            pane_id = agent.get("pane_id")
            if not pane_id:
                continue

            cwd = agent.get("cwd", "")
            ws_id = agent.get("workspace_id")
            ws = workspaces.get(ws_id, {})
            ws_label = ws.get("label") or os.path.basename(cwd) or "workspace"
            agent_kind = agent.get("agent") or "agent"
            sess_val = (agent.get("agent_session") or {}).get("value")

            fp = self.compute_fingerprint(agent, ws)

            # Ignore root home directory sessions (~ / /home/user) or blacklisted fingerprints
            ignored_fps = self.registry.data.get("ignored_fingerprints", [])
            if cwd == "/home/user" or ws_label == "~":
                continue
            if (
                fp in ignored_fps
                or (sess_val and f"{agent_kind}:{sess_val}" in ignored_fps)
                or (sess_val and sess_val in ignored_fps)
            ):
                continue

            existing_fp, existing = self.find_existing_agent_entry(agent, ws, fp)

            if existing:
                # Update fingerprint alias if session was discovered
                if existing_fp != fp:
                    self.registry.register_agent(fp, existing)

                session_changed = False
                if sess_val and existing.get("session_id") != sess_val:
                    existing["session_id"] = sess_val
                    existing["history_synced"] = False
                    session_changed = True

                if existing.get("active_pane_id") != pane_id or existing.get("status") == "offline":
                    old_status = existing.get("status")
                    existing["active_pane_id"] = pane_id
                    existing["workspace_id"] = ws_id
                    existing["tab_id"] = agent.get("tab_id")
                    existing["cwd"] = cwd
                    existing["status"] = "online"
                    existing["last_active_at"] = time.time()
                    self.registry.save()

                    if old_status == "offline":
                        await self.whatsapp.send_message(
                            existing["group_jid"],
                            f"🟢 *[Shepherd]* Agent reconnected in workspace *{ws_label}* (pane `{pane_id}`). Direct link active."
                        )

                # Sync initial history if this session hasn't synced history yet
                if sess_val and not existing.get("history_synced"):
                    existing["history_synced"] = True
                    self.registry.save()
                    history = await self.fetch_recent_history(agent_kind, sess_val, pane_id, limit=10)
                    if history:
                        logger.info(f"Syncing initial history ({len(history)} msgs) to {existing['group_jid']}")
                        await self.send_history_context(existing["group_jid"], history)
            else:
                group_title = f"📁 {ws_label} ({agent_kind.capitalize()})"

                # Safety check: see if a WhatsApp group with this exact title already exists on WhatsApp
                existing_wa_jid = None
                groups_res = await self.whatsapp.get_groups()
                if groups_res.get("success"):
                    for g_jid, g_info in groups_res.get("groups", {}).items():
                        if g_info.get("subject") == group_title:
                            existing_wa_jid = g_jid
                            logger.info(f"Reusing existing WhatsApp group '{group_title}' ({g_jid}) instead of creating duplicate.")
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
                        "tab_id": agent.get("tab_id"),
                        "active_pane_id": pane_id,
                        "agent_kind": agent_kind,
                        "session_id": sess_val,
                        "fingerprint": fp,
                        "status": "online",
                        "created_at": time.time(),
                        "last_active_at": time.time(),
                        "history_synced": True,
                    }
                    self.registry.register_agent(fp, entry)

                    await self.whatsapp.send_message(
                        group_jid,
                        f"🐑 *[Shepherd]* Direct line established with *{ws_label} ({agent_kind})*.\n"
                        f"• Workspace: `{cwd}`\n"
                        f"• Pane: `{pane_id}`\n\n"
                        f"Messages sent here route directly to this agent. When you type on your computer, desktop prompts will appear with `[PROMPT]`."
                    )

                    history = await self.fetch_recent_history(agent_kind, sess_val, pane_id, limit=10)
                    if history:
                        logger.info(f"Syncing initial history ({len(history)} msgs) to new group {group_jid}")
                        await self.send_history_context(group_jid, history)
                else:
                    logger.error(f"Failed to create community group for {group_title}")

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

        sender_id = data.get("senderId", "")
        is_from_user = (
            USER_PHONE in sender_id
            or USER_LID in sender_id
            or not data.get("fromMe", False)
        )

        if not is_from_user:
            return True

        target_pane = entry.get("active_pane_id")
        logger.info(f"Routing WhatsApp message from '{chat_id}' to pane '{target_pane}': {body}")

        clean_body = body.strip()
        entry["wa_in_flight"] = True
        entry["last_wa_message"] = clean_body
        entry["last_wa_timestamp"] = time.time()
        entry["last_dispatched_prompt"] = clean_body
        wa_prompts = entry.setdefault("wa_prompts", [])
        wa_prompts.append(clean_body)
        if len(wa_prompts) > 30:
            wa_prompts.pop(0)

        # Immediately set writing presence so user sees feedback right away
        asyncio.create_task(self.whatsapp.send_typing(chat_id, "composing"))

        last_status = self.last_seen_status.get(target_pane)
        if last_status == "blocked":
            await self.herdr.prompt_agent(target_pane, body)
        else:
            await self.herdr.prompt_agent(target_pane, body)

        return True

    async def poll_agent_terminal_changes(self):
        """Polls active agent panes in Herdr for state transitions, questions, and completions."""
        agents = await self.herdr.list_agents()
        active_pane_ids = set()

        for agent in agents:
            pane_id = agent.get("pane_id")
            if not pane_id:
                continue
            active_pane_ids.add(pane_id)

            status = agent.get("agent_status")
            seq = agent.get("state_change_seq", 0)
            prev_status = self.last_seen_status.get(pane_id)
            prev_seq = self.last_seen_seq.get(pane_id, -1)

            entry = None
            for fp_key, e in self.registry.data.get("agents", {}).items():
                if e.get("active_pane_id") == pane_id:
                    entry = e
                    break

            if not entry:
                continue

            group_jid = entry.get("group_jid")

            # Mark when agent enters working state and maintain typing presence
            if status == "working":
                entry["awaiting_turn_completion"] = True
                now = time.time()
                if now - entry.get("last_typing_sent", 0) > 4:
                    entry["last_typing_sent"] = now
                    asyncio.create_task(self.whatsapp.send_typing(group_jid, "composing"))

            # Check for turn completion
            if status in ("idle", "done") and entry.get("awaiting_turn_completion"):
                output = await self.herdr.read_agent(pane_id, lines=80)
                if not self._is_terminal_still_working(output):
                    cleaned = self._extract_latest_response(output)
                    if cleaned:
                        entry["last_typing_sent"] = 0
                        asyncio.create_task(self.whatsapp.send_typing(group_jid, "paused"))
                        if cleaned != entry.get("last_sent_response"):
                            entry["last_sent_response"] = cleaned
                            entry["wa_in_flight"] = False
                            entry["awaiting_turn_completion"] = False
                            logger.info(f"Sending completed agent response to WhatsApp ({group_jid}): {cleaned[:60]}...")
                            await self.whatsapp.send_message(group_jid, cleaned)
                        else:
                            entry["awaiting_turn_completion"] = False
                            entry["wa_in_flight"] = False

            # Check for blocked / approval state
            elif status == "blocked" and prev_status != "blocked":
                entry["last_typing_sent"] = 0
                asyncio.create_task(self.whatsapp.send_typing(group_jid, "paused"))
                output = await self.herdr.read_agent(pane_id, lines=30)
                question = self._extract_question_dialog(output)
                logger.info(f"Pane '{pane_id}' blocked; sending approval request to WhatsApp ({group_jid})")
                await self.whatsapp.send_message(
                    group_jid,
                    f"⚠️ *[Approval Needed]*\n\n{question}\n\n_(Reply directly here to respond)_"
                )

            # Check for user prompt entered directly in the terminal on desktop (NOT from WhatsApp)
            elif status == "working" and prev_status not in ("working", None):
                output = await self.herdr.read_agent(pane_id, lines=25)
                prompt = self._extract_desktop_prompt(output)
                if prompt:
                    prompt_clean = prompt.strip()
                    wa_prompts = entry.get("wa_prompts", [])

                    # Check if this prompt originated from WhatsApp
                    is_wa_prompt = False
                    if entry.get("wa_in_flight", False):
                        is_wa_prompt = True
                    elif time.time() - entry.get("last_wa_timestamp", 0) < 60:
                        is_wa_prompt = True
                    else:
                        for wp in wa_prompts[-15:]:
                            if (
                                prompt_clean == wp
                                or (len(wp) > 10 and wp.startswith(prompt_clean[:25]))
                                or (len(prompt_clean) > 10 and prompt_clean.startswith(wp[:25]))
                            ):
                                is_wa_prompt = True
                                break

                    if is_wa_prompt:
                        # Seen from WhatsApp; update last_dispatched_prompt so we never send it
                        entry["last_dispatched_prompt"] = prompt_clean
                    elif prompt_clean != entry.get("last_dispatched_prompt"):
                        entry["last_dispatched_prompt"] = prompt_clean
                        logger.info(f"Dispatching desktop [PROMPT] to WhatsApp ({group_jid}): {prompt_clean[:50]}...")
                        await self.whatsapp.send_message(
                            group_jid,
                            f"[PROMPT]\n{prompt_clean}"
                        )

            self.last_seen_status[pane_id] = status
            self.last_seen_seq[pane_id] = seq

        for fp, entry in self.registry.data.get("agents", {}).items():
            active_pane = entry.get("active_pane_id")
            if active_pane and active_pane not in active_pane_ids and entry.get("status") == "online":
                entry["status"] = "offline"
                self.registry.save()
                logger.info(f"Agent '{entry.get('group_name')}' went offline.")

    def _is_terminal_still_working(self, raw_output: str) -> bool:
        """Returns True if the terminal output shows active tools, thinking, or spinners."""
        lines = [l.strip() for l in raw_output.splitlines() if l.strip()]
        if not lines:
            return False
        bottom = lines[-8:]
        for line in bottom:
            if line.startswith("○ "):
                return True
            if any(0x2800 <= ord(c) <= 0x28FF for c in line[:3]):
                return True
            if "Working..." in line or "working..." in line:
                return True
        return False

    def _extract_desktop_prompt(self, raw_output: str) -> str | None:
        """Extracts the user prompt line from recent terminal unwrapped output."""
        lines = [l.strip() for l in raw_output.splitlines() if l.strip()]
        for line in reversed(lines):
            if line.startswith("› ") or line.startswith("> "):
                clean = line[2:].strip()
                if clean and not clean.startswith("Ask") and not clean.startswith("gemini"):
                    return clean
        return None

    def _extract_question_dialog(self, raw_output: str) -> str:
        lines = [l.strip() for l in raw_output.splitlines() if l.strip()]
        return "\n".join(lines[-8:]) if lines else "Agent is waiting for input."

    def _extract_latest_response(self, raw_output: str) -> str:
        """Extracts the agent response summary from completion output, skipping all intermediate steps/thoughts."""
        lines = raw_output.splitlines()
        clean_lines = []
        in_prompt = False
        skip_thought_summary = False

        for line in lines:
            stripped = line.strip()
            if not stripped:
                if in_prompt:
                    in_prompt = False
                clean_lines.append("")
                continue

            # Check prompt marker: start of new turn
            if stripped.startswith("> ") or stripped.startswith("› "):
                if len(stripped) > 2:
                    clean_lines = []
                    in_prompt = True
                    skip_thought_summary = False
                    continue

            if stripped in (">", "›"):
                in_prompt = False
                continue

            # Skip multi-line user prompt continuation
            if in_prompt:
                if (
                    stripped.startswith("▸")
                    or stripped.startswith("● ")
                    or stripped.startswith("○ ")
                    or stripped.startswith("─")
                ):
                    in_prompt = False
                else:
                    continue

            # Skip thought headers and their immediate summary line
            if stripped.startswith("▸") or stripped.startswith("Thought for"):
                skip_thought_summary = True
                continue

            if skip_thought_summary:
                skip_thought_summary = False
                # If this is the thought step description (e.g. "Interpreting User's Request", "Examining ...")
                if not (
                    stripped.startswith("● ")
                    or stripped.startswith("○ ")
                    or stripped.startswith("─")
                    or stripped.startswith("###")
                    or stripped.startswith("•")
                    or stripped.startswith("1.")
                ):
                    continue

            # Skip separator lines
            if stripped.startswith("─") or stripped.startswith("━") or stripped.startswith("="):
                continue

            # Skip tool execution lines and expanded tool markers
            if any(stripped.startswith(p) for p in ("● ", "○ ", "✔ ", "✖ ", "ℹ ")):
                continue
            if "(ctrl+o to expand)" in stripped:
                continue

            # Skip braille spinners
            if any(0x2800 <= ord(c) <= 0x28FF for c in stripped[:3]):
                continue

            # Skip CLI tips, shortcuts, footers
            if (
                stripped.startswith("└")
                or stripped.startswith("Tip:")
                or stripped.startswith("esc to cancel")
                or stripped.startswith("? for shortcuts")
                or stripped.startswith("Ask Codex")
                or stripped.startswith("Gemini ")
                or stripped.startswith("Claude ")
            ):
                continue

            clean_lines.append(line)

        trimmed = "\n".join(clean_lines).strip()
        return trimmed if trimmed else ""


coordinator = ShepherdCoordinator()

async def webhook_handler(request: web.Request) -> web.Response:
    try:
        data = await request.json()
        handled = await coordinator.handle_whatsapp_message(data)
        return web.json_response({"handled": handled})
    except Exception as e:
        logger.error(f"Webhook error: {e}")
        return web.json_response({"handled": False, "error": str(e)})


async def background_sync_loop():
    while True:
        try:
            await coordinator.sync_agents()
            await coordinator.poll_agent_terminal_changes()
        except Exception as e:
            logger.error(f"Error in sync loop: {e}")
        await asyncio.sleep(2)


async def init_app():
    app = web.Application()
    app.router.add_post("/webhook", webhook_handler)
    return app


async def main():
    logger.info("Starting Shepherd Coordinator...")
    
    registered = await coordinator.whatsapp.register_webhook(WEBHOOK_URL)
    logger.info(f"Registered webhook with WhatsApp Bridge on port 3100: {registered}")

    # Seed the test group we already created if not present
    fp_seed = "codex:/home/user/Desktop/Coding/budget-app:t1"
    if not coordinator.registry.get_by_fingerprint(fp_seed):
        coordinator.registry.register_agent(fp_seed, {
            "group_jid": "120363000000000007@g.us",
            "group_name": "📁 budget-app (Codex)",
            "workspace": "budget-app",
            "workspace_id": "w5",
            "cwd": "/home/user/Desktop/Coding/budget-app",
            "tab_id": "w5:t1",
            "active_pane_id": "w5:p1",
            "agent_kind": "codex",
            "session_id": "01a056dc-50e6-73a3-80ad-8e557a8a1c57",
            "fingerprint": fp_seed,
            "status": "online",
            "created_at": time.time(),
            "last_active_at": time.time(),
        })

    await coordinator.sync_agents()

    app = await init_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", WEBHOOK_PORT)
    await site.start()
    logger.info(f"Shepherd Webhook listening on http://127.0.0.1:{WEBHOOK_PORT}/webhook")

    await background_sync_loop()


if __name__ == "__main__":
    asyncio.run(main())
