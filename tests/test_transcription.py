"""Tests for voice notes: OpenAI, local fallback and routing."""

import asyncio
import os
import sys
import unittest
from unittest import mock
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestServer

from shepherd.transcription import Transcriber, Transcript, TranscriptionError
from tests.test_reliability import _Case


class TestProviders(unittest.IsolatedAsyncioTestCase):
    """Each provider gets the request its API expects, and they are tried in order."""

    async def asyncSetUp(self):
        import json as _json
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "aud_x.ogg")
        with open(self.path, "wb") as f:
            f.write(b"OggS-data")
        self.seen = []
        self.fail = set()

        def route(name, reply):
            async def handler(request):
                if name in self.fail:
                    return web.json_response({"error": "no"}, status=401)
                body = await (request.post() if request.content_type.startswith("multipart") else request.read())
                if isinstance(body, bytes) and request.content_type == "application/json":
                    body = _json.loads(body)
                elif not isinstance(body, bytes):
                    body = {k: (v.file.read() if hasattr(v, "file") else v) for k, v in body.items()}
                self.seen.append((name, request.path, dict(request.headers), request.query, body))
                return web.json_response(reply(request))
            return handler

        app = web.Application()
        app.router.add_post("/groq/audio/transcriptions", route("groq", lambda r: {"text": " desde groq "}))
        app.router.add_post("/mistral/audio/transcriptions", route("mistral", lambda r: {"text": "desde mistral"}))
        app.router.add_post("/dg", route("deepgram", lambda r: {
            "results": {"channels": [{"alternatives": [{"transcript": "desde deepgram"}]}]}}))
        app.router.add_post("/el", route("elevenlabs", lambda r: {"text": "desde elevenlabs"}))
        app.router.add_post("/aai/upload", route("aai-upload", lambda r: {"upload_url": "https://cdn/x"}))
        app.router.add_post("/aai/transcript", route("aai-job", lambda r: {"id": "t1", "status": "queued"}))
        polls = iter([{"status": "processing"}, {"status": "completed", "text": "desde assemblyai"}])
        app.router.add_get("/aai/transcript/t1", route("aai-poll", lambda r: next(polls)))
        app.router.add_post("/gm/models/{model}", route("gemini", lambda r: {
            "candidates": [{"content": {"parts": [{"text": "desde gemini\n"}]}}]}))
        self.server = TestServer(app)
        await self.server.start_server()
        u = lambda p: str(self.server.make_url(p))
        self.urls = {"groq": u("/groq"), "mistral": u("/mistral"), "deepgram": u("/dg"),
                     "elevenlabs": u("/el"), "assemblyai": u("/aai"), "gemini": u("/gm")}
        self.keys = {p: f"k-{p}" for p in self.urls}

    async def asyncTearDown(self):
        await self.server.close()

    def make(self, providers, keys=None):
        t = Transcriber(api_key="", keys=self.keys if keys is None else keys, providers=providers,
                        urls=self.urls, local_models=["tiny"])
        t._local = AsyncMock(return_value="local")
        return t

    async def test_each_provider(self):
        for provider in self.urls:
            self.seen = []
            result = await self.make([provider]).transcribe(self.path)
            self.assertEqual(result, Transcript(f"desde {provider}", provider))

    async def test_groq_and_mistral_speak_openai(self):
        await self.make(["groq"]).transcribe(self.path)
        _, path, headers, _, form = self.seen[0]
        self.assertEqual(headers["Authorization"], "Bearer k-groq")
        self.assertEqual(form["model"], "whisper-large-v3-turbo")
        self.assertEqual(form["file"], b"OggS-data")
        self.seen = []
        await self.make(["mistral"]).transcribe(self.path)
        self.assertEqual(self.seen[0][4]["model"], "voxtral-mini-latest")
        self.assertNotIn("prompt", self.seen[0][4])

    async def test_deepgram_request(self):
        await self.make(["deepgram"]).transcribe(self.path)
        _, _, headers, query, body = self.seen[0]
        self.assertEqual(headers["Authorization"], "Token k-deepgram")
        self.assertEqual(headers["Content-Type"], "audio/ogg")
        self.assertEqual(query["model"], "nova-3")
        self.assertIn("commit", query.getall("keyterm"))
        self.assertEqual(body, b"OggS-data")

    async def test_elevenlabs_request(self):
        await self.make(["elevenlabs"]).transcribe(self.path)
        _, _, headers, _, form = self.seen[0]
        self.assertEqual(headers["xi-api-key"], "k-elevenlabs")
        self.assertEqual(form["model_id"], "scribe_v2")
        self.assertEqual(form["file"], b"OggS-data")

    async def test_assemblyai_uploads_then_waits(self):
        with mock.patch("shepherd.transcription.asyncio.sleep", AsyncMock()):
            await self.make(["assemblyai"]).transcribe(self.path)
        names = [s[0] for s in self.seen]
        self.assertEqual(names, ["aai-upload", "aai-job", "aai-poll", "aai-poll"])
        self.assertEqual(self.seen[0][2]["Authorization"], "k-assemblyai")
        self.assertEqual(self.seen[1][4]["audio_url"], "https://cdn/x")

    async def test_gemini_request(self):
        await self.make(["gemini"]).transcribe(self.path)
        _, path, headers, _, body = self.seen[0]
        self.assertEqual(path, "/gm/models/gemini-2.5-flash:generateContent")
        self.assertEqual(headers["x-goog-api-key"], "k-gemini")
        audio = body["contents"][0]["parts"][1]["inline_data"]
        self.assertEqual(audio["mime_type"], "audio/ogg")

    async def test_order_and_fallback(self):
        self.fail = {"deepgram"}
        result = await self.make(["deepgram", "groq", "local"]).transcribe(self.path)
        self.assertEqual(result.engine, "groq")
        self.fail = {"deepgram", "groq"}
        self.assertEqual((await self.make(["deepgram", "groq", "local"]).transcribe(self.path)).engine, "local:tiny")

    async def test_providers_without_a_key_are_skipped(self):
        t = self.make(["openai", "deepgram", "groq", "local"], keys={"groq": "k"})
        self.assertEqual(t.active_providers(), ["groq", "local"])
        self.assertEqual((await t.transcribe(self.path)).engine, "groq")
        self.assertEqual([s[0] for s in self.seen], ["groq"])

    async def test_without_local_nothing_works_is_an_error(self):
        self.fail = {"groq"}
        with self.assertRaises(TranscriptionError):
            await self.make(["groq"]).transcribe(self.path)


