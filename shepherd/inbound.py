"""
Messages arriving from WhatsApp: commands, prompts, voice notes and images.

Part of ShepherdCoordinator, which brings these mixins together.
"""

import asyncio
import logging
import time

from shepherd.config import IMAGE_WAIT_SECONDS, bare_whatsapp_id
from shepherd.clients.herdr import image_prompt_text
from shepherd.images import ImageBatch, image_caption, image_path, is_image_message
from shepherd.parsers.history import has_transcript
from shepherd.transcription import TranscriptionError
from shepherd.utils import norm_hash

from shepherd.constants import (
    SHEPHERD_COMMANDS,
    BARE_COMMANDS,
    BARE_NUMERIC_ARG_COMMANDS,
    VOICE_MEDIA_TYPES,
    DISCARD_IMAGES_COMMANDS,
)

logger = logging.getLogger("shepherd.coordinator")


class InboundMessages:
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
