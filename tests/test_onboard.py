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
        (self.tmp / onboard.SHEPHERD_UNIT).write_text("[Unit]\n")
        (self.tmp / onboard.BRIDGE_UNIT).write_text(onboard.MARKER + "\n")
        with mock.patch.object(onboard, "UNIT_DIR", self.tmp), \
                mock.patch.object(onboard, "run_quiet", return_value=(0, "")):
            self.assertEqual(onboard.foreign_units(), [onboard.SHEPHERD_UNIT])

    def test_existing_community_is_never_taken_without_asking(self):
        groups = {"other@g.us": {"subject": "Shepherd", "isCommunity": True}}
        calls = []

        def call(sock, path, body=None, timeout=60):
            if path == "/groups":
                return {"success": True, "groups": groups}
            calls.append(body["subject"])
            return {"success": True, "community": {"id": "new@g.us"}}

        with mock.patch.object(onboard, "call", call), mock.patch("builtins.print"), \
                mock.patch("builtins.input", side_effect=["", "Shepherd VPS"]):
            self.assertEqual(onboard.ensure_community("Shepherd"), ("new@g.us", "Shepherd VPS"))
        self.assertEqual(calls, ["Shepherd VPS"])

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
    def test_onboarding_offers_the_providers_shepherd_knows(self):
        import onboard
        from shepherd.transcription import NAMES
        self.assertEqual(onboard.VOICE_PROVIDERS, NAMES)