class TestTranscriber(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "aud_x.ogg")
        with open(self.path, "wb") as f:
            f.write(b"OggS-data")
        self.requests = []
        self.response = (200, {"text": " hola "})

        async def handler(request):
            form = await request.post()
            fields = {k: v for k, v in form.items() if k != "file"}
            fields["file"] = (form["file"].filename, form["file"].file.read())
            self.requests.append((request.headers["Authorization"], fields))
            status, body = self.response
            return web.json_response(body, status=status)

        app = web.Application()
        app.router.add_post("/v1/audio/transcriptions", handler)
        self.server = TestServer(app)
        await self.server.start_server()
        self.t = self.make("key")
        self.t._local = AsyncMock(return_value="local text")

    async def asyncTearDown(self):
        await self.server.close()

    def make(self, key):
        return Transcriber(api_key=key, base_url=str(self.server.make_url("/v1")), local_models=["big", "tiny"],
                           keys={}, providers=["openai", "local"])

    async def test_openai_request(self):
        self.assertEqual(await self.t.transcribe(self.path), Transcript("hola", "openai"))
        auth, form = self.requests[0]
        self.assertEqual(auth, "Bearer key")
        self.assertEqual(form["model"], "whisper-1")
        self.assertEqual(form["file"], ("audio.ogg", b"OggS-data"))
        self.t._local.assert_not_called()

    async def test_openai_silence_hallucination_is_dropped(self):
        self.response = (200, {"text": "Gracias por ver", "segments": [
            {"text": " Gracias por ver", "no_speech_prob": 0.9, "avg_logprob": -1.4}]})
        self.assertEqual((await self.t.transcribe(self.path)).text, "")

    async def test_http_errors_fall_back_to_local(self):
        for status in (401, 429, 500):
            self.response = (status, {"error": "x"})
            self.assertEqual(await self.t.transcribe(self.path), Transcript("local text", "local:big"))

    async def test_malformed_response_falls_back(self):
        self.response = (200, {"unexpected": 1})
        self.assertEqual((await self.t.transcribe(self.path)).engine, "local:big")

    async def test_unreachable_falls_back(self):
        await self.server.close()
        self.assertEqual((await self.t.transcribe(self.path)).engine, "local:big")

    async def test_timeout_falls_back(self):
        with mock.patch("shepherd.transcription.STT_TIMEOUT_SECONDS", 0.0001):
            self.assertEqual((await self.t.transcribe(self.path)).engine, "local:big")

    async def test_no_key_never_contacts_openai(self):
        t = self.make("")
        t._local = AsyncMock(return_value="x")
        self.assertEqual((await t.transcribe(self.path)).engine, "local:big")
        self.assertEqual(self.requests, [])

    async def test_oversized_file_goes_local(self):
        with mock.patch("shepherd.transcription.MAX_UPLOAD_BYTES", 3):
            self.assertEqual((await self.t.transcribe(self.path)).engine, "local:big")
        self.assertEqual(self.requests, [])

    async def test_second_local_model_then_error(self):
        t = self.make("")
        t._local = AsyncMock(side_effect=[TranscriptionError("oom"), "ok"])
        self.assertEqual(await t.transcribe(self.path), Transcript("ok", "local:tiny"))
        t._local = AsyncMock(side_effect=TranscriptionError("no"))
        with self.assertRaises(TranscriptionError):
            await t.transcribe(self.path)

    async def test_missing_file(self):
        with self.assertRaises(TranscriptionError):
            await self.t.transcribe("/nope.ogg")

    async def test_local_worker_output_failure_and_timeout(self):
        real = asyncio.create_subprocess_exec
        procs = []

        def run(code):
            async def spawn(*args, **kw):
                procs.append(await real(sys.executable, "-c", code, **kw))
                return procs[-1]
            return mock.patch("shepherd.transcription.asyncio.create_subprocess_exec", spawn)

        t = self.make("")
        with run("print('noise'); print('{\"text\": \" hola \"}')"):
            self.assertEqual(await t._local(self.path, "m"), "hola")
        with run("raise SystemExit('boom')"):
            with self.assertRaisesRegex(TranscriptionError, "boom"):
                await t._local(self.path, "m")
        with run("import time; time.sleep(60)"), mock.patch("shepherd.transcription.STT_LOCAL_TIMEOUT_SECONDS", 0.2):
            with self.assertRaises(asyncio.TimeoutError):
                await t._local(self.path, "m")
        self.assertIsNotNone(procs[-1].returncode, "worker left running")


