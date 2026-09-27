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

    def test_prune_stale_agents(self):
        import time
        reg = ShepherdRegistry(self.filepath)
        now = time.time()
        # Active agent
        reg.register_agent("agy:active:t1", {"status": "online", "last_active_at": now})
        # Recent offline agent (1 hour ago)
        reg.register_agent("agy:recent_off:t1", {"status": "offline", "last_active_at": now - 3600})
        # Old offline agent (100 hours ago)
        reg.register_agent("agy:old_off:t1", {"status": "offline", "last_active_at": now - (100 * 3600)})

        pruned = reg.prune_stale_agents(max_offline_hours=72)
        self.assertEqual(pruned, 1)

        reg2 = ShepherdRegistry(self.filepath)
        self.assertIn("agy:active:t1", reg2.data["agents"])
        self.assertIn("agy:recent_off:t1", reg2.data["agents"])
        self.assertNotIn("agy:old_off:t1", reg2.data["agents"])

    def test_get_by_group_jid_prioritizes_online_entry(self):
        reg = ShepherdRegistry(self.filepath)
        jid = "120363000000000010@g.us"
        reg.register_agent("agy:old_alias", {
            "group_jid": jid,
            "status": "offline",
            "active_pane_id": None,
            "group_name": "Test Group",
        })
        reg.register_agent("agy:live_session", {
            "group_jid": jid,
            "status": "online",
            "active_pane_id": "wH:p1",
            "group_name": "Test Group",
        })

        fp, matched = reg.get_by_group_jid(jid)
        self.assertEqual(fp, "agy:live_session")
        self.assertEqual(matched["status"], "online")
        self.assertEqual(matched["active_pane_id"], "wH:p1")

    def test_deduplicate_by_group_jid(self):
        reg = ShepherdRegistry(self.filepath)
        jid = "120363000000000009@g.us"
        reg.register_agent("agy:old1", {
            "group_jid": jid,
            "status": "offline",
            "active_pane_id": None,
            "group_name": "Test Group",
            "synced_msg_ids": ["msg1"],
        })
        reg.register_agent("agy:live", {
            "group_jid": jid,
            "status": "online",
            "active_pane_id": "wH:p1",
            "group_name": "Test Group",
            "synced_msg_ids": ["msg2"],
        })

        removed = reg.deduplicate_by_group_jid()
        self.assertEqual(removed, 1)

        reg2 = ShepherdRegistry(self.filepath)
        self.assertNotIn("agy:old1", reg2.data["agents"])
        self.assertIn("agy:live", reg2.data["agents"])
        self.assertIn("msg1", reg2.data["agents"]["agy:live"]["synced_msg_ids"])
        self.assertIn("msg2", reg2.data["agents"]["agy:live"]["synced_msg_ids"])


if __name__ == "__main__":
    unittest.main()
