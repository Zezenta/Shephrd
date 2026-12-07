"""Regression tests for bugs found in the codebase review."""

import asyncio
import os
import tempfile
import unittest
from unittest import mock
from unittest.mock import AsyncMock

import shephrd.coordinator
from shephrd.clients.whatsapp import WhatsAppClient
from shephrd.coordinator import ShephrdCoordinator, generate_agent_group_title
from shephrd.registry import ShephrdRegistry
from shephrd.utils import chunk_markdown, norm_hash
from tests.helpers import patch_coordinator

OWNER = "593999999999"


def _msg(msg_id, role, text):
    return {"id": msg_id, "role": role, "text": text, "hash": norm_hash(text)}


class _CoordinatorCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.coord = ShephrdCoordinator(registry_file=os.path.join(self.tmp.name, "reg.json"))
        self.coord.chat.make_admin = AsyncMock(return_value="done")  # no real bridge in tests
        self.sent = []

        async def send(jid, text, retries=2):
            self.sent.append(text)
            return True

        async def send_chunks(jid, chunks, delay=0.4):
            self.sent.extend(chunks)
            return True

        self.coord.chat.send_message = send
        self.coord.chat.send_message_chunks = send_chunks
        self.coord.chat.send_typing = AsyncMock(return_value=True)
        self.sender_patch = patch_coordinator("ALLOWED_SENDER_IDS", {OWNER})
        self.sender_patch.start()

    def tearDown(self):
        self.sender_patch.stop()
        self.tmp.cleanup()

    def history(self, messages):
        return patch_coordinator("fetch_recent_history", AsyncMock(return_value=messages))


class TestCommandParsing(unittest.TestCase):
    def test_prompts_starting_with_keywords_are_not_commands(self):
        for prompt in [
            "run the tests please",
            "read the README and fix the typos",
            "list all the files you changed",
            "clear the cache and rebuild",
            "history of this module?",
            "status of the PR?",
            "stop using globals here",
            "- fix the bug\n- add tests",
            "/ not a command",
        ]:
            self.assertIsNone(ShephrdCoordinator.parse_command(prompt), prompt)

    def test_single_word_and_numeric_bare_commands_still_work(self):
        self.assertEqual(ShephrdCoordinator.parse_command("Status"), ("status", []))
        self.assertEqual(ShephrdCoordinator.parse_command("history 5"), ("history", ["5"]))
        self.assertEqual(ShephrdCoordinator.parse_command("logs 50"), ("logs", ["50"]))

    def test_free_form_commands_need_prefix(self):
        self.assertIsNone(ShephrdCoordinator.parse_command("sh ls"))
        self.assertEqual(ShephrdCoordinator.parse_command("/sh ls -la"), ("sh", ["ls", "-la"]))
        self.assertEqual(ShephrdCoordinator.parse_command("!read a.txt"), ("read", ["a.txt"]))

    def test_unknown_slash_commands_go_to_agent(self):
        self.assertIsNone(ShephrdCoordinator.parse_command("/compact"))
        self.assertIsNone(ShephrdCoordinator.parse_command("/model opus"))


class TestIncomingMessages(_CoordinatorCase):
    def register(self, **extra):
        entry = {
            "group_jid": "g1@g.us", "group_name": "G", "status": "online",
            "active_pane_id": "w1:p1", "agent_kind": "claude", "cwd": self.tmp.name, **extra,
        }
        self.coord.registry.data["agents"]["fp"] = entry
        self.coord.herdr.list_agents = AsyncMock(return_value=[{"pane_id": "w1:p1", "agent": "claude"}])
        self.coord.herdr.prompt_agent = AsyncMock(return_value=True)
        return entry

    def msg(self, body, sender=f"{OWNER}@s.whatsapp.net"):
        return {"chatId": "g1@g.us", "body": body, "senderId": sender}

    async def test_unauthorized_sender_is_ignored(self):
        self.register()
        self.coord.herdr.send_keys_agent = AsyncMock()
        handled = await self.coord.handle_message(self.msg("/sh id", sender="111111@s.whatsapp.net"))
        self.assertTrue(handled)
        self.assertEqual(self.sent, [])
        self.coord.herdr.prompt_agent.assert_not_called()

    async def test_lid_with_device_suffix_is_authorized(self):
        self.register()
        with patch_coordinator("ALLOWED_SENDER_IDS", {"65987"}):
            await self.coord.handle_message(self.msg("hola", sender="65987:3@lid"))
        self.coord.herdr.prompt_agent.assert_awaited_once_with("w1:p1", "hola")

    async def test_prompt_with_keyword_goes_to_agent(self):
        self.register()
        await self.coord.handle_message(self.msg("run the tests please"))
        self.coord.herdr.prompt_agent.assert_awaited_once_with("w1:p1", "run the tests please")

    async def test_double_slash_passes_command_to_agent(self):
        self.register()
        await self.coord.handle_message(self.msg("//clear"))
        self.coord.herdr.prompt_agent.assert_awaited_once_with("w1:p1", "/clear")

    async def test_failed_prompt_delivery_is_reported(self):
        entry = self.register()
        self.coord.herdr.prompt_agent = AsyncMock(return_value=False)
        await self.coord.handle_message(self.msg("do it"))
        self.assertIn("Could not deliver", self.sent[-1])
        self.assertFalse(entry["awaiting_turn_completion"])
        self.assertEqual(entry["pending_wa_prompts"], [])

    async def test_read_outside_workspace_is_refused(self):
        self.register()
        await self.coord.handle_message(self.msg("/read /etc/passwd"))
        self.assertIn("outside the workspace", self.sent[-1])
        await self.coord.handle_message(self.msg("/read ../../etc/passwd"))
        self.assertIn("outside the workspace", self.sent[-1])

    async def test_read_inside_workspace_works(self):
        self.register()
        with open(os.path.join(self.tmp.name, "notes.txt"), "w") as f:
            f.write("hello")
        await self.coord.handle_message(self.msg("/read notes.txt"))
        self.assertIn("hello", self.sent[-1])

    async def test_sh_timeout_kills_child_processes(self):
        self.register()
        marker = os.path.join(self.tmp.name, "late")
        with mock.patch("asyncio.wait_for", side_effect=asyncio.TimeoutError):
            await self.coord.handle_message(self.msg(f"/sh (sleep 1; touch {marker}) & sleep 30"))
        self.assertIn("Timed Out", self.sent[-1])
        await asyncio.sleep(1.5)
        self.assertFalse(os.path.exists(marker), "background child survived the timeout")


