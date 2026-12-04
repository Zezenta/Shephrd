"""
Watches every agent's state: typing indicator, finished turns, desktop prompts and dialogs.

Part of ShepherdCoordinator, which brings these mixins together.
"""

import logging
import time

from shepherd.config import TYPING_TIMEOUT_SECONDS, MAX_MESSAGE_CHUNK
from shepherd.parsers.history import fetch_recent_history, get_agent_history_mtime, has_transcript
from shepherd.parsers.terminal import (
    is_terminal_still_working,
    extract_desktop_prompt,
    extract_latest_response,
    extract_screen_answer,
)
from shepherd.utils import norm_hash, chunk_markdown, append_synced_ids
from shepherd.wa_format import markdown_to_whatsapp

from shepherd.constants import DIALOG_RECHECK_SECONDS

logger = logging.getLogger("shepherd.coordinator")


class TurnWatcher:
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
