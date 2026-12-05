import os
import unittest
from shephrd.utils import norm_hash, chunk_markdown, append_synced_ids


class TestUtils(unittest.TestCase):
    def test_norm_hash_consistency(self):
        text1 = "  Hello   world  \n"
        text2 = "Hello world"
        self.assertEqual(norm_hash(text1), norm_hash(text2))
        self.assertEqual(len(norm_hash(text1)), 16)

    def test_append_synced_ids_fifo_and_dedup(self):
        initial = ["id1", "id2", "id3"]
        result = append_synced_ids(initial, ["id2", "id4", "id5"], max_bound=10)
        self.assertEqual(result, ["id1", "id2", "id3", "id4", "id5"])

    def test_append_synced_ids_bounding(self):
        initial = [f"msg_{i}" for i in range(10)]
        result = append_synced_ids(initial, ["msg_10", "msg_11"], max_bound=5)
        # Should keep only the newest 5: msg_7, msg_8, msg_9, msg_10, msg_11
        self.assertEqual(result, ["msg_7", "msg_8", "msg_9", "msg_10", "msg_11"])

    def test_append_synced_ids_empty_and_none(self):
        self.assertEqual(append_synced_ids(None, ["a", None, "b"]), ["a", "b"])
        self.assertEqual(append_synced_ids([], []), [])

    def test_chunk_markdown_short(self):
        text = "Short message that fits easily"
        chunks = chunk_markdown(text, max_chunk=100)
        self.assertEqual(chunks, [text])

    def test_chunk_markdown_long_lines(self):
        lines = [f"Line {i}: Some detailed content for testing" for i in range(20)]
        text = "\n".join(lines)
        chunks = chunk_markdown(text, max_chunk=150)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 160)

    def test_chunk_markdown_code_fence_preservation(self):
        code = "```python\n" + "\n".join([f"print('line {i}')" for i in range(30)]) + "\n```"
        chunks = chunk_markdown(code, max_chunk=120)
        self.assertGreater(len(chunks), 1)
        # First chunk should end with ``` and second chunk should start with ```
        self.assertTrue(chunks[0].endswith("```"))
        self.assertTrue(chunks[1].startswith("```"))


if __name__ == "__main__":
    unittest.main()


class TestStateAndMedia(unittest.TestCase):
    def test_old_media_is_deleted_and_the_rest_kept(self):
        import tempfile
        import time
        from shephrd.utils import prune_old_files
        with tempfile.TemporaryDirectory() as d:
            old, new, sub = (os.path.join(d, n) for n in ("old.ogg", "new.jpg", "sub"))
            for path in (old, new):
                open(path, "w").close()
            os.mkdir(sub)
            past = time.time() - 8 * 86400
            os.utime(old, (past, past))
            os.utime(sub, (past, past))
            self.assertEqual(prune_old_files([d, os.path.join(d, "missing")], 7 * 86400), 1)
            self.assertEqual(sorted(os.listdir(d)), ["new.jpg", "sub"])

    def test_registry_moves_out_of_the_code_folder_once(self):
        import tempfile
        from unittest import mock
        import shephrd.config as config
        with tempfile.TemporaryDirectory() as d:
            legacy, new = os.path.join(d, "shephrd_registry.json"), os.path.join(d, "data", "registry.json")
            with open(legacy, "w") as f:
                f.write("{}")
            with mock.patch.multiple(config, LEGACY_REGISTRY_FILE=legacy, REGISTRY_FILE=new, DEFAULT_REGISTRY_FILE=new), \
                    mock.patch.dict(os.environ, {"SHEPHRD_REGISTRY_FILE": ""}):
                self.assertEqual(config.migrate_legacy_registry(), new)
                self.assertFalse(os.path.exists(legacy))
                self.assertEqual(oct(os.stat(new).st_mode & 0o777), "0o600")
                with open(legacy, "w") as f:
                    f.write("{}")
                self.assertIsNone(config.migrate_legacy_registry())  # the new one is never replaced


class TestOldNames(unittest.TestCase):
    def test_old_variables_and_paths_still_work(self):
        import tempfile
        from unittest import mock
        import shephrd.config as config
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"SHEPHERD_ALIAS_TEST": "1555", "SHEPHRD_ALIAS_TEST2": "telegram",
                                             "SHEPHERD_ALIAS_TEST2": "discord"}):
            config._alias_old_names()
            self.assertEqual(os.environ["SHEPHRD_ALIAS_TEST"], "1555")
            self.assertEqual(os.environ["SHEPHRD_ALIAS_TEST2"], "telegram")  # the new name wins
            new, old = os.path.join(d, "new"), os.path.join(d, "old")
            self.assertEqual(config._path("SHEPHRD_X_TEST", new, old), new)
            os.mkdir(old)
            self.assertEqual(config._path("SHEPHRD_X_TEST", new, old), old)
            os.mkdir(new)
            self.assertEqual(config._path("SHEPHRD_X_TEST", new, old), new)
