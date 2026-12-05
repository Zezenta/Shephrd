import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import onboard


class TestOnboard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_phone_normalization(self):
        self.assertEqual(onboard.normalize_phone("+593 99 123-4567"), "593991234567")
        self.assertEqual(onboard.normalize_phone("593991234567:4@s.whatsapp.net"), "593991234567")
        for bad in ("", "12345", "0991234567", "hola"):
            self.assertEqual(onboard.normalize_phone(bad), "")

    def test_update_env_keeps_the_rest_and_is_private(self):
        path = self.tmp / "x.env"
        path.write_text("# note\nA=1\nB=2\n")
        onboard.update_env(path, {"B": "3\nEVIL=1", "C": "x"})
        self.assertEqual(path.read_text(), "# note\nA=1\nB=3EVIL=1\nC=x\n")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_own_number_is_refused(self):
        with mock.patch.object(onboard, "paired_phone", return_value="593991234567"):
            with self.assertRaises(onboard.SetupError):
                onboard.pair("593991234567")

    def test_foreign_units_block_the_setup(self):
        (self.tmp / onboard.SHEPHRD_UNIT).write_text("[Unit]\n")
        (self.tmp / onboard.BRIDGE_UNIT).write_text(onboard.MARKER + "\n")
        with mock.patch.object(onboard, "UNIT_DIR", self.tmp), \
                mock.patch.object(onboard, "run_quiet", return_value=(0, "")):
            self.assertEqual(onboard.foreign_units(), [onboard.SHEPHRD_UNIT])

    def test_existing_community_is_never_taken_without_asking(self):
        groups = {"other@g.us": {"subject": "Shephrd", "isCommunity": True}}
        calls = []

        def call(sock, path, body=None, timeout=60):
            if path == "/groups":
                return {"success": True, "groups": groups}
            calls.append(body["subject"])
            return {"success": True, "community": {"id": "new@g.us"}}

        with mock.patch.object(onboard, "call", call), mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=["", "Shephrd VPS"]):
            self.assertEqual(onboard.ensure_community("Shephrd"), ("new@g.us", "Shephrd VPS"))
        self.assertEqual(calls, ["Shephrd VPS"])

    def test_community_with_lost_answer_is_found(self):
        lists = iter([{}, {"new@g.us": {"subject": "S", "isCommunity": True}}])

        def call(sock, path, body=None, timeout=60):
            return {"success": True, "groups": next(lists)} if path == "/groups" else {"error": "timed out"}

        with mock.patch.object(onboard, "call", call), mock.patch("builtins.print"), \
                mock.patch.object(onboard.time, "sleep"):
            self.assertEqual(onboard.ensure_community("S"), ("new@g.us", "S"))

    def test_shared_parent_folder_is_reported(self):
        (self.tmp / "open").mkdir()
        os.chmod(self.tmp / "open", 0o777)
        self.assertIn(str(self.tmp / "open"), onboard.unsafe_parents(self.tmp / "open" / "run"))
        os.chmod(self.tmp / "open", 0o755)
        self.assertNotIn(str(self.tmp / "open"), onboard.unsafe_parents(self.tmp / "open" / "run"))


if __name__ == "__main__":
    unittest.main()


class TestVoiceProviders(unittest.TestCase):
    def test_onboarding_offers_the_providers_shephrd_knows(self):
        import onboard
        from shephrd.transcription import NAMES
        self.assertEqual(onboard.VOICE_PROVIDERS, NAMES)


class TestChatPlatforms(unittest.TestCase):
    def test_telegram_and_discord_need_no_bridge(self):
        units = onboard.unit_texts("/usr/bin", "telegram")
        self.assertEqual(list(units), [onboard.SHEPHRD_UNIT])
        self.assertNotIn(onboard.BRIDGE_UNIT, units[onboard.SHEPHRD_UNIT])
        self.assertIn("Telegram", units[onboard.SHEPHRD_UNIT])
        whatsapp = onboard.unit_texts("/usr/bin", "whatsapp")
        self.assertIn(f"Wants={onboard.BRIDGE_UNIT}", whatsapp[onboard.SHEPHRD_UNIT])

    def test_telegram_group_is_found_by_a_shephrd_message(self):
        answers = {
            "getMe": [{"ok": True, "result": {"id": 9, "username": "my_bot"}}],
            "getUpdates": [
                {"ok": True, "result": [
                    {"update_id": 1, "message": {"text": "hola", "chat": {"id": -5}, "from": {"id": 1}}},
                    {"update_id": 2, "message": {"text": "/shephrd", "chat": {"id": -7, "is_forum": False},
                                                 "from": {"id": 42}}},
                ]},
                {"ok": True, "result": [
                    {"update_id": 3, "message": {"text": "/shephrd@my_bot", "chat": {"id": -100, "is_forum": True,
                                                 "title": "Agents"}, "from": {"id": 42, "first_name": "Me"}}},
                ]},
                {"ok": True, "result": []},
            ],
            "getChatMember": [{"ok": True, "result": {"status": "administrator", "can_manage_topics": True}}],
        }
        calls = []

        def fake(token, method, http_timeout=30, **params):
            calls.append((method, params))
            return (answers.get(method) or [{"ok": True, "result": True}]).pop(0)

        with mock.patch.object(onboard, "telegram", fake), \
                mock.patch.object(onboard, "run_quiet", return_value=(0, "")), \
                mock.patch("getpass.getpass", return_value="123:tok"), \
                mock.patch("builtins.print"):
            result = onboard.setup_telegram({})
        self.assertEqual(result, {
            "SHEPHRD_PLATFORM": "telegram", "SHEPHRD_TELEGRAM_BOT_TOKEN": "123:tok",
            "SHEPHRD_TELEGRAM_CHAT_ID": "-100", "SHEPHRD_TELEGRAM_USER_ID": "42",
        })
        # The /shephrd message is confirmed so Shephrd does not read it later
        self.assertEqual(calls[-1], ("getUpdates", {"offset": 4, "timeout": 0}))


class TestUninstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.units, self.config, self.data = self.home / "units", self.home / "config", self.home / "data"
        for folder in (self.units, self.config, self.data / "run", self.home / ".cache" / "shephrd" / "media"):
            folder.mkdir(parents=True)
        (self.units / onboard.SHEPHRD_UNIT).write_text(onboard.MARKER + "\n[Unit]\n")
        (self.units / onboard.BRIDGE_UNIT).write_text("[Unit]\n")  # someone else's
        for name in ("shephrd.env", "shephrd_webhook.token", "shephrd.log", "shephrd.log.1", "other.conf"):
            (self.config / name).write_text("x")
        self.patches = mock.patch.multiple(
            onboard, UNIT_DIR=self.units, CONFIG_DIR=self.config, ENV_FILE=self.config / "shephrd.env",
            BRIDGE_ENV_FILE=self.config / "shephrd-bridge.env", DATA_DIR=self.data, HOME=self.home,
            ROOT=self.home / "code")
        self.patches.start()
        self.addCleanup(self.patches.stop)

    def run_uninstall(self, *answers):
        calls = []
        with mock.patch.object(onboard, "run_quiet", lambda *c, **k: calls.append(c) or (1, "")), \
                mock.patch.object(onboard, "confirm", side_effect=list(answers)), \
                mock.patch("builtins.print"):
            onboard.uninstall()
        return calls

    def test_removes_only_its_own_service_and_asks_before_deleting_data(self):
        calls = self.run_uninstall(True, False)
        self.assertIn(("systemctl", "--user", "disable", "--now", onboard.SHEPHRD_UNIT), calls)
        self.assertFalse((self.units / onboard.SHEPHRD_UNIT).exists())
        self.assertTrue((self.units / onboard.BRIDGE_UNIT).exists())
        self.assertTrue((self.config / "shephrd.env").exists() and self.data.exists())

    def test_deletes_settings_and_data_when_confirmed(self):
        self.run_uninstall(True, True)
        self.assertEqual(sorted(p.name for p in self.config.iterdir()), ["other.conf"])
        self.assertFalse(self.data.exists())
        self.assertFalse((self.home / ".cache" / "shephrd").exists())


class TestRenameFromShepherd(unittest.TestCase):
    def test_old_install_moves_to_the_new_names(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            config, units = home / ".config" / "herdr", home / "units"
            old_data = home / ".local" / "share" / "shepherd"
            for folder in (config, units, old_data / "run"):
                folder.mkdir(parents=True)
            (config / "shepherd.env").write_text(
                "SHEPHERD_PLATFORM=whatsapp\nSHEPHERD_WEBHOOK_SOCKET=/h/.local/share/shepherd/run/shepherd.sock\n")
            (old_data / "registry.json").write_text("{}")
            (units / "shepherd.service").write_text(onboard.OLD_MARKER + "\n")
            (units / "shepherd-bridge.service").write_text("[Unit]\n")  # not ours
            calls = []
            with mock.patch.multiple(
                    onboard, HOME=home, CONFIG_DIR=config, UNIT_DIR=units, ENV_FILE=config / "shephrd.env",
                    BRIDGE_ENV_FILE=config / "shephrd-bridge.env", DATA_DIR=home / ".local" / "share" / "shephrd",
                    ROOT=home / "code"), \
                    mock.patch.object(onboard, "run_quiet", lambda *c, **k: calls.append(c) or (0, "")), \
                    mock.patch("builtins.print"):
                self.assertTrue(onboard.migrate_old_install())
                self.assertFalse(onboard.migrate_old_install())
            self.assertEqual((config / "shephrd.env").read_text(),
                             "SHEPHRD_PLATFORM=whatsapp\nSHEPHRD_WEBHOOK_SOCKET=/h/.local/share/shephrd/run/shephrd.sock\n")
            self.assertTrue((home / ".local" / "share" / "shephrd" / "registry.json").exists())
            self.assertFalse(old_data.exists() or (units / "shepherd.service").exists())
            self.assertTrue((units / "shepherd-bridge.service").exists())
            self.assertIn(("systemctl", "--user", "disable", "--now", "shepherd.service"), calls)
