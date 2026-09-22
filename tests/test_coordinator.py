import unittest
from shepherd.coordinator import ShepherdCoordinator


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
        self.assertEqual(ShepherdCoordinator.parse_command("run git status"), ("run", ["git", "status"]))

    def test_get_metrics(self):
        coordinator = ShepherdCoordinator()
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
        coordinator = ShepherdCoordinator()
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
        coordinator = ShepherdCoordinator()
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


if __name__ == "__main__":
    unittest.main()

