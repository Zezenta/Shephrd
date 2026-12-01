import os
import tempfile
import unittest
from unittest import mock

import shepherd.coordinator
from shepherd.coordinator import ShepherdCoordinator

OWNER = "593999999999"
_tmpdir = None
_sender_patch = None


def setUpModule():
    global _tmpdir, _sender_patch
    _tmpdir = tempfile.TemporaryDirectory()
    _sender_patch = mock.patch.object(shepherd.coordinator, "ALLOWED_SENDER_IDS", {OWNER})
    _sender_patch.start()


def tearDownModule():
    _sender_patch.stop()
    _tmpdir.cleanup()


def make_coordinator() -> ShepherdCoordinator:
    """Coordinator backed by a throwaway registry, never the live shepherd_registry.json."""
    fd, path = tempfile.mkstemp(suffix=".json", dir=_tmpdir.name)
    os.close(fd)
    os.remove(path)
    return ShepherdCoordinator(registry_file=path)


class TestCoordinatorCommands(unittest.TestCase):
    def test_parse_command_slash(self):
        cmd, args = ShepherdCoordinator.parse_command("/stop")
        self.assertEqual(cmd, "stop")
        self.assertEqual(args, [])

        cmd, args = ShepherdCoordinator.parse_command("/history 10")
        self.assertEqual(cmd, "history")
        self.assertEqual(args, ["10"])

    def test_parse_command_dash_and_exclamation(self):
        cmd, args = ShepherdCoordinator.parse_command("-quit")
        self.assertEqual(cmd, "quit")
        self.assertEqual(args, [])

        cmd, args = ShepherdCoordinator.parse_command("!clear")
        self.assertEqual(cmd, "clear")
        self.assertEqual(args, [])

    def test_parse_command_bare_words(self):
        self.assertEqual(ShepherdCoordinator.parse_command("status"), ("status", []))
        self.assertEqual(ShepherdCoordinator.parse_command("ping"), ("ping", []))
        self.assertEqual(ShepherdCoordinator.parse_command("help"), ("help", []))
        self.assertEqual(ShepherdCoordinator.parse_command("clear"), ("clear", []))
        self.assertEqual(ShepherdCoordinator.parse_command("stop"), ("stop", []))

    def test_parse_command_developer_tools(self):
        self.assertEqual(ShepherdCoordinator.parse_command("/git"), ("git", []))
        self.assertEqual(ShepherdCoordinator.parse_command("/diff"), ("diff", []))
        self.assertEqual(ShepherdCoordinator.parse_command("-read README.md"), ("read", ["README.md"]))
        self.assertEqual(ShepherdCoordinator.parse_command("!cat shepherd/config.py"), ("cat", ["shepherd/config.py"]))
        self.assertEqual(ShepherdCoordinator.parse_command("cwd"), ("cwd", []))
        self.assertEqual(ShepherdCoordinator.parse_command("/prune 48"), ("prune", ["48"]))
        self.assertEqual(ShepherdCoordinator.parse_command("metrics"), ("metrics", []))
        self.assertEqual(ShepherdCoordinator.parse_command("/logs 50"), ("logs", ["50"]))
        self.assertEqual(ShepherdCoordinator.parse_command("log"), ("log", []))
        self.assertEqual(ShepherdCoordinator.parse_command("/mute"), ("mute", []))
        self.assertEqual(ShepherdCoordinator.parse_command("!unmute"), ("unmute", []))
        self.assertEqual(ShepherdCoordinator.parse_command("/mode compact"), ("mode", ["compact"]))
        self.assertEqual(ShepherdCoordinator.parse_command("-mode full"), ("mode", ["full"]))
        self.assertEqual(ShepherdCoordinator.parse_command("/sh pytest"), ("sh", ["pytest"]))
        self.assertEqual(ShepherdCoordinator.parse_command("/run git status"), ("run", ["git", "status"]))

    def test_get_metrics(self):
        coordinator = make_coordinator()
        m = coordinator.get_metrics()
        self.assertEqual(m["status"], "healthy")
        self.assertIn("uptime_seconds", m)
        self.assertIn("online_agents", m)
        self.assertIn("commands_executed", m)
        self.assertIn("bridge_connected", m)

    def test_parse_command_not_command(self):
        self.assertIsNone(ShepherdCoordinator.parse_command("Can you fix this bug?"))
        self.assertIsNone(ShepherdCoordinator.parse_command("Please run pytest on tests"))
        self.assertIsNone(ShepherdCoordinator.parse_command(""))