class TestHistoryDedup(_CoordinatorCase):
    def entry(self):
        return {"group_jid": "g@g.us", "agent_kind": "claude", "session_id": "s",
                "synced_msg_ids": [], "dedup_v2": True}

    async def test_repeated_texts_are_delivered_every_time(self):
        e = self.entry()
        hist = [_msg("1", "user", "sí"), _msg("2", "agent", "Listo.")]
        with self.history(hist):
            self.assertEqual(await self.coord.sync_missing_history(e), 2)
        hist += [_msg("3", "user", "sí"), _msg("4", "agent", "Listo.")]
        with self.history(hist):
            self.assertEqual(await self.coord.sync_missing_history(e), 2)
        self.assertEqual(self.sent, ["[PROMPT]\nsí", "Listo.", "[PROMPT]\nsí", "Listo."])

    async def test_whatsapp_prompt_is_not_echoed_but_later_desktop_copy_is(self):
        e = self.entry()
        e["pending_wa_prompts"] = [{"hash": norm_hash("deploy"), "ts": __import__("time").time()}]
        with self.history([_msg("1", "user", "deploy")]):
            await self.coord.sync_missing_history(e)
        self.assertEqual(self.sent, [])
        with self.history([_msg("1", "user", "deploy"), _msg("2", "user", "deploy")]):
            await self.coord.sync_missing_history(e)
        self.assertEqual(self.sent, ["[PROMPT]\ndeploy"])

    async def test_intermediate_reply_does_not_end_turn(self):
        e = self.entry()
        e["awaiting_turn_completion"] = True
        e["wa_in_flight"] = True
        with self.history([_msg("1", "agent", "Working on it...")]):
            await self.coord.sync_missing_history(e)
        self.assertTrue(e["awaiting_turn_completion"])
        self.assertTrue(e["wa_in_flight"])

    async def test_migration_seeds_entry_that_never_synced(self):
        e = {"group_jid": "g@g.us", "agent_kind": "claude", "session_id": "s", "synced_msg_ids": []}
        with self.history([_msg("1", "user", "old"), _msg("2", "agent", "old answer")]):
            self.assertEqual(await self.coord.sync_missing_history(e), 0)
        self.assertTrue(e["dedup_v2"])
        self.assertEqual(self.sent, [])


class TestGroupTitles(unittest.TestCase):
    def test_pane_tag_disambiguates_agents_in_same_tab(self):
        a = generate_agent_group_title("HOLY WAR", "claude", tab_id="wV:t4", pane_id="wV:p3")
        b = generate_agent_group_title("HOLY WAR", "claude", tab_id="wV:t4", pane_id="wV:p4")
        self.assertEqual(a, "📁 HOLY WAR · Tab 4 · p3 (Claude)")
        self.assertNotEqual(a, b)
        self.assertEqual(generate_agent_group_title("ws", "agy", tab_id="w1:t1", pane_id="w1:p2"), "📁 ws · p2 (Agy)")


