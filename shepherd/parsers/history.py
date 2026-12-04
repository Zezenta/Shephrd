"""
History parsers for Antigravity (Agy), Codex, Hermes, Claude Code, OpenCode and Pi session logs.
"""

from collections import deque
import glob
import json
import logging
import os
import re
import sqlite3
from shepherd.config import CLAUDE_PROJECTS_DIR
from shepherd.utils import norm_hash

logger = logging.getLogger("shepherd.parsers.history")

# Claude Code stores each session at <projects>/<encoded-cwd>/<session_id>.jsonl
_claude_path_cache: dict[str, str] = {}
# Pi reports its session file; a bare id is looked up under <dir>/sessions/*/*_<id>.jsonl
_pi_path_cache: dict[str, str] = {}
# Codex rollouts live in dated folders, so finding one needs a recursive glob
_codex_path_cache: dict[str, str] = {}
# (agent_kind, session_id, limit) -> (file signature, parsed messages)
_history_cache: dict[tuple, tuple] = {}

# Assistant stop reasons that mark the final answer of a turn
# ("tool_use" means the text is just narration before a tool call)
_CLAUDE_FINAL_STOP_REASONS = ("end_turn", "stop_sequence")

# User entries with these prefixes are CLI plumbing, not prompts typed by a person
_CLAUDE_NON_PROMPT_PREFIXES = (
    "<command-name>",
    "<command-message>",
    "<local-command",
    "<task-notification",
    "<bash-input>",
    "<bash-stdout>",
    "<bash-stderr>",
    "[Request interrupted",
    "Caveat:",
)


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


def _agy_paths(session_id: str) -> tuple[str, str]:
    base = os.path.expanduser(f"~/.gemini/antigravity-cli/brain/{session_id}/.system_generated/logs")
    return os.path.join(base, "transcript.jsonl"), os.path.join(base, "transcript_full.jsonl")


def get_agy_history(session_id: str, limit: int = 10) -> list[dict]:
    """Retrieves recent conversation history from an Antigravity CLI transcript."""
    transcript_path, full_path = _agy_paths(session_id)
    if not os.path.exists(transcript_path):
        return []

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
                    text = sanitize_user_input(data.get("content", ""))
                    if text:
                        messages.append({
                            "id": f"agy:{session_id}:step_{step_idx}",
                            "role": "user",
                            "text": text,
                            "hash": norm_hash(text),
                        })

                elif source == "MODEL" and msg_type == "PLANNER_RESPONSE":
                    msg = {"id": f"agy:{session_id}:step_{step_idx}", "role": "agent"}
                    if "content" in data.get("truncated_fields", []):
                        # Full text lives on the same line number of transcript_full.jsonl
                        msg["_full_idx"] = idx
                        messages.append(msg)
                        continue
                    content = data.get("content", "")
                    if content and isinstance(content, str) and content.strip():
                        msg["text"] = content.strip()
                        msg["hash"] = norm_hash(msg["text"])
                        messages.append(msg)
    except Exception as e:
        logger.error(f"Failed to read agy transcript {session_id}: {e}")
        return []

    # Resolve truncated responses with a single pass over the full transcript
    needed = {m["_full_idx"] for m in messages if "_full_idx" in m}
    full_lines: dict[int, str] = {}
    if needed and os.path.exists(full_path):
        try:
            last_needed = max(needed)
            with open(full_path, "r", encoding="utf-8") as f:
                for i, line in enumerate(f):
                    if i in needed:
                        full_lines[i] = line
                    if i >= last_needed:
                        break
        except Exception as e:
            logger.error(f"Failed to read agy full transcript {session_id}: {e}")

    result = []
    for m in messages:
        if "_full_idx" in m:
            try:
                content = json.loads(full_lines.get(m.pop("_full_idx"), "{}")).get("content", "")
            except Exception:
                content = ""
            if not (content and isinstance(content, str) and content.strip()):
                continue
            m["text"] = content.strip()
            m["hash"] = norm_hash(m["text"])
        result.append(m)
    return result


def find_codex_rollout(session_id: str) -> str | None:
    """Locates the Codex rollout file for a session id (cached; the glob is recursive)."""
    cached = _codex_path_cache.get(session_id)
    if cached and os.path.exists(cached):
        return cached
    pattern = os.path.expanduser(f"~/.codex/sessions/**/rollout-*{glob.escape(session_id)}*.jsonl")
    matches = glob.glob(pattern, recursive=True)
    if not matches:
        return None
    path = max(matches, key=os.path.getmtime)
    _codex_path_cache[session_id] = path
    return path