class TestCoordinatorRoutingSafeguards(unittest.IsolatedAsyncioTestCase):
    async def test_offline_agent_routing_rejection(self):
        coordinator = make_coordinator()
        # Mock registry get_by_group_jid
        coordinator.registry.get_by_group_jid = lambda jid: (
            "fp1",
            {
                "group_jid": jid,
                "group_name": "Test Group",
                "status": "offline",
                "active_pane_id": None,
                "agent_kind": "codex",
            },
        )
        sent_messages = []
        async def mock_send(jid, text):
            sent_messages.append((jid, text))
            return True
        coordinator.whatsapp.send_message = mock_send

        handled = await coordinator.handle_whatsapp_message({
            "chatId": "120363000000000001@g.us",
            "body": "Hello agent",
            "senderId": "593999999999@s.whatsapp.net",
            "fromMe": False,
        })
        self.assertTrue(handled)
        self.assertEqual(len(sent_messages), 1)
        self.assertIn("currently offline", sent_messages[0][1])

    async def test_mismatched_live_agent_routing_rejection(self):
        coordinator = make_coordinator()
        coordinator.registry.get_by_group_jid = lambda jid: (
            "fp_codex",
            {
                "group_jid": jid,
                "group_name": "Codex Group",
                "status": "online",
                "active_pane_id": "w5:p1",
                "agent_kind": "codex",
            },
        )
        # Herdr list_agents returns agy in that pane
        async def mock_list_agents():
            return [{"pane_id": "w5:p1", "agent": "agy"}]
        coordinator.herdr.list_agents = mock_list_agents

        sent_messages = []
        async def mock_send(jid, text):
            sent_messages.append((jid, text))
            return True
        coordinator.whatsapp.send_message = mock_send

        handled = await coordinator.handle_whatsapp_message({
            "chatId": "120363000000000001@g.us",
            "body": "Hello codex",
            "senderId": "593999999999@s.whatsapp.net",
            "fromMe": False,
        })
        self.assertTrue(handled)
        self.assertEqual(len(sent_messages), 1)
        self.assertIn("no longer active", sent_messages[0][1])
        self.assertIn("currently running: *agy*", sent_messages[0][1])