class TestSyncAgents(_CoordinatorCase):
    def setUp(self):
        super().setUp()
        self.coord.check_bridge_health = AsyncMock(return_value=True)
        self.coord.chat.get_groups = AsyncMock(return_value={"success": True, "groups": {}})
        self.coord.herdr.get_snapshot = AsyncMock(return_value={
            "workspaces": [{"workspace_id": "wV", "label": "HOLY WAR"}],
            "tabs": [{"tab_id": "wV:t4", "workspace_id": "wV", "number": 4}],
        })

    def agents(self, *panes):
        return [{"workspace_id": "wV", "tab_id": "wV:t4", "pane_id": p, "agent": "claude",
                 "cwd": "/tmp/holy", "agent_session": {"value": f"s-{p}"}} for p in panes]

    async def test_split_panes_get_distinct_groups(self):
        self.coord.herdr.list_agents = AsyncMock(return_value=self.agents("wV:p3", "wV:p4"))
        self.coord.chat.create_community_group = AsyncMock(side_effect=[
            {"group": {"id": "g3@g.us"}}, {"group": {"id": "g4@g.us"}},
        ])
        with self.history([]):
            await self.coord.sync_agents()
        names = sorted(e["group_name"] for e in self.coord.registry.data["agents"].values())
        self.assertEqual(names, ["📁 HOLY WAR · Tab 4 · p3 (Claude)", "📁 HOLY WAR · Tab 4 · p4 (Claude)"])

    async def test_failed_group_creation_backs_off(self):
        self.coord.herdr.list_agents = AsyncMock(return_value=self.agents("wV:p3"))
        self.coord.chat.create_community_group = AsyncMock(return_value={"error": "boom"})
        await self.coord.sync_agents()
        await self.coord.sync_agents()
        self.assertEqual(self.coord.chat.create_community_group.await_count, 1)

    async def test_no_group_created_without_snapshot(self):
        self.coord.herdr.list_agents = AsyncMock(return_value=self.agents("wV:p3"))
        self.coord.herdr.get_snapshot = AsyncMock(return_value={})
        self.coord.chat.create_community_group = AsyncMock()
        await self.coord.sync_agents()
        self.coord.chat.create_community_group.assert_not_called()


class TestBridgeClient(unittest.IsolatedAsyncioTestCase):
    async def test_http_error_is_unhealthy(self):
        c = WhatsAppClient("http://x")
        c._get_json = AsyncMock(return_value={"error": "HTTP 500: boom", "status": 500})
        self.assertFalse(await c.health_check())
        c._get_json = AsyncMock(return_value={"status": "disconnected"})
        self.assertFalse(await c.health_check())

    async def test_ambiguous_failure_is_not_retried(self):
        c = WhatsAppClient("http://x", min_send_interval=0)
        c._post_json = AsyncMock(return_value={"error": "timeout", "retryable": False})
        self.assertFalse(await c.send_message("g", "hi"))
        self.assertEqual(c._post_json.await_count, 1)

    async def test_unreachable_bridge_is_retried(self):
        c = WhatsAppClient("http://x", min_send_interval=0)
        c._post_json = AsyncMock(side_effect=[{"error": "refused", "retryable": True}, {"success": True}])
        with mock.patch("asyncio.sleep", AsyncMock()):
            self.assertTrue(await c.send_message("g", "hi"))

    async def test_webhook_falls_back_to_a_bridge_from_before_the_rename(self):
        c = WhatsAppClient("http://x")
        c._post_json = AsyncMock(side_effect=[{"error": "HTTP 404: no", "status": 404}, {"success": True}, {"success": True}])
        self.assertTrue(await c.register_webhook("http://127.0.0.1:3150/webhook"))
        self.assertTrue(await c.register_webhook("http://127.0.0.1:3150/webhook"))
        self.assertEqual([call.args[0] for call in c._post_json.await_args_list],
                         ["/shephrd/webhook", "/shepherd/webhook", "/shepherd/webhook"])


class TestChunking(unittest.TestCase):
    def test_split_on_fence_line_does_not_duplicate_fence(self):
        text = "a" * 30 + "\n```py\n" + "x=1\n" * 5 + "```\n" + "b" * 20
        chunks = chunk_markdown(text, max_chunk=36)
        self.assertTrue(all(len(c) <= 36 for c in chunks))
        self.assertNotIn("```py\n```py", "".join(chunks))

    def test_very_long_line_is_split(self):
        chunks = chunk_markdown("z" * 9000, max_chunk=3800)
        self.assertGreater(len(chunks), 2)
        self.assertTrue(all(len(c) <= 3800 for c in chunks))
        self.assertEqual("".join(chunks), "z" * 9000)


class TestRegistrySave(unittest.TestCase):
    def test_unchanged_data_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            reg = ShephrdRegistry(path)
            reg.save()
            first = os.stat(path).st_mtime_ns
            os.utime(path, ns=(first - 10**9, first - 10**9))
            reg.save()
            self.assertEqual(os.stat(path).st_mtime_ns, first - 10**9)
            reg.data["x"] = 1
            reg.save()
            self.assertNotEqual(os.stat(path).st_mtime_ns, first - 10**9)


if __name__ == "__main__":
    unittest.main()