def get_codex_history(session_id: str, limit: int = 10) -> list[dict]:
    """Retrieves recent conversation history from a Codex session rollout."""
    session_file = find_codex_rollout(session_id)
    if not session_file:
        return []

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
                        # Injected context, and the tags codex writes around each attached image
                        if text.startswith((
                            "# AGENTS.md instructions", "<environment_context>", "<image name=", "</image>"
                        )):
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
    """Retrieves recent conversation history from a Hermes agent session file."""
    history_file = os.path.expanduser(f"~/.hermes/sessions/{session_id}.json")
    if not os.path.exists(history_file):
        return []

    messages = deque(maxlen=limit)
    try:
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


def find_claude_transcript(session_id: str) -> str | None:
    """Locates the Claude Code transcript file for a session id."""
    cached = _claude_path_cache.get(session_id)
    if cached and os.path.exists(cached):
        return cached
    matches = glob.glob(os.path.join(glob.escape(CLAUDE_PROJECTS_DIR), "*", f"{glob.escape(session_id)}.jsonl"))
    if not matches:
        return None
    path = max(matches, key=os.path.getmtime)
    _claude_path_cache[session_id] = path
    return path


def _claude_user_prompt_text(data: dict) -> str:
    """Returns the prompt text of a Claude user entry, or '' if it is not a human prompt."""
    if data.get("isMeta") or data.get("isCompactSummary") or data.get("isVisibleInTranscriptOnly"):
        return ""
    origin = data.get("origin")
    if isinstance(origin, dict) and origin.get("kind") != "human":
        return ""

    content = (data.get("message") or {}).get("content")
    if isinstance(content, str):
        raw = content
    elif isinstance(content, list):
        # tool_result blocks are tool output fed back to the model, not user prompts
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return ""
        raw = "\n".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    else:
        return ""

    stripped = raw.strip()
    if not stripped or stripped.startswith(_CLAUDE_NON_PROMPT_PREFIXES):
        return ""
    return sanitize_user_input(stripped)


def get_claude_history(session_id: str, limit: int = 10) -> list[dict]:
    """Retrieves recent conversation history from a Claude Code session transcript.

    Only final answers are reported as agent messages; narration written before
    tool calls is skipped so a turn produces a single WhatsApp reply.
    """
    path = find_claude_transcript(session_id)
    if not path:
        return []

    messages: list[dict] = []
    agent_index: dict[str, int] = {}  # message.id -> index in messages
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                # Cheap prefilter: most lines are tool results, snapshots and metadata
                if '"type":"user"' not in line and '"type":"assistant"' not in line:
                    continue
                try:
                    data = json.loads(line)
                except Exception:
                    continue
                if data.get("isSidechain"):
                    continue

                entry_type = data.get("type")
                if entry_type == "user":
                    text = _claude_user_prompt_text(data)
                    if text:
                        messages.append({
                            "id": f"claude:{session_id}:{data.get('uuid') or norm_hash(text)}",
                            "role": "user",
                            "text": text,
                            "hash": norm_hash(text),
                        })

                elif entry_type == "assistant":
                    msg = data.get("message") or {}
                    if msg.get("stop_reason") not in _CLAUDE_FINAL_STOP_REASONS:
                        continue
                    # Placeholders the CLI writes itself (e.g. "No response requested.")
                    if msg.get("model") == "<synthetic>":
                        continue
                    content = msg.get("content")
                    if not isinstance(content, list):
                        continue
                    text = "\n\n".join(
                        b.get("text", "").strip()
                        for b in content
                        if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip()
                    )
                    if not text:
                        continue
                    # One API message is written as several lines (one per content block)
                    msg_id = msg.get("id") or data.get("uuid") or norm_hash(text)
                    if msg_id in agent_index:
                        existing = messages[agent_index[msg_id]]
                        existing["text"] = f"{existing['text']}\n\n{text}"
                        existing["hash"] = norm_hash(existing["text"])
                    else:
                        agent_index[msg_id] = len(messages)
                        messages.append({
                            "id": f"claude:{session_id}:{msg_id}",
                            "role": "agent",
                            "text": text,
                            "hash": norm_hash(text),
                        })
    except Exception as e:
        logger.error(f"Failed to read claude session {session_id}: {e}")

    return messages[-limit:] if limit > 0 else []


def opencode_db_path() -> str:
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(data_home, "opencode", "opencode.db")


