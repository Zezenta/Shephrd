"""
Keeps each group in step with its agent's transcript: what was already sent, what is missing.

Part of ShepherdCoordinator, which brings these mixins together.
"""

import logging
import time

from shepherd.config import MAX_MESSAGE_CHUNK
from shepherd.images import strip_image_markers
from shepherd.parsers.history import fetch_recent_history, has_transcript
from shepherd.parsers.terminal import extract_latest_response
from shepherd.utils import norm_hash, chunk_markdown, append_synced_ids
from shepherd.wa_format import markdown_to_whatsapp

from shepherd.constants import (
    PENDING_PROMPT_TTL_SECONDS,
    HISTORY_WINDOW,
    SEND_BACKOFF_BASE_SECONDS,
    SEND_BACKOFF_MAX_SECONDS,
)

logger = logging.getLogger("shepherd.coordinator")


class HistorySync:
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
