"""Tests for images: grouping, delivery per agent and transcript handling."""

import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock
from unittest.mock import AsyncMock

import shephrd.coordinator
from shephrd.clients.herdr import DEFAULT_IMAGE_TEXT, HerdrClient, image_prompt_text
from shephrd.images import image_caption, image_path, is_image_message
from shephrd.parsers import history
from shephrd.transcription import Transcript
from shephrd.utils import norm_hash
from tests.test_reliability import _Case
from tests.helpers import patch_coordinator


class _ImageCase(_Case):
    def setUp(self):
        super().setUp()
        self.delivered = []
        self.live = {"pane_id": "w1:p1", "agent": "claude", "agent_status": "idle"}
        self.coord.herdr.list_agents = AsyncMock(return_value=[self.live])

        async def with_images(pane, kind, images, text):
            self.delivered.append(([os.path.basename(i) for i in images], text))
            return True

        async def plain(pane, text):
            self.delivered.append(([], text))
            return True

        self.coord.herdr.prompt_agent_with_images = with_images
        self.coord.herdr.prompt_agent = plain
        self.coord.herdr.send_keys_agent = AsyncMock(return_value=True)
        self.wait(0.15)

    def wait(self, seconds):
        patcher = patch_coordinator("IMAGE_WAIT_SECONDS", seconds)
        patcher.start()
        self.addCleanup(patcher.stop)

    def image(self, name="a.jpg", caption="", **extra):
        path = os.path.join(self.tmp, name)
        open(path, "wb").close()
        return {**self.wa(caption or "[image received]"), "hasMedia": True, "mediaType": "image",
                "mime": "image/jpeg", "mediaUrls": [path], **extra}

    def send(self, data):
        self.assertTrue(self.coord.accept_message(data))

    async def settle(self):
        """Waits for pending work without forcing batches out (unlike drain)."""
        while self.coord._bg_tasks:
            await asyncio.wait(list(self.coord._bg_tasks), timeout=5)


