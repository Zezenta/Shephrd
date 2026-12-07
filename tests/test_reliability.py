"""Tests for delivery, Herdr outages, key sending and webhook authentication."""

import asyncio
import os
import stat
import tempfile
import unittest
from unittest import mock
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer

import shephrd.config
import shephrd.coordinator
from shephrd.clients.herdr import HerdrClient
from shephrd.clients.whatsapp import ChunksResult, SendStatus, WhatsAppClient
from shephrd.commands import COMMAND_METHODS, CommandHandlers
from shephrd.coordinator import ShephrdCoordinator
from shephrd.utils import norm_hash
from tests.helpers import patch_coordinator
import shephrd.utils
import shephrd.constants

OWNER = "593999999999"


def _msg(n, role="agent", text=None):
    text = text or f"text {n}"
    return {"id": f"m{n}", "role": role, "text": text, "hash": norm_hash(text)}


class _Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.coord = ShephrdCoordinator(registry_file=os.path.join(tmp.name, "reg.json"))
        self.coord.chat.make_admin = AsyncMock(return_value="done")  # no real bridge in tests
        wa = self.coord.chat
        wa._min_send_interval = 0
        wa.send_typing = AsyncMock(return_value=True)
        self.sent = []
        self.outcomes = []  # results for upcoming sends; SENT once exhausted

        async def send(jid, text, retries=2):
            status = self.outcomes.pop(0) if self.outcomes else SendStatus.SENT
            if status is SendStatus.SENT:
                self.sent.append(text)
            return status

        wa.send_message = send
        patcher = patch_coordinator("ALLOWED_SENDER_IDS", {OWNER})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.entry = {
            "group_jid": "g@g.us", "group_name": "G", "agent_kind": "claude", "session_id": "s", "cwd": self.tmp,
            "active_pane_id": "w1:p1", "status": "online", "synced_msg_ids": [], "dedup_v2": True,
        }
        self.coord.registry.data["agents"]["fp"] = self.entry

    async def sync(self, messages):
        with patch_coordinator("fetch_recent_history", AsyncMock(return_value=messages)):
            return await self.coord.sync_missing_history(self.entry)

    def wa(self, body):
        return {"chatId": "g@g.us", "body": body, "senderId": f"{OWNER}@s.whatsapp.net"}


class TestHerdrOutage(_Case):
    async def test_cli_failure_is_unknown_not_empty(self):
        c = HerdrClient("/nope")
        for result in [(1, "", "down"), (0, "garbage", ""), (0, "{}", "")]:
            c._run_cli = AsyncMock(return_value=result)
            self.assertIsNone(await c.list_agents())
        c._run_cli = AsyncMock(side_effect=FileNotFoundError)
        self.assertIsNone(await c.list_agents())
        c._run_cli = AsyncMock(return_value=(0, '{"result": {"agents": []}}', ""))
        self.assertEqual(await c.list_agents(), [])

    async def test_hung_cli_is_killed(self):
        real = asyncio.create_subprocess_exec

        async def hang(*args, **kw):
            return await real("sleep", "30", **kw)

        with mock.patch("asyncio.create_subprocess_exec", hang):
            with self.assertRaises(asyncio.TimeoutError):
                await HerdrClient("/nope").real_run_cli("agent", "list", timeout=0.1)

    async def test_outage_keeps_agents_online_and_real_exit_does_not(self):
        self.coord.check_bridge_health = AsyncMock()
        self.coord.herdr.list_agents = AsyncMock(return_value=None)
        await self.coord.sync_agents()
        await self.coord.poll_agent_terminal_changes()
        self.assertEqual(self.entry["status"], "online")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.coord.get_metrics()["herdr_connected"])
        self.coord.herdr.list_agents = AsyncMock(return_value=[])
        await self.coord.poll_agent_terminal_changes()
        self.assertEqual(self.entry["status"], "offline")

    async def test_prompt_during_outage_is_reported(self):
        self.coord.herdr.list_agents = AsyncMock(return_value=None)
        self.coord.herdr.prompt_agent = AsyncMock()
        await self.coord.handle_message(self.wa("hola"))
        self.coord.herdr.prompt_agent.assert_not_called()
        self.assertIn("not responding", self.sent[-1])
        self.assertEqual(self.entry["status"], "online")


