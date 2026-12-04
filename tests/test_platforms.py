"""Telegram and Discord clients, against fake servers that speak their APIs."""

import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestServer

from shepherd.chat_format import whatsapp_to_discord, whatsapp_to_telegram_html
from shepherd.clients.base import SendStatus
from shepherd.clients.discord import DiscordClient, channel_name
from shepherd.clients.telegram import TelegramClient, parse_chat_id
from shepherd.config import bare_whatsapp_id, is_group_chat

TOKEN = "123:abc"
_sleep = asyncio.sleep  # the real one, for tests that replace asyncio.sleep
GROUP = "-1001"


class TestFormatting(unittest.TestCase):
    TEXT = "🔐 *[Permission]*\nRun `a<b && c`?\n```\nif x < 3: print(\"*no*\")\n```\n_Reply. `/keys esc` cancels._ snake_case 2 * 3 ~old~"

    def test_telegram_html(self):
        self.assertEqual(
            whatsapp_to_telegram_html(self.TEXT),
            "🔐 <b>[Permission]</b>\nRun <code>a&lt;b &amp;&amp; c</code>?\n<pre>if x &lt; 3: print(\"*no*\")</pre>\n"
            "<i>Reply. <code>/keys esc</code> cancels.</i> snake_case 2 * 3 <s>old</s>",
        )

    def test_discord_markdown(self):
        self.assertEqual(
            whatsapp_to_discord(self.TEXT),
            "🔐 **[Permission]**\nRun `a<b && c`?\n```\nif x < 3: print(\"*no*\")\n```\n"
            "*Reply. `/keys esc` cancels.* snake_case 2 * 3 ~~old~~",
        )


class TestIds(unittest.TestCase):
    def test_platform_ids(self):
        self.assertEqual(parse_chat_id("tg:-1001:45"), ("-1001", 45))
        self.assertEqual(bare_whatsapp_id("tg:42"), "tg:42")
        self.assertEqual(bare_whatsapp_id("dc:42"), "dc:42")
        self.assertEqual(bare_whatsapp_id("5930:3@s.whatsapp.net"), "5930")
        self.assertTrue(is_group_chat("tg:-1001:45") and is_group_chat("dc:9") and is_group_chat("1@g.us"))
        self.assertFalse(is_group_chat("1@s.whatsapp.net") or is_group_chat(""))
        self.assertEqual(channel_name("📁 api · backend (Claude)"), "api-backend-claude")


class FakeTelegram:
    """Answers Bot API calls; tests queue updates and inspect what was called."""

    def __init__(self):
        self.calls = []
        self.updates = asyncio.Queue()
        self.replies = {}  # method -> list of answers to give first
        self.files = {"voice/1.oga": b"OggS-voice", "photos/2.jpg": b"\xff\xd8jpeg"}
        self.next_topic = 100

    async def handle(self, request):
        method = request.match_info["method"]
        assert request.match_info["token"] == TOKEN
        body = await request.json()
        self.calls.append((method, body))
        if self.replies.get(method):
            return web.json_response(self.replies[method].pop(0))
        if method == "getUpdates":
            try:
                update = await asyncio.wait_for(self.updates.get(), timeout=0.2)
                return web.json_response({"ok": True, "result": [update]})
            except asyncio.TimeoutError:
                return web.json_response({"ok": True, "result": []})
        if method == "createForumTopic":
            self.next_topic += 1
            return web.json_response({"ok": True, "result": {"message_thread_id": self.next_topic, "name": body["name"]}})
        if method == "getFile":
            path = {"v1": "voice/1.oga", "p2": "photos/2.jpg"}[body["file_id"]]
            return web.json_response({"ok": True, "result": {"file_path": path}})
        return web.json_response({"ok": True, "result": {"id": 1}})

    async def file(self, request):
        return web.Response(body=self.files[request.match_info["path"]])