class TestBatching(_ImageCase):
    async def test_album_is_one_prompt_in_order(self):
        for i in range(4):
            self.send(self.image(f"{i}.jpg", caption="compara" if i == 0 else ""))
            await asyncio.sleep(0.08)  # longer in total than the wait: each image restarts it
        self.assertEqual(self.delivered, [])
        await self.settle()
        self.assertEqual(self.delivered, [(["0.jpg", "1.jpg", "2.jpg", "3.jpg"], "compara")])
        self.assertEqual(self.sent, ["🖼️ _4 image(s) sent to the agent_"])

    async def test_text_sent_after_images_joins_them(self):
        self.send(self.image("a.jpg"))
        self.send(self.image("b.jpg", caption="uno"))
        self.send(self.wa("dos"))
        await self.settle()
        self.assertEqual(self.delivered, [(["a.jpg", "b.jpg"], "uno\ndos")])

    async def test_text_without_images_is_immediate(self):
        self.wait(30)
        await self.coord.handle_message(self.wa("hola"))
        self.assertEqual(self.delivered, [([], "hola")])

    async def test_separate_batches_after_the_interval(self):
        self.send(self.image("a.jpg"))
        await self.settle()
        self.send(self.image("b.jpg"))
        await self.settle()
        self.assertEqual(self.delivered, [(["a.jpg"], ""), (["b.jpg"], "")])

    async def test_voice_note_holds_the_batch(self):
        async def slow(path):
            await asyncio.sleep(0.4)  # longer than the image wait
            return Transcript("qué ves", "openai")

        self.coord.transcriber.transcribe = slow
        self.send(self.image())
        self.send({**self.wa("[ptt received]"), "mediaType": "ptt", "mediaUrls": ["/x.ogg"]})
        await self.settle()
        self.assertEqual(self.delivered, [(["a.jpg"], "qué ves")])

    async def test_failed_voice_note_does_not_block_images(self):
        self.send(self.image())
        self.send({**self.wa("[ptt received]"), "mediaType": "ptt", "mediaUrls": []})
        await self.settle()
        self.assertEqual(self.delivered, [(["a.jpg"], "")])

    async def test_stop_and_clear_discard_pending_images(self):
        for command in ("/stop", "/clear"):
            self.send(self.image())
            self.send(self.wa(command))
            await self.settle()
            self.assertTrue(any("Discarded 1" in s for s in self.sent))
            self.sent.clear()
        self.assertEqual(self.delivered, [])

    async def test_other_commands_leave_images_waiting(self):
        self.send(self.image())
        self.send(self.wa("/ping"))
        await self.settle()
        self.assertEqual(self.delivered, [(["a.jpg"], "")])

    async def test_agent_command_goes_after_the_images(self):
        self.wait(30)
        self.send(self.image())
        self.send(self.wa("//compact"))
        await self.settle()
        self.assertEqual(self.delivered, [(["a.jpg"], ""), ([], "/compact")])

    async def test_shutdown_sends_pending_images(self):
        self.wait(30)
        self.send(self.image())
        self.send(self.wa("mira"))
        await self.coord.drain(timeout=5)
        self.assertEqual(self.delivered, [(["a.jpg"], "mira")])

    async def test_unauthorized_images_are_ignored(self):
        self.send(self.image(senderId="1@lid"))
        await self.settle()
        self.assertEqual((self.delivered, self.sent), ([], []))

    async def test_failed_download_is_reported_and_the_rest_are_sent(self):
        self.send(self.image("a.jpg"))
        self.send(self.image(mediaUrls=[], caption="[image could not be downloaded]"))
        await self.settle()
        self.assertEqual(self.delivered, [(["a.jpg"], "")])
        self.assertTrue(any("could not be downloaded" in s for s in self.sent))

    async def test_blocked_agent_never_receives_images(self):
        self.live["agent_status"] = "blocked"
        self.send(self.image())
        await self.settle()
        self.assertEqual(self.delivered, [])
        self.assertIn("waiting for an answer", self.sent[-1])

    async def test_offline_agent_answers_once(self):
        self.entry["status"] = "offline"
        for n in ("a.jpg", "b.jpg"):
            self.send(self.image(n))
        await self.settle()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("offline", self.sent[0])

    async def test_transcript_copy_is_not_echoed(self):
        self.send(self.image("a.jpg", caption="compara"))
        await self.settle()
        self.send(self.image("b.jpg"))
        await self.settle()
        self.sent.clear()
        texts = ["[Image #1] [Image #2]compara", "[Image #3]"]
        await self.sync([{"id": f"u{i}", "role": "user", "text": t, "hash": norm_hash(t)} for i, t in enumerate(texts)])
        self.assertEqual(self.sent, [])

    async def test_desktop_prompt_with_image_is_still_echoed(self):
        text = "[Image #1] desde la pc"
        await self.sync([{"id": "u", "role": "user", "text": text, "hash": norm_hash(text)}])
        self.assertEqual(self.sent, [f"[PROMPT]\n{text}"])