class TestCoordinatorHistorySync(unittest.IsolatedAsyncioTestCase):
    async def test_sync_missing_history_dedup_safeguards(self):
        coordinator = make_coordinator()
        entry = {
            "group_jid": "120363000000000004@g.us",
            "group_name": "Test Group",
            "agent_kind": "agy",
            "session_id": "test_session",
            "active_pane_id": "w1:p1",
            "last_sent_response": "Already sent response",
            "last_dispatched_prompt": "Already dispatched prompt",
            "wa_prompts": ["Previous WA prompt"],
            "synced_msg_ids": [],
        }

        async def mock_history(herdr, kind, sess, pane, extract_fn, limit=10):
            return [
                {
                    "id": "agy:test_session:step_1",
                    "role": "user",
                    "text": "Already dispatched prompt",
                    "hash": "hash_u1",
                },
                {
                    "id": "agy:test_session:step_2",
                    "role": "agent",
                    "text": "Already sent response",
                    "hash": "hash_a1",
                },
                {
                    "id": "agy:test_session:step_3",
                    "role": "user",
                    "text": "Previous WA prompt",
                    "hash": "hash_u2",
                },
                {
                    "id": "agy:test_session:step_4",
                    "role": "agent",
                    "text": "Brand new response to be sent once",
                    "hash": "hash_a2",
                },
            ]

        import shepherd.coordinator
        orig_fetch = shepherd.coordinator.fetch_recent_history
        shepherd.coordinator.fetch_recent_history = mock_history

        sent_messages = []
        async def mock_send_chunks(jid, chunks, delay=0.4):
            sent_messages.extend(chunks)
            return True
        coordinator.whatsapp.send_message_chunks = mock_send_chunks
        coordinator.registry.save = lambda: None

        try:
            sent_count = await coordinator.sync_missing_history(entry)
            self.assertEqual(sent_count, 1)
            self.assertEqual(len(sent_messages), 1)
            self.assertEqual(sent_messages[0], "Brand new response to be sent once")
            self.assertEqual(entry["last_sent_response"], "Brand new response to be sent once")

            self.assertIn("agy:test_session:step_1", entry["synced_msg_ids"])
            self.assertIn("agy:test_session:step_2", entry["synced_msg_ids"])
            self.assertIn("agy:test_session:step_3", entry["synced_msg_ids"])
            self.assertIn("agy:test_session:step_4", entry["synced_msg_ids"])

            sent_count2 = await coordinator.sync_missing_history(entry)
            self.assertEqual(sent_count2, 0)
            self.assertEqual(len(sent_messages), 1)
        finally:
            shepherd.coordinator.fetch_recent_history = orig_fetch


