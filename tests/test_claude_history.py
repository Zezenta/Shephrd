import json
import os
import tempfile
import unittest
from unittest import mock

from shepherd.parsers import history


SESSION = "11111111-2222-3333-4444-555555555555"


def _user(uuid, content, **extra):
    return {"type": "user", "uuid": uuid, "isSidechain": False,
            "message": {"role": "user", "content": content}, **extra}


def _assistant(uuid, msg_id, block, stop_reason, model="claude-test"):
    return {"type": "assistant", "uuid": uuid, "isSidechain": False,
            "message": {"id": msg_id, "role": "assistant", "model": model,
                        "content": [block], "stop_reason": stop_reason}}


def _text(t):
    return {"type": "text", "text": t}


class TestClaudeHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        project = os.path.join(self.tmp.name, "-home-user-proj")
        os.makedirs(project)
        self.path = os.path.join(project, f"{SESSION}.jsonl")
        self.patch = mock.patch.object(history, "CLAUDE_PROJECTS_DIR", self.tmp.name)
        self.patch.start()
        history._claude_path_cache.clear()
        history._history_cache.clear()

    def tearDown(self):
        self.patch.stop()
        history._claude_path_cache.clear()
        self.tmp.cleanup()

    def write(self, entries):
        with open(self.path, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, separators=(",", ":")) + "\n")

    def test_turn_yields_prompt_and_final_answer_only(self):
        self.write([
            {"type": "permission-mode", "sessionId": SESSION},
            _user("u1", "fix the bug", origin={"kind": "human"}),
            _assistant("a1", "msg_1", {"type": "thinking", "thinking": ""}, "tool_use"),
            _assistant("a2", "msg_1", _text("Looking at the code."), "tool_use"),
            _assistant("a3", "msg_1", {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}, "tool_use"),
            _user("u2", [{"type": "tool_result", "tool_use_id": "t1", "content": "file"}]),
            _assistant("a4", "msg_2", _text("Fixed it."), "end_turn"),
        ])
        msgs = history.get_claude_history(SESSION)
        self.assertEqual([(m["role"], m["text"]) for m in msgs],
                         [("user", "fix the bug"), ("agent", "Fixed it.")])
        self.assertEqual(msgs[1]["id"], f"claude:{SESSION}:msg_2")

    def test_skips_meta_commands_summaries_synthetic_and_sidechains(self):
        self.write([
            _user("m1", "<local-command-caveat>x</local-command-caveat>", isMeta=True),
            _user("m2", "<command-name>/clear</command-name>"),
            _user("m3", "Summary of earlier work", isCompactSummary=True, isVisibleInTranscriptOnly=True),
            _user("m4", [_text("[Request interrupted by user for tool use]")]),
            _user("m5", "<task-notification>done</task-notification>", origin={"kind": "task-notification"}),
            _assistant("s1", "msg_s", _text("No response requested."), "stop_sequence", model="<synthetic>"),
            {**_user("side", "subagent prompt"), "isSidechain": True},
            _user("u1", [_text("what is this?"), {"type": "image", "source": {}}], origin={"kind": "human"}),
        ])
        msgs = history.get_claude_history(SESSION)
        self.assertEqual([(m["role"], m["text"]) for m in msgs], [("user", "what is this?")])

    def test_merges_text_blocks_of_one_message_and_applies_limit(self):
        self.write([
            _user("u1", "q1", origin={"kind": "human"}),
            _assistant("a1", "msg_1", _text("Part one."), "end_turn"),
            _assistant("a2", "msg_1", _text("Part two."), "end_turn"),
            _user("u2", "q2", origin={"kind": "human"}),
        ])
        msgs = history.get_claude_history(SESSION, limit=2)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["text"], "Part one.\n\nPart two.")
        self.assertEqual(msgs[0]["hash"], history.norm_hash("Part one.\n\nPart two."))
        self.assertEqual(msgs[1]["text"], "q2")

    def test_cached_result_refreshes_when_file_changes(self):
        self.write([_user("u1", "first", origin={"kind": "human"})])
        first = history.get_session_history("claude", SESSION, limit=10)
        self.assertEqual([m["text"] for m in first], ["first"])
        first[0]["text"] = "mutated by caller"
        self.assertEqual(history.get_session_history("claude", SESSION, limit=10)[0]["text"], "first")
        self.write([
            _user("u1", "first", origin={"kind": "human"}),
            _assistant("a1", "msg_1", _text("answer"), "end_turn"),
        ])
        self.assertEqual(len(history.get_session_history("claude", SESSION, limit=10)), 2)

    def test_missing_session_and_mtime(self):
        self.assertEqual(history.get_claude_history("does-not-exist"), [])
        self.assertEqual(history.get_agent_history_mtime("claude", "does-not-exist"), 0.0)
        self.write([_user("u1", "hi", origin={"kind": "human"})])
        self.assertGreater(history.get_agent_history_mtime("claude", SESSION), 0.0)


class TestFetchRecentHistoryClaude(unittest.IsolatedAsyncioTestCase):
    async def test_routes_claude_kind_to_claude_parser(self):
        m = mock.Mock(return_value=[{"id": "x"}])
        history._history_cache.clear()
        with mock.patch.dict(history._PARSERS, {"claude": m}):
            res = await history.fetch_recent_history(None, "claude", "sess", "p1", lambda s: s, limit=4)
        m.assert_called_once_with("sess", limit=4)
        self.assertEqual(res, [{"id": "x"}])


if __name__ == "__main__":
    unittest.main()