class TestVoiceMessages(_Case):
    def setUp(self):
        super().setUp()
        self.coord.herdr.list_agents = AsyncMock(return_value=[{"pane_id": "w1:p1", "agent": "claude"}])
        self.coord.herdr.prompt_agent = AsyncMock(return_value=True)
        self.coord.herdr.send_keys_agent = AsyncMock(return_value=True)
        self.coord.transcriber.transcribe = AsyncMock(return_value=Transcript("corre los\n tests", "openai"))

    def voice(self, **extra):
        return {**self.wa("[ptt received]"), "hasMedia": True, "mediaType": "ptt", "mediaUrls": ["/a.ogg"], **extra}

    async def test_voice_note_becomes_prompt_and_is_not_echoed_as_desktop_prompt(self):
        await self.coord.handle_whatsapp_message(self.voice())
        self.coord.transcriber.transcribe.assert_awaited_once_with("/a.ogg")
        self.coord.herdr.prompt_agent.assert_awaited_once_with("w1:p1", "corre los tests")
        self.assertEqual(self.sent, ["🎙️ _openai_\ncorre los tests"])
        await self.sync([{"id": "u1", "role": "user", "text": "corre los tests",
                          "hash": __import__("shepherd.utils").utils.norm_hash("corre los tests")}])
        self.assertEqual(len(self.sent), 1)

    async def test_spoken_word_is_never_a_command(self):
        self.coord.transcriber.transcribe = AsyncMock(return_value=Transcript("stop", "openai"))
        await self.coord.handle_whatsapp_message(self.voice(mediaType="audio"))
        self.coord.herdr.send_keys_agent.assert_not_called()
        self.coord.herdr.prompt_agent.assert_awaited_once_with("w1:p1", "stop")

    async def test_unauthorized_audio_is_never_transcribed(self):
        await self.coord.handle_whatsapp_message(self.voice(senderId="111@s.whatsapp.net"))
        self.coord.transcriber.transcribe.assert_not_called()
        self.assertEqual(self.sent, [])

    async def test_problems_are_reported_and_nothing_reaches_the_agent(self):
        cases = [
            (self.voice(mediaUrls=[]), None, "could not be downloaded"),
            (self.voice(), Transcript("", "openai"), "No speech"),
            (self.voice(), TranscriptionError("boom"), "boom"),
        ]
        for data, outcome, expected in cases:
            self.coord.transcriber.transcribe = AsyncMock(side_effect=[outcome])
            await self.coord.handle_whatsapp_message(data)
            self.assertIn(expected, self.sent[-1])
        self.entry["status"] = "offline"
        self.coord.transcriber.transcribe = AsyncMock()
        await self.coord.handle_whatsapp_message(self.voice())
        self.assertIn("offline", self.sent[-1])
        self.coord.transcriber.transcribe.assert_not_called()
        self.coord.herdr.prompt_agent.assert_not_called()

    async def test_text_after_voice_note_waits_but_commands_do_not(self):
        release = asyncio.Event()

        async def slow(path):
            await release.wait()
            return Transcript("primero", "local:m")

        self.coord.transcriber.transcribe = slow
        self.coord.accept_whatsapp_message(self.voice())
        self.coord.accept_whatsapp_message(self.wa("segundo"))
        self.coord.accept_whatsapp_message(self.wa("/ping"))
        await asyncio.sleep(0.05)
        self.assertIn("Pong", self.sent[-1])
        release.set()
        await self.coord.drain(timeout=2)
        self.assertEqual([c.args[1] for c in self.coord.herdr.prompt_agent.await_args_list], ["primero", "segundo"])


if __name__ == "__main__":
    unittest.main()