class TestCoordinatorMultiAgentAndTabs(unittest.IsolatedAsyncioTestCase):
    def test_generate_agent_group_title(self):
        coord = make_coordinator()
        # Single tab (t1) -> Clean standard name
        t1 = coord.generate_agent_group_title("demo-app", "agy", tab_id="wK:t1", multi_tab=False)
        self.assertEqual(t1, "📁 demo-app (Agy)")

        # Tab 2 in multi-tab workspace -> Suffix added
        t2 = coord.generate_agent_group_title("demo-app", "agy", tab_id="wK:t2", multi_tab=True)
        self.assertEqual(t2, "📁 demo-app · Tab 2 (Agy)")

        # Custom tab label in multi-tab workspace
        t3 = coord.generate_agent_group_title(
            "data-pipeline",
            "agy",
            tab_id="w2:t8",
            tab_info={"number": 8, "label": "analyze"},
            multi_tab=True,
        )
        self.assertEqual(t3, "📁 data-pipeline · analyze (Agy)")

        # Generic numeric label ('3') -> Uses Tab 9
        t4 = coord.generate_agent_group_title(
            "data-pipeline",
            "agy",
            tab_id="w2:t9",
            tab_info={"number": 9, "label": "3"},
            multi_tab=True,
        )
        self.assertEqual(t4, "📁 data-pipeline · Tab 9 (Agy)")

        # Title length capped
        long_name = "a" * 100
        t_long = coord.generate_agent_group_title(long_name, "agy", tab_id="w1:t1")
        self.assertLessEqual(len(t_long), 85)

    def test_find_existing_agent_entry_prevents_tab_hijacking(self):
        coord = make_coordinator()
        coord.registry.data = {
            "agents": {
                "agy:session_tab1": {
                    "fingerprint": "agy:session_tab1",
                    "group_jid": "120363000000000005@g.us",
                    "group_name": "📁 demo-app (Agy)",
                    "workspace": "demo-app",
                    "workspace_id": "wK",
                    "cwd": "/home/user/Desktop/Coding/demo-app",
                    "tab_id": "wK:t1",
                    "active_pane_id": "wK:p1",
                    "agent_kind": "agy",
                    "session_id": "session_tab1",
                    "status": "online",
                }
            }
        }

        # Tab 2 comes in with a different session and different tab/pane
        agent2 = {
            "workspace_id": "wK",
            "tab_id": "wK:t2",
            "pane_id": "wK:p2",
            "agent": "agy",
            "cwd": "/home/user/Desktop/Coding/demo-app",
            "agent_session": {"value": "session_tab2"},
        }
        ws2 = {"workspace_id": "wK", "label": "demo-app"}
        fp2 = "agy:session_tab2"
        live_panes = {"wK:p1", "wK:p2"}

        matched_fp, matched_entry = coord.find_existing_agent_entry(
            agent_dict=agent2,
            ws_dict=ws2,
            fp=fp2,
            expected_title="📁 demo-app · Tab 2 (Agy)",
            live_pane_ids=live_panes,
        )
        # MUST NOT match Tab 1!
        self.assertIsNone(matched_fp)
        self.assertIsNone(matched_entry)

    def test_find_existing_agent_entry_reconnects_same_tab(self):
        coord = make_coordinator()
        coord.registry.data = {
            "agents": {
                "agy:old_session_tab2": {
                    "fingerprint": "agy:old_session_tab2",
                    "group_jid": "120363000000000006@g.us",
                    "group_name": "📁 demo-app · Tab 2 (Agy)",
                    "workspace": "demo-app",
                    "workspace_id": "wK",
                    "cwd": "/home/user/Desktop/Coding/demo-app",
                    "tab_id": "wK:t2",
                    "active_pane_id": "wK:p2",
                    "agent_kind": "agy",
                    "session_id": "old_session_tab2",
                    "status": "online",
                }
            }
        }

        # Agent in Tab 2 restarts and gets new session ID "new_session_tab2"
        agent2_restarted = {
            "workspace_id": "wK",
            "tab_id": "wK:t2",
            "pane_id": "wK:p2",
            "agent": "agy",
            "cwd": "/home/user/Desktop/Coding/demo-app",
            "agent_session": {"value": "new_session_tab2"},
        }
        ws2 = {"workspace_id": "wK", "label": "demo-app"}
        fp2_new = "agy:new_session_tab2"
        live_panes = {"wK:p2"}

        matched_fp, matched_entry = coord.find_existing_agent_entry(
            agent_dict=agent2_restarted,
            ws_dict=ws2,
            fp=fp2_new,
            expected_title="📁 demo-app · Tab 2 (Agy)",
            live_pane_ids=live_panes,
        )
        self.assertEqual(matched_fp, "agy:old_session_tab2")
        self.assertEqual(matched_entry["group_name"], "📁 demo-app · Tab 2 (Agy)")

    async def test_sync_agents_provisions_separate_groups_for_same_workspace(self):
        coord = make_coordinator()
        coord.registry.data = {"agents": {}}
        coord.registry.save = lambda: None
        async def mock_check_bridge():
            return True
        coord.check_bridge_health = mock_check_bridge

        # Two agents in the same workspace 'wK'
        mock_agents = [
            {
                "workspace_id": "wK",
                "tab_id": "wK:t1",
                "pane_id": "wK:p1",
                "agent": "agy",
                "cwd": "/home/user/Desktop/Coding/demo-app",
                "agent_session": {"value": "sess_1"},
            },
            {
                "workspace_id": "wK",
                "tab_id": "wK:t2",
                "pane_id": "wK:p2",
                "agent": "agy",
                "cwd": "/home/user/Desktop/Coding/demo-app",
                "agent_session": {"value": "sess_2"},
            },
        ]
        mock_snapshot = {
            "workspaces": [{"workspace_id": "wK", "label": "demo-app"}],
            "tabs": [
                {"tab_id": "wK:t1", "workspace_id": "wK", "number": 1, "label": "1"},
                {"tab_id": "wK:t2", "workspace_id": "wK", "number": 2, "label": "2"},
            ],
        }

        async def mock_list_agents():
            return mock_agents

        async def mock_get_snapshot():
            return mock_snapshot

        coord.herdr.list_agents = mock_list_agents
        coord.herdr.get_snapshot = mock_get_snapshot

        created_groups = []
        async def mock_create_group(subject, participants, community_jid):
            jid = f"group_{len(created_groups) + 1}@g.us"
            created_groups.append({"subject": subject, "jid": jid})
            return {"group": {"id": jid}}

        async def mock_get_groups():
            return {"success": True, "groups": {}}

        async def mock_send(jid, text):
            return True

        coord.whatsapp.create_community_group = mock_create_group
        coord.whatsapp.get_groups = mock_get_groups
        coord.whatsapp.send_message = mock_send
        async def mock_sync_missing(entry, limit=10):
            return 0
        coord.sync_missing_history = mock_sync_missing

        await coord.sync_agents()

        # Both agents must be registered with distinct fingerprints
        registered = coord.registry.data["agents"]
        self.assertEqual(len(registered), 2)
        self.assertIn("agy:sess_1", registered)
        self.assertIn("agy:sess_2", registered)

        # Distinct WhatsApp groups
        self.assertNotEqual(registered["agy:sess_1"]["group_jid"], registered["agy:sess_2"]["group_jid"])
        self.assertEqual(registered["agy:sess_1"]["group_name"], "📁 demo-app (Agy)")
        self.assertEqual(registered["agy:sess_2"]["group_name"], "📁 demo-app · Tab 2 (Agy)")

    async def test_claimed_whatsapp_group_is_not_reused(self):
        coord = make_coordinator()
        coord.registry.data = {
            "agents": {
                "agy:existing": {
                    "group_jid": "claimed_group@g.us",
                    "group_name": "📁 workspace (Agy)",
                }
            }
        }
        coord.registry.save = lambda: None
        async def mock_check_bridge():
            return True
        coord.check_bridge_health = mock_check_bridge

        mock_agents = [
            {
                "workspace_id": "w1",
                "tab_id": "w1:t2",
                "pane_id": "w1:p2",
                "agent": "agy",
                "cwd": "/home/user/Desktop/Coding/workspace",
                "agent_session": {"value": "sess_new"},
            }
        ]
        mock_snapshot = {
            "workspaces": [{"workspace_id": "w1", "label": "workspace"}],
            "tabs": [{"tab_id": "w1:t2", "workspace_id": "w1", "number": 2, "label": "2"}],
        }

        async def mock_list_agents():
            return mock_agents
        async def mock_get_snapshot():
            return mock_snapshot
        coord.herdr.list_agents = mock_list_agents
        coord.herdr.get_snapshot = mock_get_snapshot

        # Bridge reports that claimed_group@g.us exists on WhatsApp
        async def mock_get_groups():
            return {
                "success": True,
                "groups": {
                    "claimed_group@g.us": {
                        "subject": "📁 workspace · Tab 2 (Agy)",
                        "linkedParent": shepherd.coordinator.COMMUNITY_JID,
                    }
                }
            }
        created = []
        async def mock_create_group(subject, participants, community_jid):
            jid = "new_group_created@g.us"
            created.append(jid)
            return {"group": {"id": jid}}

        async def mock_send(jid, text):
            return True

        coord.whatsapp.get_groups = mock_get_groups
        coord.whatsapp.create_community_group = mock_create_group
        coord.whatsapp.send_message = mock_send
        async def mock_sync_missing(entry, limit=10):
            return 0
        coord.sync_missing_history = mock_sync_missing

        await coord.sync_agents()

        # Because claimed_group@g.us was already in registry, it MUST NOT be reused!
        self.assertEqual(len(created), 1)
        self.assertEqual(coord.registry.data["agents"]["agy:sess_new"]["group_jid"], "new_group_created@g.us")


if __name__ == "__main__":
    unittest.main()