class TestWorkspaceName(_Case):
    """Groups are named after the Herdr workspace, and follow it when it is renamed."""
    KEY = "claude:s"

    def setUp(self):
        super().setUp()
        agents = self.coord.registry.data["agents"]
        agents.clear()
        self.entry.update(fingerprint=self.KEY, session_id="s", tab_id="w16:t1", workspace_id="w16",
                          workspace="proj", group_name="📁 proj (Claude)", status="online",
                          active_pane_id="w16:p1")
        agents[self.KEY] = self.entry
        self.coord.check_bridge_health = AsyncMock()
        self.coord.chat.get_groups = AsyncMock(return_value={"success": True, "groups": {}})
        self.coord.chat.create_community_group = AsyncMock(return_value={"group": {"id": "new@g.us"}})
        self.coord.chat.rename_group = AsyncMock(return_value=True)

    async def tick(self, label, cwd=None):
        self.coord.herdr.get_snapshot = AsyncMock(return_value={
            "workspaces": [{"workspace_id": "w16", "label": label}],
            "tabs": [{"tab_id": "w16:t1", "workspace_id": "w16", "number": 1}],
        })
        agent = {"workspace_id": "w16", "tab_id": "w16:t1", "pane_id": "w16:p1", "agent": "claude",
                 "cwd": cwd or self.tmp, "agent_session": {"value": "s"}}
        self.coord.herdr.list_agents = AsyncMock(return_value=[agent])
        with patch_coordinator("fetch_recent_history", AsyncMock(return_value=[])):
            await self.coord.sync_agents()

    async def test_renamed_workspace_renames_the_group(self):
        await self.tick("proj")
        self.coord.chat.rename_group.assert_not_called()
        await self.tick("Polsklaude")
        self.coord.chat.rename_group.assert_awaited_once_with(self.entry["group_jid"], "📁 Polsklaude (Claude)")
        self.assertEqual((self.entry["group_name"], self.entry["workspace"]), ("📁 Polsklaude (Claude)", "Polsklaude"))
        await self.tick("Polsklaude")
        self.coord.chat.rename_group.assert_awaited_once()

    async def test_tab_part_of_the_title_is_kept(self):
        self.entry["group_name"] = "📁 proj · analyze (Claude)"
        await self.tick("data")
        self.assertEqual(self.entry["group_name"], "📁 data · analyze (Claude)")

    async def test_failed_rename_waits_before_trying_again(self):
        self.coord.chat.rename_group.return_value = False
        await self.tick("new")
        await self.tick("new")
        self.coord.chat.rename_group.assert_awaited_once()
        self.assertEqual(self.entry["workspace"], "proj")

    async def test_named_workspace_in_the_home_folder_gets_a_group(self):
        self.coord.registry.data["agents"].clear()
        with patch_coordinator("IGNORED_CWDS", {os.path.realpath(self.tmp)}):
            await self.tick(os.path.basename(self.tmp))
            self.coord.chat.create_community_group.assert_not_called()
            await self.tick("Polsklaude")
        self.coord.chat.create_community_group.assert_awaited_once()
        self.assertEqual(self.coord.chat.create_community_group.call_args.kwargs["subject"], "📁 Polsklaude (Claude)")


