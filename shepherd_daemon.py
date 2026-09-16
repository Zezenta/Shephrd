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
from collections import deque
import glob
import hashlib
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import aiohttp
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


def norm_hash(text: str) -> str:
    """Computes a normalized SHA-256 hash substring for message deduplication."""
    norm = " ".join((text or "").strip().split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def chunk_markdown(text: str, max_chunk: int = 3800) -> list[str]:
    """Splits a long markdown message into clean chunks, preserving code fences and line breaks."""
    if len(text) <= max_chunk:
        return [text]

    chunks = []
    lines = text.splitlines(keepends=True)
    current_chunk = []
    current_len = 0
    in_code_block = False
    code_block_fence = "```"

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_code_block:
                in_code_block = True
                code_block_fence = stripped
            else:
                in_code_block = False

        if current_len + len(line) > max_chunk and current_chunk:
            chunk_str = "".join(current_chunk)
            if in_code_block:
                chunk_str += "\n```"
            chunks.append(chunk_str.strip())
            current_chunk = []
            current_len = 0
            if in_code_block:
                current_chunk.append(code_block_fence + "\n")
                current_len = len(code_block_fence) + 1

        current_chunk.append(line)
        current_len += len(line)

    if current_chunk:
        chunk_str = "".join(current_chunk).strip()
        if chunk_str:
            chunks.append(chunk_str)

    return chunks if chunks else [text]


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
        tmp_file = f"{self.filepath}.tmp.{os.getpid()}"
        try:
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
            os.replace(tmp_file, self.filepath)
        except Exception as e:
            logger.error(f"Failed to save registry: {e}")
            if os.path.exists(tmp_file):
                try:
                    os.remove(tmp_file)
                except Exception:
                    pass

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

        def get_full_line(target_idx: int) -> dict:
            if not os.path.exists(full_path):
                return {}
            try:
                with open(full_path, "r", encoding="utf-8") as f:
                    for i, l in enumerate(f):
                        if i == target_idx:
                            return json.loads(l)
            except Exception:
                pass
            return {}

        messages = deque(maxlen=limit)
        try:
            with open(transcript_path, "r", encoding="utf-8") as f:
                for idx, line in enumerate(f):
                    try:
                        data = json.loads(line)
                    except Exception:
                        continue

                    source = data.get("source")
                    msg_type = data.get("type")
                    step_idx = data.get("step_index", idx)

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
                            messages.append({
                                "id": f"agy:{session_id}:step_{step_idx}",
                                "role": "user",
                                "text": text,
                                "hash": norm_hash(text),
                            })

                    elif source == "MODEL" and msg_type == "PLANNER_RESPONSE":
                        if "content" in data.get("truncated_fields", []):
                            full_data = get_full_line(idx)
                            content = full_data.get("content", "")
                        else:
                            content = data.get("content", "")
                        if content and isinstance(content, str):
                            text = content.strip()
                            if text:
                                messages.append({
                                    "id": f"agy:{session_id}:step_{step_idx}",
                                    "role": "agent",
                                    "text": text,
                                    "hash": norm_hash(text),
                                })
        except Exception as e:
            logger.error(f"Failed to read agy transcript {session_id}: {e}")

        return list(messages)

    def get_codex_history(self, session_id: str, limit: int = 10) -> list[dict]:
        """Retrieves recent conversation history from a Codex session rollout."""
        pattern = os.path.expanduser(f"~/.codex/sessions/**/rollout-*{session_id}*.jsonl")
        matches = glob.glob(pattern, recursive=True)
        if not matches:
            return []
        session_file = matches[0]

        messages = deque(maxlen=limit)
        try:
            with open(session_file, "r", encoding="utf-8") as f:
                for idx, line in enumerate(f):
                    try:
                        item = json.loads(line)
                    except Exception:
                        continue

                    payload = item.get("payload", {})
                    if payload.get("type") != "message":
                        continue

                    role = payload.get("role")
                    msg_id = payload.get("id", f"ord_{item.get('ordinal', idx)}")
                    content_list = payload.get("content", [])

                    if role == "user":
                        for c in content_list:
                            text = c.get("text", "")
                            if text.startswith("# AGENTS.md instructions") or text.startswith("<environment_context>"):
                                continue
                            if text.strip():
                                messages.append({
                                    "id": f"codex:{session_id}:{msg_id}",
                                    "role": "user",
                                    "text": text.strip(),
                                    "hash": norm_hash(text),
                                })
                    elif role == "assistant":
                        for c in content_list:
                            text = c.get("text", "")
                            if text.strip():
                                if messages and messages[-1]["role"] == "agent":
                                    messages[-1]["id"] = f"codex:{session_id}:{msg_id}"
                                    messages[-1]["text"] = text.strip()
                                    messages[-1]["hash"] = norm_hash(text)
                                else:
                                    messages.append({
                                        "id": f"codex:{session_id}:{msg_id}",
                                        "role": "agent",
                                        "text": text.strip(),
                                        "hash": norm_hash(text),
                                    })
        except Exception as e:
            logger.error(f"Failed to read codex session {session_id}: {e}")

        return list(messages)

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
                    return [{
                        "id": f"pane:{pane_id}:{norm_hash(cleaned)}",
                        "role": "agent",
                        "text": cleaned,
                        "hash": norm_hash(cleaned),
                    }]
            except Exception:
                pass
        return []

    async def sync_missing_history(self, entry: dict, limit: int = 10) -> int:
        """Fetches recent history and sends only missing messages individually to WhatsApp."""
        agent_kind = entry.get("agent_kind")
        session_id = entry.get("session_id")
        pane_id = entry.get("active_pane_id")
        group_jid = entry.get("group_jid")

        if not group_jid:
            return 0

        history = await self.fetch_recent_history(agent_kind, session_id, pane_id, limit=limit)
        if not history:
            return 0

        synced_ids = set(entry.get("synced_msg_ids", []))

        # Backfill initial synced_ids from existing fields if empty
        if not synced_ids:
            if entry.get("last_sent_response"):
                synced_ids.add(norm_hash(entry["last_sent_response"]))
                synced_ids.add(f"agent:{norm_hash(entry['last_sent_response'])}")
            if entry.get("last_dispatched_prompt"):
                synced_ids.add(norm_hash(entry["last_dispatched_prompt"]))
                synced_ids.add(f"user:{norm_hash(entry['last_dispatched_prompt'])}")
            for wp in entry.get("wa_prompts", []):
                synced_ids.add(norm_hash(wp))
                synced_ids.add(f"user:{norm_hash(wp)}")

        missing_messages = []
        for msg in history:
            m_id = msg.get("id")
            m_hash = msg.get("hash")
            role = msg.get("role")
            if (
                (m_id and m_id in synced_ids)
                or (m_hash and m_hash in synced_ids)
                or (m_hash and f"{role}:{m_hash}" in synced_ids)
            ):
                continue
            missing_messages.append(msg)

        if not missing_messages:
            return 0

        logger.info(f"Sending {len(missing_messages)} missing messages individually to WhatsApp ({group_jid})...")

        for msg in missing_messages:
            role = msg.get("role")
            text = msg.get("text", "").strip()
            if not text:
                continue

            if role == "user":
                formatted = f"[PROMPT]\n{text}"
            else:
                formatted = text

            chunks = chunk_markdown(formatted, max_chunk=3800)

            sent_ok = True
            for chunk in chunks:
                ok = await self.whatsapp.send_message(group_jid, chunk)
                if not ok:
                    sent_ok = False
                await asyncio.sleep(0.6)

            if sent_ok:
                if msg.get("id"):
                    synced_ids.add(msg["id"])
                if msg.get("hash"):
                    synced_ids.add(msg["hash"])
                    synced_ids.add(f"{role}:{msg['hash']}")
                if role == "user":
                    entry["last_dispatched_prompt"] = text
                elif role == "agent":
                    entry["last_sent_response"] = text
                    entry["awaiting_turn_completion"] = False
                    entry["wa_in_flight"] = False

        # Keep synced_msg_ids bounded to last 200 entries
        synced_list = list(synced_ids)
        if len(synced_list) > 200:
            synced_list = synced_list[-200:]

        entry["synced_msg_ids"] = synced_list
        self.registry.save()
        return len(missing_messages)

    async def seed_known_history(self, entry: dict):
        """Marks all current messages in the agent's history as synced to prevent replaying past messages."""
        agent_kind = entry.get("agent_kind")
        session_id = entry.get("session_id")
        pane_id = entry.get("active_pane_id")

        history = await self.fetch_recent_history(agent_kind, session_id, pane_id, limit=50)
        if not history:
            return

        synced_ids = set(entry.get("synced_msg_ids", []))
        for msg in history:
            if msg.get("id"):
                synced_ids.add(msg["id"])
            if msg.get("hash"):
                synced_ids.add(msg["hash"])
                synced_ids.add(f"{msg.get('role')}:{msg['hash']}")

        entry["synced_msg_ids"] = list(synced_ids)[-200:]
        self.registry.save()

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

                if sess_val and existing.get("session_id") != sess_val:
                    existing["session_id"] = sess_val
                    # Pre-seed existing messages from the new session as known so they aren't replayed
                    await self.seed_known_history(existing)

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
                        "synced_msg_ids": [],
                    }
                    self.registry.register_agent(fp, entry)

                    await self.whatsapp.send_message(
                        group_jid,
                        f"🐑 *[Shepherd]* Direct line established with *{ws_label} ({agent_kind})*.\n"
                        f"• Workspace: `{cwd}`\n"
                        f"• Pane: `{pane_id}`\n\n"
                        f"Messages sent here route directly to this agent. When you type on your computer, desktop prompts will appear with `[PROMPT]`."
                    )

                    await self.sync_missing_history(entry, limit=10)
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

        # Check for WhatsApp slash commands
        if body.startswith("/"):
            cmd = body.split()[0].lower()
            if cmd in ("/stop", "/cancel", "/interrupt"):
                logger.info(f"Received stop/interrupt command for pane {target_pane}")
                if target_pane:
                    await self.herdr.send_keys_agent(target_pane, "C-c")
                entry["wa_in_flight"] = False
                entry["awaiting_turn_completion"] = False
                asyncio.create_task(self.whatsapp.send_typing(chat_id, "paused"))
                await self.whatsapp.send_message(
                    chat_id,
                    f"🛑 *[Shepherd]* Interrupt signal (`Ctrl+C`) sent to agent pane `{target_pane}`."
                )
                return True

            elif cmd == "/status":
                ws_name = entry.get("workspace") or "unknown"
                agent_kind = entry.get("agent_kind") or "agent"
                status = entry.get("status") or "unknown"
                sess_id = entry.get("session_id") or "N/A"
                cwd = entry.get("cwd") or "N/A"
                msg = (
                    f"📊 *[Shepherd Status]*\n"
                    f"• *Workspace:* {ws_name}\n"
                    f"• *Agent:* {agent_kind}\n"
                    f"• *Pane:* `{target_pane}`\n"
                    f"• *Status:* {status}\n"
                    f"• *Session:* `{sess_id}`\n"
                    f"• *Path:* `{cwd}`"
                )
                await self.whatsapp.send_message(chat_id, msg)
                return True

            elif cmd == "/help":
                msg = (
                    f"ℹ️ *[Shepherd Commands]*\n\n"
                    f"• `/stop` o `/cancel`: Interrumpe la acción actual del agente (Ctrl+C).\n"
                    f"• `/status`: Muestra el estado del agente, pane y sesión.\n"
                    f"• `/help`: Muestra este mensaje de ayuda.\n\n"
                    f"Cualquier otro mensaje se enviará directamente como prompt al agente."
                )
                await self.whatsapp.send_message(chat_id, msg)
                return True

        logger.info(f"Routing WhatsApp message from '{chat_id}' to pane '{target_pane}': {body}")

        clean_body = body.strip()
        entry["wa_in_flight"] = True
        entry["awaiting_turn_completion"] = True
        entry["turn_started_at"] = time.time()
        entry["last_typing_sent"] = time.time()
        entry["last_wa_message"] = clean_body
        entry["last_wa_timestamp"] = time.time()
        entry["last_dispatched_prompt"] = clean_body
        wa_prompts = entry.setdefault("wa_prompts", [])
        wa_prompts.append(clean_body)
        if len(wa_prompts) > 30:
            wa_prompts.pop(0)

        synced_ids = set(entry.get("synced_msg_ids", []))
        synced_ids.add(norm_hash(clean_body))
        synced_ids.add(f"user:{norm_hash(clean_body)}")
        entry["synced_msg_ids"] = list(synced_ids)[-200:]
        self.registry.save()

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

            now = time.time()

            # 1. Check for blocked / approval state
            if status == "blocked" and prev_status != "blocked":
                entry["awaiting_turn_completion"] = False
                entry["last_typing_sent"] = 0
                asyncio.create_task(self.whatsapp.send_typing(group_jid, "paused"))
                output = await self.herdr.read_agent(pane_id, lines=30)
                question = self._extract_question_dialog(output)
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
                asyncio.create_task(self.whatsapp.send_typing(group_jid, "composing"))

                # Sync structured prompt from transcript/rollout
                sent_count = await self.sync_missing_history(entry, limit=3)
                if sent_count == 0 and not entry.get("session_id"):
                    # Fallback for untracked raw panes without transcript session
                    output = await self.herdr.read_agent(pane_id, lines=25)
                    prompt = self._extract_desktop_prompt(output)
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
                            synced_ids.add(p_hash)
                            synced_ids.add(f"user:{p_hash}")
                            entry["synced_msg_ids"] = list(synced_ids)[-200:]
                            self.registry.save()
                            logger.info(f"Dispatching raw desktop [PROMPT] to WhatsApp ({group_jid}): {prompt_clean[:50]}...")
                            await self.whatsapp.send_message(
                                group_jid,
                                f"[PROMPT]\n{prompt_clean}"
                            )

            # 3. Check turn completion and typing presence
            if entry.get("awaiting_turn_completion"):
                # Try syncing any newly completed responses
                sent_count = await self.sync_missing_history(entry, limit=5)

                turn_finished = False
                if sent_count > 0 or status in ("idle", "done"):
                    turn_finished = True
                else:
                    # Check if session history latest message is already an agent response
                    if entry.get("session_id"):
                        history = await self.fetch_recent_history(
                            entry.get("agent_kind"), entry.get("session_id"), pane_id, limit=3
                        )
                        if history and history[-1].get("role") == "agent":
                            synced_ids = set(entry.get("synced_msg_ids", []))
                            last_msg = history[-1]
                            m_id = last_msg.get("id")
                            m_hash = last_msg.get("hash")
                            if (
                                (m_id and m_id in synced_ids)
                                or (m_hash and m_hash in synced_ids)
                                or (m_hash and f"agent:{m_hash}" in synced_ids)
                            ):
                                turn_finished = True

                    # Also check terminal output for idle interactive prompt (e.g. background task left running)
                    if not turn_finished:
                        output = await self.herdr.read_agent(pane_id, lines=40)
                        if self._is_terminal_idle_prompt(output):
                            turn_finished = True

                    # Safety timeout cap (3 minutes max typing duration per prompt)
                    turn_duration = now - entry.get("turn_started_at", 0)
                    if turn_duration > 180:
                        turn_finished = True

                if turn_finished:
                    entry["awaiting_turn_completion"] = False
                    entry["last_typing_sent"] = 0
                    entry["wa_in_flight"] = False
                    asyncio.create_task(self.whatsapp.send_typing(group_jid, "paused"))

                    # Fallback for untracked raw panes without session ID if not sent yet
                    if sent_count == 0 and not entry.get("session_id"):
                        output = await self.herdr.read_agent(pane_id, lines=80)
                        if not self._is_terminal_still_working(output):
                            cleaned = self._extract_latest_response(output)
                            if cleaned:
                                c_hash = norm_hash(cleaned)
                                synced_ids = set(entry.get("synced_msg_ids", []))
                                if (
                                    cleaned != entry.get("last_sent_response")
                                    and c_hash not in synced_ids
                                    and f"agent:{c_hash}" not in synced_ids
                                ):
                                    entry["last_sent_response"] = cleaned
                                    synced_ids.add(c_hash)
                                    synced_ids.add(f"agent:{c_hash}")
                                    entry["synced_msg_ids"] = list(synced_ids)[-200:]
                                    self.registry.save()
                                    logger.info(f"Sending fallback completed agent response to WhatsApp ({group_jid}): {cleaned[:60]}...")
                                    for c in chunk_markdown(cleaned, max_chunk=3800):
                                        await self.whatsapp.send_message(group_jid, c)
                                        await asyncio.sleep(0.6)
                else:
                    # Still actively working: refresh typing presence every 4s
                    if now - entry.get("last_typing_sent", 0) > 4:
                        entry["last_typing_sent"] = now
                        asyncio.create_task(self.whatsapp.send_typing(group_jid, "composing"))
            else:
                # Not awaiting completion: ensure typing presence is stopped
                if entry.get("last_typing_sent", 0) > 0:
                    entry["last_typing_sent"] = 0
                    asyncio.create_task(self.whatsapp.send_typing(group_jid, "paused"))

            self.last_seen_status[pane_id] = status
            self.last_seen_seq[pane_id] = seq

        for fp, entry in self.registry.data.get("agents", {}).items():
            active_pane = entry.get("active_pane_id")
            if active_pane and active_pane not in active_pane_ids and entry.get("status") == "online":
                entry["status"] = "offline"
                entry["last_typing_sent"] = 0
                self.registry.save()
                logger.info(f"Agent '{entry.get('group_name')}' went offline.")
                if entry.get("group_jid"):
                    asyncio.create_task(self.whatsapp.send_typing(entry["group_jid"], "paused"))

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

    def _is_terminal_idle_prompt(self, raw_output: str) -> bool:
        """Returns True if the terminal is showing an idle interactive prompt waiting for user input."""
        lines = [l.strip() for l in raw_output.splitlines() if l.strip()]
        if not lines:
            return False
        bottom = lines[-6:]
        has_prompt = any(line in (">", "›") or line.startswith("> ") or line.startswith("› ") for line in bottom)
        is_working = self._is_terminal_still_working(raw_output)
        return has_prompt and not is_working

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
        in_thought = False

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
                    in_thought = False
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

            # Thought headers
            if (
                stripped.startswith("▸")
                or stripped.startswith("Thought for")
                or stripped.startswith("Thinking Process:")
            ):
                in_thought = True
                continue

            # Skip thought accordions / folded preview artifacts like "plan ...", "...)", "potential fai...", "re...)"
            if (
                re.match(r"^[a-zA-Z0-9_\-\s]+\.\.\.\)?$", stripped)
                or re.match(r"^\.{2,}\)?$", stripped)
                or re.match(r"^[a-zA-Z0-9_\-\s]+\.\.\.\s*\)$", stripped)
                or stripped.endswith("...)")
                or stripped in ("...)", "... )", "...")
            ):
                continue

            # If inside thought block, skip unformatted descriptions
            if in_thought:
                if (
                    stripped.startswith("● ")
                    or stripped.startswith("○ ")
                    or stripped.startswith("─")
                    or stripped.startswith("━")
                    or stripped.startswith("###")
                    or stripped.startswith("##")
                    or stripped.startswith("# ")
                    or stripped.startswith("•")
                    or stripped.startswith("1.")
                    or stripped.startswith("**")
                ):
                    in_thought = False
                else:
                    continue

            # Skip separator lines
            if stripped.startswith("─") or stripped.startswith("━") or stripped.startswith("="):
                continue

            # Skip tool execution lines and expanded tool markers
            if any(stripped.startswith(p) for p in ("● ", "○ ", "✔ ", "✖ ", "ℹ ")):
                continue
            if "(ctrl+o to expand)" in stripped or "(ctrl+o" in stripped:
                continue

            # Skip braille spinners and loader characters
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
                or ("tokens" in stripped and "Thought for" in stripped)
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