class TestTelegramClient(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeTelegram()
        app = web.Application()
        app.router.add_post("/bot{token}/{method}", self.fake.handle)
        app.router.add_get("/file/bot{token}/{path:.+}", self.fake.file)
        self.server = TestServer(app)
        await self.server.start_server()
        self.tmp = tempfile.TemporaryDirectory()
        self.client = TelegramClient(TOKEN, GROUP, api_url=str(self.server.make_url("")).rstrip("/"),
                                     media_dir=self.tmp.name, min_send_interval=0)
        self.received = []
        self.client.on_message = lambda data: self.received.append(data) or True

    async def asyncTearDown(self):
        await self.client.close()
        await self.server.close()
        self.tmp.cleanup()

    def sent(self, method):
        return [body for m, body in self.fake.calls if m == method]

    async def test_send_goes_to_the_topic_as_html(self):
        self.assertIs(await self.client.send_message("tg:-1001:7", "*hola* `x<y`"), SendStatus.SENT)
        body = self.sent("sendMessage")[0]
        self.assertEqual((body["chat_id"], body["message_thread_id"], body["parse_mode"]), ("-1001", 7, "HTML"))
        self.assertEqual(body["text"], "<b>hola</b> <code>x&lt;y</code>")

    async def test_formatting_telegram_refuses_is_sent_plain(self):
        self.fake.replies["sendMessage"] = [{"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities"}]
        self.assertTrue(await self.client.send_message("tg:-1001:7", "*a*"))
        retry = self.sent("sendMessage")[1]
        self.assertNotIn("parse_mode", retry)
        self.assertEqual(retry["text"], "*a*")

    async def test_rate_limit_waits_and_retries(self):
        self.fake.replies["sendMessage"] = [{"ok": False, "error_code": 429, "parameters": {"retry_after": 3}}]
        with mock.patch("shepherd.clients.telegram.asyncio.sleep", mock.AsyncMock()) as sleep:
            self.assertTrue(await self.client.send_message("tg:-1001:7", "x"))
        sleep.assert_any_call(3.0)

    async def test_refused_message_is_not_sent_and_unreachable_is_not_sent(self):
        self.fake.replies["sendMessage"] = [{"ok": False, "error_code": 400, "description": "message thread not found"}]
        self.assertIs(await self.client.send_message("tg:-1001:7", "x"), SendStatus.NOT_SENT)
        # Nothing listening: the connection is refused, so the message surely did not leave
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        offline = TelegramClient(TOKEN, GROUP, api_url=f"http://127.0.0.1:{port}", min_send_interval=0)
        try:
            self.assertIs(await offline.send_message("tg:-1001:7", "x"), SendStatus.NOT_SENT)
        finally:
            await offline.close()

    async def test_topic_per_agent_and_typing(self):
        res = await self.client.create_community_group("📁 api (Claude)", ["ignored"], "ignored")
        self.assertEqual(res["group"]["id"], "tg:-1001:101")
        self.assertEqual(self.sent("createForumTopic")[0], {"chat_id": GROUP, "name": "📁 api (Claude)"})
        self.assertTrue(await self.client.send_typing("tg:-1001:101"))
        self.assertTrue(await self.client.send_typing("tg:-1001:101", "paused"))
        self.assertEqual(self.sent("sendChatAction"), [{"chat_id": "-1001", "action": "typing", "message_thread_id": 101}])
        self.assertTrue(await self.client.health_check())

    async def poll_until(self, count):
        await self.client.register_webhook("ignored")
        for _ in range(100):
            if len(self.received) >= count:
                return
            await _sleep(0.02)
        self.fail(f"received {self.received}")

    def update(self, uid, **message):
        base = {"message_id": uid, "chat": {"id": int(GROUP), "is_forum": True}, "from": {"id": 42},
                "message_thread_id": 7, "is_topic_message": True}
        self.fake.updates.put_nowait({"update_id": uid, "message": {**base, **message}})

    async def test_messages_become_bridge_events(self):
        self.update(1, text="hola")
        self.update(2, voice={"file_id": "v1", "file_unique_id": "u1", "mime_type": "audio/ogg"})
        self.update(3, photo=[{"file_id": "small"}, {"file_id": "p2", "file_unique_id": "u2"}], caption="mira")
        await self.poll_until(3)
        text, voice, photo = self.received
        self.assertEqual(text, {"chatId": "tg:-1001:7", "senderId": "tg:42", "body": "hola", "messageId": "1"})
        self.assertEqual((voice["mediaType"], voice["body"]), ("ptt", "[ptt received]"))
        with open(voice["mediaUrls"][0], "rb") as f:
            self.assertEqual(f.read(), b"OggS-voice")
        self.assertTrue(voice["mediaUrls"][0].endswith(".ogg"))
        self.assertEqual(os.stat(voice["mediaUrls"][0]).st_mode & 0o777, 0o600)
        self.assertEqual((photo["mediaType"], photo["body"], photo["mime"]), ("image", "mira", "image/jpeg"))
        self.assertTrue(photo["mediaUrls"][0].endswith(".jpg"))
        # Each update is confirmed by asking for the next ones
        offsets = [b.get("offset") for b in self.sent("getUpdates")]
        self.assertIn(4, offsets)

    async def test_other_chats_general_topic_and_bots_are_skipped(self):
        self.update(1, chat={"id": -999, "is_forum": True}, text="otro grupo")
        self.update(2, message_thread_id=None, is_topic_message=False, text="general")
        self.update(3, **{"from": {"id": 5, "is_bot": True}}, text="bot")
        self.update(4, text="ok")
        await self.poll_until(1)
        self.assertEqual([r["body"] for r in self.received], ["ok"])

    async def test_polling_survives_errors(self):
        self.fake.replies["getUpdates"] = [{"ok": False, "error_code": 502, "description": "Bad Gateway"}]
        self.update(1, text="después")
        with mock.patch("shepherd.clients.telegram.asyncio.sleep", mock.AsyncMock()):
            await self.poll_until(1)
        self.assertEqual(self.received[0]["body"], "después")


class FakeDiscord:
    """REST API and Gateway of Discord, enough for the client."""

    def __init__(self):
        self.calls = []
        self.replies = {}
        self.gateway_frames = []  # what the client sent over each connection
        self.events = asyncio.Queue()
        self.connections = 0
        self.drop_first_connection = False

    async def rest(self, request):
        key = f"{request.method} {request.path.removeprefix('/api')}"
        body = await request.json() if request.can_read_body else None
        assert request.headers["Authorization"] == "Bot tok"
        self.calls.append((key, body))
        if self.replies.get(key):
            status, data = self.replies[key].pop(0)
            return web.json_response(data, status=status)
        if key == "GET /gateway/bot":
            return web.json_response({"url": str(request.url.with_path("/gw").with_query(None))})
        if key.endswith("/channels") and request.method == "POST":
            return web.json_response({"id": "555", "name": body["name"]}, status=201)
        if key == "GET /channels/88":
            return web.json_response({"id": "88", "type": 4, "permission_overwrites": [
                {"id": "77", "type": 0, "allow": "0", "deny": "1024"}]})
        if key == "GET /users/@me":
            return web.json_response({"id": "999"})
        if key.endswith("/typing"):
            return web.Response(status=204)
        return web.json_response({"id": "1"})

    async def gateway(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.connections += 1
        frames = []
        self.gateway_frames.append(frames)
        await ws.send_json({"op": 10, "d": {"heartbeat_interval": 45000}})
        first = await ws.receive_json()
        frames.append(first)
        if first["op"] == 2:
            await ws.send_json({"op": 0, "t": "READY", "s": 1, "d": {
                "session_id": "sess", "resume_gateway_url": str(request.url.with_path("/gw").with_query(None)),
                "user": {"id": "999"}}})
        else:
            await ws.send_json({"op": 0, "t": "RESUMED", "s": first["d"]["seq"] + 1, "d": {}})
        if self.drop_first_connection and self.connections == 1:
            await ws.close()
            return ws
        while not ws.closed:
            event = await self.events.get()
            await ws.send_json(event)
        return ws

    async def cdn(self, request):
        return web.Response(body=b"OggS-discord")


class TestDiscordClient(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeDiscord()
        app = web.Application()
        app.router.add_get("/gw/", self.fake.gateway)
        app.router.add_get("/cdn/{name}", self.fake.cdn)
        app.router.add_route("*", "/api/{tail:.*}", self.fake.rest)
        self.server = TestServer(app)
        await self.server.start_server()
        self.tmp = tempfile.TemporaryDirectory()
        self.client = DiscordClient("tok", "77", "88", api_url=str(self.server.make_url("/api")),
                                    media_dir=self.tmp.name, min_send_interval=0)
        self.received = []
        self.client.on_message = lambda data: self.received.append(data) or True

    async def asyncTearDown(self):
        await self.client.close()
        await self.server.close()
        self.tmp.cleanup()

    async def test_send_converts_and_splits_long_messages(self):
        self.assertTrue(await self.client.send_message("dc:555", "*hola*"))
        self.assertEqual(self.fake.calls[0], ("POST /channels/555/messages",
                                              {"content": "**hola**", "allowed_mentions": {"parse": []}}))
        self.fake.calls.clear()
        self.assertTrue(await self.client.send_message("dc:555", "\n\n".join(["párrafo " * 100] * 5)))
        sent = [b["content"] for k, b in self.fake.calls]
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(len(c) <= 2000 for c in sent))

    async def test_failure_after_a_part_was_sent_is_unknown(self):
        self.fake.replies["POST /channels/555/messages"] = [(200, {"id": "1"}), (403, {"message": "Missing Access"})]
        status = await self.client.send_message("dc:555", "\n\n".join(["x " * 600] * 3))
        self.assertIs(status, SendStatus.UNKNOWN)
        self.fake.replies["POST /channels/555/messages"] = [(403, {"message": "Missing Access"})]
        self.assertIs(await self.client.send_message("dc:555", "y"), SendStatus.NOT_SENT)

    async def test_rate_limit_waits_and_retries(self):
        self.fake.replies["POST /channels/555/messages"] = [(429, {"retry_after": 1.5})]
        with mock.patch("shepherd.clients.discord.asyncio.sleep", mock.AsyncMock()) as sleep:
            self.assertTrue(await self.client.send_message("dc:555", "x"))
        sleep.assert_any_call(1.5)

    async def test_channel_per_agent_inside_the_category(self):
        res = await self.client.create_community_group("📁 api · backend (Claude)", [], "")
        self.assertEqual(res["group"]["id"], "dc:555")
        self.assertEqual(self.fake.calls[1], ("POST /guilds/77/channels", {
            "name": "api-backend-claude", "type": 0, "topic": "📁 api · backend (Claude)", "parent_id": "88",
            "permission_overwrites": [{"id": "77", "type": 0, "allow": "0", "deny": "1024"}]}))
        self.assertTrue(await self.client.send_typing("dc:555"))
        self.assertTrue(await self.client.health_check())

    def message(self, seq, **fields):
        data = {"id": str(seq), "channel_id": "555", "guild_id": "77", "author": {"id": "42"}, "content": "", **fields}
        return {"op": 0, "t": "MESSAGE_CREATE", "s": seq, "d": data}

    async def wait_for(self, count):
        for _ in range(200):
            if len(self.received) >= count:
                return
            await _sleep(0.02)
        self.fail(f"received {self.received}")

    async def test_gateway_identifies_and_delivers_messages(self):
        await self.client.register_webhook("ignored")
        cdn = str(self.server.make_url("/cdn/voice.ogg"))
        self.fake.events.put_nowait(self.message(2, content="hola"))
        self.fake.events.put_nowait(self.message(3, author={"id": "999", "bot": True}, content="yo mismo"))
        self.fake.events.put_nowait(self.message(4, guild_id="other", content="otro servidor"))
        self.fake.events.put_nowait(self.message(5, flags=1 << 13, attachments=[
            {"id": "a1", "url": cdn, "filename": "voice-message.ogg", "content_type": "audio/ogg", "size": 10}]))
        await self.wait_for(2)
        hello, voice = self.received
        self.assertEqual(hello, {"chatId": "dc:555", "senderId": "dc:42", "body": "hola", "messageId": "2"})
        self.assertEqual((voice["mediaType"], voice["body"]), ("ptt", "[ptt received]"))
        with open(voice["mediaUrls"][0], "rb") as f:
            self.assertEqual(f.read(), b"OggS-discord")
        identify = self.fake.gateway_frames[0][0]
        self.assertEqual((identify["op"], identify["d"]["token"], identify["d"]["intents"]), (2, "tok", 33281))
        self.assertTrue(self.client.connected)

    async def test_gateway_resumes_after_a_disconnect(self):
        self.fake.drop_first_connection = True
        with mock.patch("shepherd.clients.discord.random.uniform", return_value=0.0):
            await self.client.register_webhook("ignored")
            self.fake.events.put_nowait(self.message(9, content="tras reconectar"))
            await self.wait_for(1)
        resume = self.fake.gateway_frames[1][0]
        self.assertEqual(resume, {"op": 6, "d": {"token": "tok", "session_id": "sess", "seq": 1}})
        self.assertEqual(self.received[0]["body"], "tras reconectar")


class TestCoordinatorOnTelegram(unittest.IsolatedAsyncioTestCase):
    """A whole conversation through the coordinator with the Telegram client."""

    async def asyncSetUp(self):
        self.fake = FakeTelegram()
        app = web.Application()
        app.router.add_post("/bot{token}/{method}", self.fake.handle)
        self.server = TestServer(app)
        await self.server.start_server()
        self.tmp = tempfile.TemporaryDirectory()
        env = {
            "SHEPHERD_PLATFORM": "telegram", "SHEPHERD_TELEGRAM_BOT_TOKEN": TOKEN,
            "SHEPHERD_TELEGRAM_CHAT_ID": GROUP, "SHEPHERD_TELEGRAM_USER_ID": "42",
            "SHEPHERD_TELEGRAM_API_URL": str(self.server.make_url("")).rstrip("/"),
        }
        import shepherd.config as config
        self.patches = [mock.patch.dict(os.environ, env)]
        for name, value in [("CHAT_PLATFORM", "telegram"), ("TELEGRAM_BOT_TOKEN", TOKEN), ("TELEGRAM_CHAT_ID", GROUP),
                            ("ALLOWED_SENDER_IDS", {"tg:42"})]:
            self.patches.append(mock.patch.object(config, name, value))
        for p in self.patches:
            p.start()
        from tests.helpers import patch_coordinator
        self.sender_patch = patch_coordinator("ALLOWED_SENDER_IDS", {"tg:42"}).start()
        import shepherd.clients.telegram as tg
        self.patches.append(mock.patch.object(tg, "TELEGRAM_API_URL", env["SHEPHERD_TELEGRAM_API_URL"]))
        self.patches[-1].start()
        from shepherd.coordinator import ShepherdCoordinator
        self.coord = ShepherdCoordinator(registry_file=os.path.join(self.tmp.name, "reg.json"))
        self.coord.chat.api_url = env["SHEPHERD_TELEGRAM_API_URL"]
        self.coord.chat._min_send_interval = 0

    async def asyncTearDown(self):
        await self.coord.chat.close()
        self.sender_patch.stop()
        for p in reversed(self.patches):
            p.stop()
        await self.server.close()
        self.tmp.cleanup()

    async def test_topic_created_prompt_routed_and_answer_sent(self):
        from shepherd.clients.telegram import TelegramClient
        self.assertIsInstance(self.coord.chat, TelegramClient)
        self.assertIs(self.coord.chat.on_message.__func__, type(self.coord).accept_message)

        entry = {"group_jid": "tg:-1001:7", "group_name": "📁 api (Claude)", "status": "online",
                 "active_pane_id": "w1:p1", "agent_kind": "claude", "session_id": "s",
                 "synced_msg_ids": [], "dedup_v2": True}
        self.coord.registry.data["agents"]["claude:s"] = entry
        self.coord.herdr.list_agents = mock.AsyncMock(return_value=[
            {"pane_id": "w1:p1", "agent": "claude", "agent_status": "idle", "agent_session": {"value": "s"}}])
        self.coord.herdr.read_agent = mock.AsyncMock(return_value="❯ ")
        self.coord.herdr.prompt_agent = mock.AsyncMock(return_value=True)

        handled = self.coord.accept_message({"chatId": "tg:-1001:7", "senderId": "tg:42", "body": "corre los tests"})
        self.assertTrue(handled)
        await self.coord.drain(5)
        self.coord.herdr.prompt_agent.assert_awaited_once_with("w1:p1", "corre los tests")

        # Someone else in the group is ignored
        self.coord.accept_message({"chatId": "tg:-1001:7", "senderId": "tg:7", "body": "rm -rf"})
        await self.coord.drain(5)
        self.coord.herdr.prompt_agent.assert_awaited_once()

        await self.coord._reply("tg:-1001:7", "✅ *Listo*")
        sent = [b for m, b in self.fake.calls if m == "sendMessage"]
        self.assertEqual(sent[-1]["text"], "✅ <b>Listo</b>")
        self.assertEqual(sent[-1]["message_thread_id"], 7)


if __name__ == "__main__":
    unittest.main()