class TestHumanAdmin(_Case):
    """The human is made an admin of the community and of every group, once each."""

    def setUp(self):
        super().setUp()
        patcher = patch_coordinator("ADMIN_PACE_SECONDS", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_community_and_groups_once_each(self):
        self.coord.chat.make_admin = AsyncMock(return_value="done")
        with patch_coordinator("USER_PHONE", "1@s.whatsapp.net"), patch_coordinator("COMMUNITY_JID", "c@g.us"):
            await self.coord.ensure_human_admin()
            await self.coord.ensure_human_admin()
        calls = [(c.args[0], c.kwargs["community"]) for c in self.coord.chat.make_admin.await_args_list]
        self.assertEqual(calls, [(self.entry["group_jid"], False), ("c@g.us", True)])

    async def test_stops_at_the_first_failure_and_tries_again_later(self):
        self.coord.chat.make_admin = AsyncMock(return_value="later")
        with patch_coordinator("USER_PHONE", "1@s.whatsapp.net"), patch_coordinator("COMMUNITY_JID", "c@g.us"):
            self.assertFalse(await self.coord.ensure_human_admin())
            self.assertFalse(await self.coord.ensure_human_admin())
        self.assertEqual(self.coord.chat.make_admin.await_count, 2)
        self.assertNotIn("human_admin_of", self.coord.registry.data)

    async def test_forbidden_group_is_skipped_for_good(self):
        self.coord.chat.make_admin = AsyncMock(side_effect=["never", "done", "done"])
        with patch_coordinator("USER_PHONE", "1@s.whatsapp.net"), patch_coordinator("COMMUNITY_JID", "c@g.us"):
            self.assertTrue(await self.coord.ensure_human_admin())
            self.assertTrue(await self.coord.ensure_human_admin())
        self.assertEqual(self.coord.chat.make_admin.await_count, 2)


class TestSessionWait(_Case):
    KEY = "claude:s"

    def setUp(self):
        super().setUp()
        agents = self.coord.registry.data["agents"]
        agents.clear()
        self.entry.update(fingerprint=self.KEY, tab_id="w15:t1", workspace_id="w15", workspace="proj",
                          group_name="📁 proj (Claude)", status="offline", active_pane_id=None)
        agents[self.KEY] = self.entry
        self.coord.check_bridge_health = AsyncMock()
        self.coord.chat.get_groups = AsyncMock(return_value={"success": True, "groups": {}})
        self.coord.chat.create_community_group = AsyncMock(return_value={"group": {"id": "new@g.us"}})
        self.coord.herdr.get_snapshot = AsyncMock(return_value={
            "workspaces": [{"workspace_id": "w16", "label": "proj"}],
            "tabs": [{"tab_id": "w16:t1", "workspace_id": "w16", "number": 1}],
        })

    async def tick(self, session=None, elapsed=0.0, kind="claude"):
        agent = {"workspace_id": "w16", "tab_id": "w16:t1", "pane_id": "w16:p1", "agent": kind, "cwd": self.tmp}
        if session:
            agent["agent_session"] = {"value": session}
        self.coord.herdr.list_agents = AsyncMock(return_value=[agent])
        for key in self.coord._sessionless_since:
            self.coord._sessionless_since[key] -= elapsed
        with patch_coordinator("fetch_recent_history", AsyncMock(return_value=[])):
            await self.coord.sync_agents()

    async def test_reopened_workspace_reconnects_without_a_second_group(self):
        await self.tick()
        await self.tick(elapsed=7)
        self.assertEqual((self.sent, self.entry["status"]), ([], "offline"))
        await self.tick(session="s")
        self.coord.chat.create_community_group.assert_not_called()
        self.assertEqual((self.entry["status"], self.entry["active_pane_id"]), ("online", "w16:p1"))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(list(self.coord.registry.data["agents"]), [self.KEY])

    async def test_same_title_is_only_reused_within_the_own_community(self):
        self.coord.registry.data["agents"].clear()
        await self.tick(session="probe")
        title = self.coord.chat.create_community_group.call_args.kwargs["subject"]
        for parent, created in (("other@g.us", 1), ("mine@g.us", 0)):
            self.coord.registry.data["agents"].clear()
            self.coord.chat.create_community_group.reset_mock()
            self.coord.chat.get_groups.return_value = {
                "success": True, "groups": {"found@g.us": {"subject": title, "linkedParent": parent}},
            }
            with patch_coordinator("COMMUNITY_JID", "mine@g.us"):
                await self.tick(session="probe")
            self.assertEqual(self.coord.chat.create_community_group.call_count, created)

    async def test_sessionless_leftover_of_the_same_tab_is_not_revived(self):
        key = f"claude:{self.tmp}:w16:t1"
        leftover = {**self.entry, "group_jid": "old@g.us", "group_name": "📁 proj · p1 (Claude)",
                    "session_id": None, "tab_id": "w16:t1", "workspace_id": "w16", "fingerprint": key}
        self.coord.registry.data["agents"][key] = leftover
        await self.tick()
        await self.tick(session="s")
        self.assertEqual((leftover["status"], self.entry["status"]), ("offline", "online"))

    async def test_group_is_created_if_no_session_ever_arrives(self):
        await self.tick()
        self.coord.chat.create_community_group.assert_not_called()
        await self.tick(elapsed=21)
        self.coord.chat.create_community_group.assert_awaited_once()

    async def test_agents_without_sessions_do_not_wait(self):
        await self.tick(kind="gemini")
        self.coord.chat.create_community_group.assert_awaited_once()

    async def test_attached_agent_survives_a_tick_without_session(self):
        await self.tick(session="s")
        await self.tick()
        self.assertEqual((self.entry["status"], self.entry["session_id"]), ("online", "s"))
        self.assertIn(self.KEY, self.coord.registry.data["agents"])

    async def test_wait_restarts_when_the_agent_restarts(self):
        await self.tick()
        self.coord.herdr.list_agents = AsyncMock(return_value=[])
        await self.coord.sync_agents()
        self.assertEqual(self.coord._sessionless_since, {})


class TestDelivery(_Case):
    async def test_bridge_failures_are_classified(self):
        c = WhatsAppClient("http://x", min_send_interval=0)
        cases = [
            ({"error": "TimeoutError()", "retryable": False}, SendStatus.UNKNOWN),
            ({"error": "HTTP 500: sendMessage timed out after 60s", "status": 500}, SendStatus.UNKNOWN),
            ({"error": "HTTP 500: Connection Closed", "status": 500}, SendStatus.NOT_SENT),
            ({"error": "HTTP 400: bad", "status": 400}, SendStatus.NOT_SENT),
        ]
        for response, expected in cases:
            c._post_json = AsyncMock(return_value=response)
            self.assertIs(await c.send_message("g", "x"), expected)

    async def test_unknown_outcome_is_never_resent(self):
        self.outcomes = [SendStatus.UNKNOWN]
        await self.sync([_msg(1)])
        await self.sync([_msg(1)])
        self.assertEqual(self.sent, [])
        self.assertIn("m1", self.entry["synced_msg_ids"])

    async def test_chunked_message_resumes_where_it_failed(self):
        text = "\n".join(f"line {i} " + "x" * 90 for i in range(100))
        expected = shephrd.utils.chunk_markdown(text, max_chunk=shephrd.config.MAX_MESSAGE_CHUNK)
        self.assertGreater(len(expected), 2)
        self.outcomes = [SendStatus.SENT, SendStatus.NOT_SENT]
        with mock.patch("shephrd.clients.whatsapp.asyncio.sleep", AsyncMock()):
            await self.sync([_msg(1, text=text)])
            self.assertEqual(self.sent, expected[:1])
            self.coord._send_backoff.clear()
            await self.sync([_msg(1, text=text)])
        self.assertEqual(self.sent, expected)
        self.assertNotIn("partial_send", self.entry)

    async def test_failure_backs_off_and_keeps_order(self):
        self.outcomes = [SendStatus.NOT_SENT]
        history = [_msg(1), _msg(2)]
        await self.sync(history)
        await self.sync(history)  # still backing off
        self.assertEqual(self.sent, [])
        self.coord._send_backoff.clear()
        await self.sync(history)
        self.assertEqual(self.sent, ["text 1", "text 2"])

    async def test_progress_is_saved_per_message(self):
        saved = []
        self.coord.registry.save = lambda: saved.append(list(self.entry["synced_msg_ids"]))
        await self.sync([_msg(1), _msg(2)])
        self.assertIn(["m1"], saved)

    async def test_backlog_after_outage_is_fully_delivered(self):
        history = [_msg(i) for i in range(60)]
        self.entry["synced_msg_ids"] = ["m4"]
        await self.sync(history)
        self.assertEqual(self.sent, [f"text {i}" for i in range(5, 60)])

    async def test_unsynced_history_without_reference_is_limited(self):
        await self.sync([_msg(i) for i in range(60)])
        self.assertEqual(self.sent, [f"text {i}" for i in range(50, 60)])

    async def test_older_gaps_are_not_replayed(self):
        self.entry["synced_msg_ids"] = ["m58", "m59"]
        self.assertEqual(await self.sync([_msg(i) for i in range(60)]), 8)
        self.assertEqual(self.sent[0], "text 50")

    async def test_pending_prompt_does_not_hide_a_failed_backlog(self):
        history = [_msg(i) for i in range(30)] + [_msg(30, "user", "hola")]
        self.entry["synced_msg_ids"] = ["m0"]
        self.entry["pending_wa_prompts"] = [{"hash": norm_hash("hola"), "ts": __import__("time").time()}]
        self.outcomes = [SendStatus.NOT_SENT]
        await self.sync(history)
        self.coord._send_backoff.clear()
        await self.sync(history)
        self.assertEqual(self.sent, [f"text {i}" for i in range(1, 30)])

    async def test_fully_truthy_result(self):
        self.assertTrue(ChunksResult(2, 2))
        self.assertFalse(ChunksResult(1, 2))


class TestCommands(_Case):
    def test_every_command_has_a_handler(self):
        for method in COMMAND_METHODS.values():
            self.assertTrue(asyncio.iscoroutinefunction(getattr(CommandHandlers, method)))
        self.assertTrue(shephrd.constants.BARE_COMMANDS <= shephrd.constants.SHEPHRD_COMMANDS)

    async def test_every_command_answers(self):
        self.coord.herdr.send_keys_agent = AsyncMock(return_value=True)
        self.coord.herdr.list_agents = AsyncMock(return_value=[])
        self.coord.herdr.prompt_agent = AsyncMock()
        args = {"sh": "echo hi", "run": "echo hi", "exec": "echo hi", "keys": "Enter", "key": "Enter", "ctrl": "c", "raw": "x"}
        for name in COMMAND_METHODS:
            before = len(self.sent)
            with mock.patch("shephrd.commands.LOG_FILE", __file__):
                await self.coord.handle_message(self.wa(f"/{name} {args.get(name, '')}"))
            self.assertGreater(len(self.sent), before, name)
        self.coord.herdr.prompt_agent.assert_not_called()

    async def test_disabled_command_and_its_aliases_never_run(self):
        import shephrd.config
        self.coord.herdr.prompt_agent = AsyncMock()
        with mock.patch.object(shephrd.config, "DISABLED_COMMANDS", {"sh"}), \
                mock.patch("asyncio.create_subprocess_shell") as shell:
            for body in ("/sh touch x", "/run touch x", "!exec touch x"):
                await self.coord.handle_message(self.wa(body))
                self.assertIn("turned off", self.sent[-1])
            await self.coord.handle_message(self.wa("/help"))
            self.assertIn("Turned off on this machine: `/exec`, `/run`, `/sh`", self.sent[-1])
        shell.assert_not_called()
        self.coord.herdr.prompt_agent.assert_not_called()

    async def test_keys_are_sent_separately_and_failure_is_reported(self):
        self.coord.herdr.send_keys_agent = AsyncMock(return_value=True)
        await self.coord.handle_message(self.wa("/keys C-c Enter"))
        self.coord.herdr.send_keys_agent.assert_awaited_once_with("w1:p1", "C-c", "Enter")
        self.coord.herdr.send_keys_agent = AsyncMock(return_value=False)
        for body in ("/keys Enter", "/stop"):
            await self.coord.handle_message(self.wa(body))
            self.assertIn("Could not send", self.sent[-1])

    async def test_prompts_to_one_group_keep_their_order(self):
        self.coord.herdr.list_agents = AsyncMock(return_value=[{"pane_id": "w1:p1", "agent": "claude"}])
        order = []

        async def prompt(pane, text):
            await asyncio.sleep(0.05 if text == "uno" else 0)
            order.append(text)
            return True

        self.coord.herdr.prompt_agent = prompt
        self.assertTrue(self.coord.accept_message(self.wa("uno")))
        self.assertTrue(self.coord.accept_message(self.wa("dos")))
        await self.coord.drain(timeout=2)
        self.assertEqual(order, ["uno", "dos"])


class TestWebhookToken(unittest.TestCase):
    def test_token_is_generated_once_and_private(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "token")
            with mock.patch.object(shephrd.config, "WEBHOOK_TOKEN_FILE", path), \
                    mock.patch.object(shephrd.config, "_webhook_token", None), \
                    mock.patch.dict(os.environ, {"SHEPHRD_WEBHOOK_TOKEN": ""}):
                token = shephrd.config.get_webhook_token()
                self.assertGreaterEqual(len(token), 32)
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
                shephrd.config._webhook_token = None
                self.assertEqual(shephrd.config.get_webhook_token(), token)
                self.assertIn(f"?token={token}", shephrd.config.authenticated_webhook_url())


class TestWebhookEndpoint(_Case):
    async def asyncSetUp(self):
        with mock.patch("shephrd.config.LOG_FILE", os.path.join(self.tmp, "daemon.log")), \
                mock.patch("shephrd.config.LEGACY_REGISTRY_FILE", os.path.join(self.tmp, "none.json")), \
                mock.patch("shephrd.coordinator.ShephrdCoordinator", return_value=self.coord):
            import importlib
            import shephrd_daemon
            self.daemon = importlib.reload(shephrd_daemon)
        self.daemon.root_logger.handlers.clear()
        p = mock.patch.object(self.daemon, "get_webhook_token", lambda: "secret")
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(TestServer(await self.daemon.init_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_requires_token(self):
        self.coord.accept_message = mock.Mock()
        for url in ("/webhook", "/webhook?token=", "/webhook?token=wrong", "/webhook?token=%C3%B1"):
            resp = await self.client.post(url, json=self.wa("/sh id"))
            self.assertEqual(resp.status, 403)
        self.coord.accept_message.assert_not_called()

    async def test_slow_command_is_acknowledged_at_once(self):
        loop = asyncio.get_running_loop()
        start = loop.time()
        resp = await self.client.post("/webhook?token=secret", json=self.wa("/sh sleep 1; echo fin"))
        self.assertEqual((resp.status, await resp.json()), (200, {"handled": True}))
        self.assertLess(loop.time() - start, 0.8)
        await self.coord.drain(timeout=5)
        self.assertIn("fin", self.sent[-1])

    async def test_unknown_group_is_left_to_the_bridge(self):
        resp = await self.client.post("/webhook?token=secret", json={**self.wa("x"), "chatId": "other@g.us"})
        self.assertEqual(await resp.json(), {"handled": False})


if __name__ == "__main__":
    unittest.main()
