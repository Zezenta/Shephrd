"""
Choice dialogs (permissions, questions, plans) shown in the chat and answered from it.

Part of ShephrdCoordinator, which brings these mixins together.
"""

import asyncio
import logging
import time

from shephrd.dialogs import (
    Dialog,
    answer_hint,
    answer_label,
    format_dialog,
    parse_answer,
    parse_dialog,
    pick_tool_use,
    plan_answer_keys,
)
from shephrd.parsers.history import get_claude_pending_tool_uses, get_claude_plan
from shephrd.parsers.terminal import extract_question_dialog

from shephrd.constants import DIALOG_SETTLE_SECONDS, DIALOG_CONTEXT_WAIT_SECONDS

logger = logging.getLogger("shephrd.coordinator")


class DialogFlow:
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
            self._dialog_keyed.discard(group_jid)
            logger.info(f"Pane '{pane_id}' shows a {dialog.kind} dialog; sending it to WhatsApp ({group_jid})")
            await self._reply(group_jid, format_dialog(dialog, tool_use))
        else:
            await self._forget_dialog(group_jid)
        if not dialog and first:
            # Not a list of choices Shephrd understands: show the screen as it is
            screen = await self.herdr.read_screen(pane_id)
            logger.info(f"Pane '{pane_id}' blocked on an unrecognized dialog; sending its screen ({group_jid})")
            await self._reply(
                group_jid,
                f"⚠️ *[Approval Needed]*\n\n{extract_question_dialog(screen)}\n\n"
                f"_(Your reply is typed into the agent. Keys: `/keys enter`, `/keys esc`, `/keys down`)_"
            )

    async def _forget_dialog(self, group_jid: str):
        """Forgets the dialog shown in the chat. One that closed without an answer from the
        chat was answered on the computer: the chat is told, so nobody answers it again."""
        shown = self._dialogs.pop(group_jid, None)
        self._dialog_first_seen.pop(group_jid, None)
        keyed = group_jid in self._dialog_keyed
        self._dialog_keyed.discard(group_jid)
        if shown and not keyed and group_jid not in self._answering:
            logger.info(f"The dialog shown in {group_jid} closed in Herdr; telling the chat")
            await self.chat.send_message(group_jid, "✅ *[Shephrd]* Answered in Herdr.")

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
                    "⚠️ *[Shephrd]* The agent is asking something else now, so your message was not used. "
                    "Answer this:\n\n" + format_dialog(dialog, tool_use),
                )
                return True

            answer = parse_answer(body, dialog)
            if isinstance(answer, str):
                await self.chat.send_message(chat_id, f"⚠️ *[Shephrd]* {answer}\n\n{answer_hint(dialog)}")
                return True

            steps = plan_answer_keys(dialog, answer, agent_kind)
            logger.info(f"Answering {dialog.kind} dialog in pane '{pane_id}' with {answer.choices}: {steps}")
            if not await self.herdr.run_key_steps(pane_id, steps):
                await self.chat.send_message(
                    chat_id, f"❌ *[Shephrd]* Could not send the answer to pane `{pane_id}`. Try again or use `/keys`."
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
            await self.chat.send_message(chat_id, f"✅ *[Shephrd]* Answered: *{answer_label(dialog, answer)}*")
            self._spawn(self.chat.send_typing(chat_id, "composing"))

            # A dialog still showing the same choices did not take the answer
            await asyncio.sleep(DIALOG_SETTLE_SECONDS)
            after, after_tool, after_sig = await self._read_dialog(pane_id, agent_kind, session_id)
            if after and after_sig == sig and after.cursor == dialog.cursor and (
                [o.checked for o in after.options] == [o.checked for o in dialog.options]
            ):
                await self._reply(
                    chat_id,
                    "⚠️ *[Shephrd]* The dialog did not change; the answer may not have registered. "
                    "It is still waiting:\n\n" + format_dialog(after, after_tool),
                )
            else:
                # Answered: the same question asked again later (the same command) is sent again
                self._dialogs.pop(chat_id, None)
                self._dialog_keyed.discard(chat_id)
            return True
        finally:
            self._answering.discard(chat_id)
