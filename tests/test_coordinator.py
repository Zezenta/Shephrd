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


if __name__ == "__main__":
    unittest.main()
