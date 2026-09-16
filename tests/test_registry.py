import os
import tempfile
import unittest
from shepherd.registry import ShepherdRegistry


class TestRegistry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".json")
        self.tmp.close()
        self.filepath = self.tmp.name

    def tearDown(self):
        if os.path.exists(self.filepath):
            os.remove(self.filepath)

    def test_registry_register_and_atomic_save(self):
        reg = ShepherdRegistry(self.filepath)
        entry = {
            "group_jid": "120363000000000002@g.us",
            "group_name": "📁 test-ws (Agy)",
            "workspace": "test-ws",
            "agent_kind": "agy",
            "synced_msg_ids": ["id1", "id2"],
        }
        reg.register_agent("agy:test-ws:t1", entry)

        # Reload in a new instance
        reg2 = ShepherdRegistry(self.filepath)
        fetched = reg2.get_by_fingerprint("agy:test-ws:t1")
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["group_name"], "📁 test-ws (Agy)")
        self.assertEqual(fetched["synced_msg_ids"], ["id1", "id2"])

        fp, matched = reg2.get_by_group_jid("120363000000000002@g.us")
        self.assertEqual(fp, "agy:test-ws:t1")
        self.assertEqual(matched["workspace"], "test-ws")


if __name__ == "__main__":
    unittest.main()