class TestDeliveryPerAgent(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = []
        self.c = HerdrClient("/nope")

        self.statuses = []   # what `herdr agent list` answers, one per call; none: unreadable

        async def cli(*args, **kw):
            if args[:2] == ("agent", "list"):
                if not self.statuses:
                    return 1, "", ""
                status = self.statuses.pop(0)
                return 0, json.dumps({"result": {"agents": [{"pane_id": "p", "agent_status": status}]}}), ""
            self.calls.append(args)
            return 0, "", ""

        async def prompt(target, text, fallback=True):
            self.calls.append(("prompt", text, fallback))
            return True

        self.c._run_cli = cli
        self.c.prompt_agent = prompt

    async def run_kind(self, kind, text):
        with mock.patch("shephrd.clients.herdr.asyncio.sleep", AsyncMock()):
            self.assertTrue(await self.c.prompt_agent_with_images("p", kind, ["/a.jpg", "/b.jpg"], text))
        return self.calls

    @staticmethod
    def paste(text):
        return ("pane", "send-text", "p", f"\x1b[200~{text}\x1b[201~")

    async def test_claude(self):
        self.assertEqual(await self.run_kind("claude", "x"), [("prompt", "/a.jpg\n/b.jpg\nx", False)])

    async def test_claude_without_text(self):
        self.assertEqual(await self.run_kind("claude", ""), [("prompt", "/a.jpg\n/b.jpg", False)])

    async def test_agy(self):
        self.assertEqual(await self.run_kind("agy", "x"), [self.paste("/a.jpg\n/b.jpg"), ("prompt", "x", False)])

    async def test_agy_without_text(self):
        self.assertEqual((await self.run_kind("agy", ""))[-1], ("prompt", DEFAULT_IMAGE_TEXT, False))

    async def test_codex(self):
        self.assertEqual(
            await self.run_kind("codex", "x"), [self.paste("/a.jpg"), self.paste("/b.jpg"), ("prompt", "x", False)])

    async def test_codex_without_text(self):
        self.assertEqual((await self.run_kind("codex", ""))[-1], ("agent", "send-keys", "p", "enter"))

    async def test_other_agents_get_paths(self):
        calls = await self.run_kind("hermes", "x")
        self.assertEqual(calls, [("prompt", image_prompt_text("hermes", ["/a.jpg", "/b.jpg"], "x"), False)])
        self.assertIn("/b.jpg", calls[0][1])
        self.assertFalse(calls[0][1].startswith("/"))

    async def test_enter_is_pressed_again_if_the_agent_did_not_start(self):
        self.statuses = ["idle"] * 20
        calls = await self.run_kind("claude", "x")
        self.assertEqual(calls[-1], ("agent", "send-keys", "p", "enter"))

    async def test_no_second_enter_once_the_agent_works(self):
        self.statuses = ["idle", "idle", "working"]
        self.assertEqual(await self.run_kind("claude", "x"), [("prompt", "/a.jpg\n/b.jpg\nx", False)])

    async def test_failed_paste_submits_nothing(self):
        self.c._run_cli = AsyncMock(return_value=(1, "", "gone"))
        self.assertFalse(await self.c.prompt_agent_with_images("p", "agy", ["/a.jpg"], "x"))
        self.assertEqual(self.calls, [])


class TestImageEvents(unittest.TestCase):
    def test_detection(self):
        self.assertTrue(is_image_message({"mediaType": "image"}))
        self.assertTrue(is_image_message({"mediaType": "document", "mime": "image/png"}))
        for data in ({}, {"mediaType": "document", "mime": "application/pdf"}, {"mediaType": "sticker", "mime": "image/webp"}):
            self.assertFalse(is_image_message(data))

    def test_path_validation(self):
        with tempfile.TemporaryDirectory() as d:
            good, bad = os.path.join(d, "a.JPG"), os.path.join(d, "a.heic")
            for p in (good, bad):
                open(p, "wb").close()
            self.assertEqual(image_path({"mediaUrls": [good]}), good)
            for urls in ([bad], [], None, ["a.jpg"], [good + "x.jpg"], [good + "\n/etc/x.jpg"], ["/x\x1b[201~.jpg"]):
                self.assertIsNone(image_path({"mediaUrls": urls}))

    def test_caption(self):
        for body, expected in [
            ("[image received]", ""), ("hola", "hola"), ("[image could not be downloaded]", ""),
            ("hola\n[image could not be downloaded]", "hola"), (None, ""),
        ]:
            self.assertEqual(image_caption({"mediaType": "image", "body": body}), expected)

    def test_codex_image_tags_are_not_prompts(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write(json.dumps({"payload": {"type": "message", "role": "user", "id": "m", "content": [
                {"type": "input_text", "text": "<image name=[Image #1] path=\"/a.jpg\">"}, {"type": "input_image"},
                {"type": "input_text", "text": "</image>"}, {"type": "input_text", "text": "[Image #1] hola"}]}}) + "\n")
        self.addCleanup(os.remove, f.name)
        with mock.patch.object(history, "find_codex_rollout", return_value=f.name):
            self.assertEqual([m["text"] for m in history.get_codex_history("s")], ["[Image #1] hola"])


if __name__ == "__main__":
    unittest.main()