def _opencode_rows(db: sqlite3.Connection, session_id: str, limit: int) -> list[tuple[str, str, str]]:
    """(id, role, text) of the prompts and final answers, oldest first."""
    has_v2 = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'session_message'").fetchone()
    if has_v2:
        rows = db.execute(
            "SELECT id, type, data FROM session_message WHERE session_id = ? AND (type = 'user' OR "
            "(type = 'assistant' AND json_extract(data, '$.finish') = 'stop')) ORDER BY seq DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        if rows:
            # Newer versions keep an answer's text in session_part instead of the message itself
            parts: dict[str, list[str]] = {}
            if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'session_part'").fetchone():
                ids = [r[0] for r in rows if r[1] == "assistant"]
                marks = ",".join("?" * len(ids))
                for message_id, data in db.execute(
                    f"SELECT message_id, data FROM session_part WHERE message_id IN ({marks}) "
                    "AND type = 'text' ORDER BY message_id, ordinal", ids
                ) if ids else []:
                    text = (json.loads(data).get("text") or "").strip()
                    if text:
                        parts.setdefault(message_id, []).append(text)
            result = []
            for msg_id, kind, data in reversed(rows):
                d = json.loads(data)
                if kind == "user":
                    text = d.get("text") or ""
                else:
                    blocks = [
                        p.get("text", "").strip() for p in d.get("content") or []
                        if isinstance(p, dict) and p.get("type") == "text" and p.get("text", "").strip()
                    ]
                    text = "\n\n".join(blocks or parts.get(msg_id, []))
                result.append((msg_id, kind, text))
            return result

    # Sessions written by OpenCode before its v2 storage: one row per message, text in parts
    messages = db.execute(
        "SELECT id, json_extract(data, '$.role') FROM message WHERE session_id = ? AND "
        "(json_extract(data, '$.role') = 'user' OR json_extract(data, '$.finish') = 'stop') "
        "ORDER BY time_created DESC LIMIT ?",
        (session_id, limit),
    ).fetchall()
    if not messages:
        return []
    ids = [m[0] for m in messages]
    texts: dict[str, list[str]] = {}
    marks = ",".join("?" * len(ids))
    for message_id, data in db.execute(
        f"SELECT message_id, data FROM part WHERE message_id IN ({marks}) ORDER BY time_created", ids
    ):
        p = json.loads(data)
        if p.get("type") == "text" and not p.get("synthetic") and (p.get("text") or "").strip():
            texts.setdefault(message_id, []).append(p["text"].strip())
    return [(mid, role, "\n\n".join(texts.get(mid, []))) for mid, role in reversed(messages)]


def get_opencode_history(session_id: str, limit: int = 10) -> list[dict]:
    """Retrieves recent conversation history from OpenCode's SQLite database."""
    path = opencode_db_path()
    if not os.path.exists(path):
        return []
    messages = []
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            rows = _opencode_rows(db, session_id, limit)
        finally:
            db.close()
        for msg_id, kind, text in rows:
            role = "user" if kind == "user" else "agent"
            text = sanitize_user_input(text) if role == "user" else text.strip()
            if text:
                messages.append({
                    "id": f"opencode:{session_id}:{msg_id}",
                    "role": role,
                    "text": text,
                    "hash": norm_hash(text),
                })
    except Exception as e:
        logger.error(f"Failed to read opencode session {session_id}: {e!r}")
        return []
    return messages


def find_pi_session(session: str) -> str | None:
    """Pi's session file: Herdr reports its path (or, from older integrations, its id)."""
    if os.path.isabs(session):
        return session if os.path.isfile(session) else None
    cached = _pi_path_cache.get(session)
    if cached and os.path.exists(cached):
        return cached
    base = os.path.expanduser(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent")
    matches = glob.glob(os.path.join(glob.escape(base), "sessions", "*", f"*_{glob.escape(session)}.jsonl"))
    if not matches:
        return None
    path = max(matches, key=os.path.getmtime)
    _pi_path_cache[session] = path
    return path


def _pi_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n\n".join(
            b.get("text", "").strip() for b in content
            if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip()
        )
    return ""


def get_pi_history(session: str, limit: int = 10) -> list[dict]:
    """Retrieves recent conversation history from a Pi session file (JSONL)."""
    path = find_pi_session(session)
    if not path:
        return []
    session_id = os.path.basename(path).rsplit("_", 1)[-1].removesuffix(".jsonl")
    messages = deque(maxlen=limit)
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                if '"message"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                msg = entry.get("message") if entry.get("type") == "message" else None
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role")
                if role == "user":
                    text = sanitize_user_input(_pi_text(msg.get("content")))
                elif role == "assistant" and msg.get("stopReason") == "stop":
                    # Other stop reasons ("toolUse") are narration before a tool call
                    text = _pi_text(msg.get("content"))
                else:
                    continue
                if text:
                    messages.append({
                        "id": f"pi:{session_id}:{entry.get('id') or norm_hash(text)}",
                        "role": "user" if role == "user" else "agent",
                        "text": text,
                        "hash": norm_hash(text),
                    })
    except Exception as e:
        logger.error(f"Failed to read pi session {session_id}: {e}")
        return []
    return list(messages)


_PARSERS = {
    "agy": get_agy_history,
    "codex": get_codex_history,
    "hermes": get_hermes_history,
    "claude": get_claude_history,
    "opencode": get_opencode_history,
    "pi": get_pi_history,
}


def has_transcript(agent_kind: str | None, session_id: str | None) -> bool:
    """Whether the agent's messages come from its session log (otherwise from its screen)."""
    return bool(session_id) and agent_kind in _PARSERS


def history_source_paths(agent_kind: str, session_id: str | None) -> list[str]:
    """Returns the transcript files that back an agent session's history."""
    if not session_id:
        return []
    if agent_kind == "agy":
        return list(_agy_paths(session_id))
    if agent_kind == "codex":
        p = find_codex_rollout(session_id)
        return [p] if p else []
    if agent_kind == "hermes":
        return [os.path.expanduser(f"~/.hermes/sessions/{session_id}.json")]
    if agent_kind == "claude":
        p = find_claude_transcript(session_id)
        return [p] if p else []
    if agent_kind == "opencode":
        db = opencode_db_path()
        return [db, f"{db}-wal"]
    if agent_kind == "pi":
        p = find_pi_session(session_id)
        return [p] if p else []
    return []


def _file_signature(paths: list[str]) -> tuple:
    sig = []
    for p in paths:
        try:
            st = os.stat(p)
            sig.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((p, None, None))
    return tuple(sig)


def get_session_history(agent_kind: str, session_id: str, limit: int = 10) -> list[dict]:
    """Parses a session transcript, reusing the last result while the files are unchanged."""
    parser = _PARSERS.get(agent_kind)
    if not parser:
        return []
    key = (agent_kind, session_id, limit)
    sig = _file_signature(history_source_paths(agent_kind, session_id))
    cached = _history_cache.get(key)
    if cached and cached[0] == sig:
        result = cached[1]
    else:
        result = parser(session_id, limit=limit)
        if len(_history_cache) > 512:
            _history_cache.clear()
        _history_cache[key] = (sig, result)
    # Callers may annotate messages; never hand out the cached dicts themselves
    return [dict(m) for m in result]


async def fetch_recent_history(
    herdr_client,
    agent_kind: str,
    session_id: str | None,
    pane_id: str | None,
    extract_latest_response_fn,
    limit: int = 10,
) -> list[dict]:
    """Fetches up to `limit` recent messages between user and agent."""
    if has_transcript(agent_kind, session_id):
        return get_session_history(agent_kind, session_id, limit=limit)

    # No log Shepherd can read (no session, or an agent without a parser): read the screen
    if pane_id and herdr_client:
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
    """Returns the last modification time of the agent's session transcript file(s) on disk."""
    latest = 0.0
    for p in history_source_paths(agent_kind, session_id):
        try:
            latest = max(latest, os.path.getmtime(p))
        except OSError:
            continue
    return latest


def get_claude_pending_tool_uses(session_id: str | None, tail_bytes: int = 512 * 1024) -> list[dict]:
    """Tool calls of a Claude session without a result yet, oldest first (several when run in parallel)."""
    path = find_claude_transcript(session_id) if session_id else None
    if not path:
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            raw = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []

    pending: dict[str, dict] = {}
    for line in raw.splitlines():
        if '"tool_use' not in line and '"tool_result' not in line:
            continue
        try:
            data = json.loads(line)
        except Exception:
            continue  # also the first, partial line of the tail
        if data.get("isSidechain"):
            continue
        content = (data.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and data.get("type") == "assistant":
                pending[block.get("id")] = block
            elif block.get("type") == "tool_result":
                pending.pop(block.get("tool_use_id"), None)
    return list(pending.values())


def get_claude_plan(session_id: str | None) -> str:
    """The plan file of a Claude session: what its plan approval dialog shows, revisions included."""
    if not session_id:
        return ""
    plans_dir = os.path.join(os.path.dirname(CLAUDE_PROJECTS_DIR), "plans")
    matches = glob.glob(os.path.join(glob.escape(plans_dir), f"*{glob.escape(session_id)}.md"))
    if not matches:
        return ""
    try:
        with open(max(matches, key=os.path.getmtime), "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""
