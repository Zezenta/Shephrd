"""
History parsers for Antigravity (Agy) and Codex CLI session logs.
"""

from collections import deque
import glob
import json
import logging
import os
import re
from shepherd.utils import norm_hash

logger = logging.getLogger("shepherd.parsers.history")


def sanitize_user_input(content: str) -> str:
    """Extracts clean user prompt text from complex agent envelope XML/markup."""
    if not content or not isinstance(content, str):
        return ""
    # 1. Match <USER_REQUEST>...</USER_REQUEST>
    m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", content, re.DOTALL)
    if m:
        text = m.group(1).strip()
    else:
        # Strip system context and tag wrappers
        text = re.sub(
            r"<(?:CONTEXT_SUMMARY|system_reminder|task|context|instructions|user_instructions|system_instructions|rules)[^>]*>.*?</(?:CONTEXT_SUMMARY|system_reminder|task|context|instructions|user_instructions|system_instructions|rules)>",
            "",
            content,
            flags=re.DOTALL,
        )
        text = re.sub(r"<[^>]+>", "", text).strip()
        if not text:
            text = content.strip()
    return text.strip()


def get_agy_history(session_id: str, limit: int = 10) -> list[dict]:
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
                    text = sanitize_user_input(content)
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


def get_codex_history(session_id: str, limit: int = 10) -> list[dict]:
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


def get_hermes_history(session_id: str, limit: int = 10) -> list[dict]:
    """Retrieves recent conversation history from Hermes agent session or logs."""
    history_file = os.path.expanduser(f"~/.hermes/sessions/{session_id}.json")
    if not os.path.exists(history_file):
        # Fallback to main session registry if present
        sessions_meta = os.path.expanduser("~/.hermes/sessions/sessions.json")
        if not os.path.exists(sessions_meta):
            return []

    messages = deque(maxlen=limit)
    try:
        if os.path.exists(history_file):
            with open(history_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                items = data.get("messages", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for idx, msg in enumerate(items):
                    role = msg.get("role")
                    content = msg.get("content", "")
                    if isinstance(content, list):
                        text = " ".join(c.get("text", "") for c in content if isinstance(c, dict)).strip()
                    else:
                        text = str(content).strip()
                    if not text:
                        continue
                    if role in ("user", "human"):
                        clean_text = sanitize_user_input(text)
                        messages.append({
                            "id": f"hermes:{session_id}:msg_{idx}",
                            "role": "user",
                            "text": clean_text,
                            "hash": norm_hash(clean_text),
                        })
                    elif role in ("assistant", "agent"):
                        messages.append({
                            "id": f"hermes:{session_id}:msg_{idx}",
                            "role": "agent",
                            "text": text,
                            "hash": norm_hash(text),
                        })
    except Exception as e:
        logger.error(f"Failed to read hermes session {session_id}: {e}")

    return list(messages)


async def fetch_recent_history(
    herdr_client,
    agent_kind: str,
    session_id: str | None,
    pane_id: str | None,
    extract_latest_response_fn,
    limit: int = 10,
) -> list[dict]:
    """Fetches up to `limit` recent messages between user and agent."""
    if agent_kind == "agy" and session_id:
        return get_agy_history(session_id, limit=limit)
    elif agent_kind == "codex" and session_id:
        return get_codex_history(session_id, limit=limit)
    elif agent_kind == "hermes" and session_id:
        return get_hermes_history(session_id, limit=limit)

    # Fallback to terminal output ONLY for untracked raw panes without session ID
    if pane_id and herdr_client and not session_id:
        try:
            output = await herdr_client.read_agent(pane_id, lines=120)
            cleaned = extract_latest_response_fn(output)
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


def get_agent_history_mtime(agent_kind: str, session_id: str | None) -> float:
    """Returns the last modification time of the agent's session transcript file on disk."""
    if not session_id:
        return 0.0

    try:
        if agent_kind == "agy":
            tp = os.path.expanduser(
                f"~/.gemini/antigravity-cli/brain/{session_id}/.system_generated/logs/transcript.jsonl"
            )
            if os.path.exists(tp):
                return os.path.getmtime(tp)
        elif agent_kind == "codex":
            pattern = os.path.expanduser(f"~/.codex/sessions/**/rollout-*{session_id}*.jsonl")
            matches = glob.glob(pattern, recursive=True)
            if matches and os.path.exists(matches[0]):
                return os.path.getmtime(matches[0])
        elif agent_kind == "hermes":
            hf = os.path.expanduser(f"~/.hermes/sessions/{session_id}.json")
            if os.path.exists(hf):
                return os.path.getmtime(hf)
    except Exception as e:
        logger.debug(f"Error checking history mtime for {agent_kind} {session_id}: {e}")
    return 0.0
