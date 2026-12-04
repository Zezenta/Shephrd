"""OpenCode and Pi transcripts, and agents without a readable log."""

import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from shepherd.coordinator import generate_agent_group_title
from shepherd.parsers import history
from shepherd.parsers.history import fetch_recent_history, get_opencode_history, get_pi_history, has_transcript
from tests.helpers import patch_coordinator


class _Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        history._history_cache.clear()


class TestOpenCode(_Tmp):
    def db(self) -> sqlite3.Connection:
        os.makedirs(os.path.join(self.tmp, "opencode"))
        p = mock.patch.dict(os.environ, {"XDG_DATA_HOME": self.tmp})
        p.start()
        self.addCleanup(p.stop)
        db = sqlite3.connect(history.opencode_db_path())
        db.executescript("""
            CREATE TABLE message (id TEXT, session_id TEXT, time_created INT, data TEXT);
            CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INT, data TEXT);
        """)
        return db

    def test_v2_storage(self):
        db = self.db()
        db.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, seq INT, data TEXT)")
        rows = [
            ("u1", "user", {"text": "hola"}),
            ("a1", "assistant", {"finish": "tool-calls", "content": [{"type": "text", "text": "Voy a mirar"}]}),
            ("a2", "assistant", {"finish": "stop", "content": [
                {"type": "reasoning", "text": "pienso"}, {"type": "text", "text": "**Listo**"}]}),
            ("i1", "idle", {"outcome": "succeeded"}),
        ]
        for seq, (mid, kind, data) in enumerate(rows):
            db.execute("INSERT INTO session_message VALUES (?, 's', ?, ?, ?)", (mid, kind, seq, json.dumps(data)))
        db.commit()
        self.assertEqual([(m["role"], m["text"]) for m in get_opencode_history("s")],
                         [("user", "hola"), ("agent", "**Listo**")])
        self.assertEqual([m["text"] for m in get_opencode_history("s", limit=1)], ["**Listo**"])
        self.assertEqual(get_opencode_history("other"), [])

    def test_v2_storage_with_parts(self):
        db = self.db()
        db.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, seq INT, data TEXT)")
        db.execute("CREATE TABLE session_part (message_id TEXT, session_id TEXT, ordinal INT, type TEXT, data TEXT)")
        db.execute("INSERT INTO session_message VALUES ('u', 's', 'user', 1, ?)", (json.dumps({"text": "hola"}),))
        db.execute("INSERT INTO session_message VALUES ('a', 's', 'assistant', 2, ?)",
                   (json.dumps({"finish": "stop", "content": []}),))
        for i, (kind, text) in enumerate([("reasoning", "pienso"), ("text", "## Frutas"), ("text", "- Manzana")]):
            db.execute("INSERT INTO session_part VALUES ('a', 's', ?, ?, ?)", (i, kind, json.dumps({"type": kind, "text": text})))
        db.commit()
        self.assertEqual([m["text"] for m in get_opencode_history("s")], ["hola", "## Frutas\n\n- Manzana"])

    def test_legacy_storage(self):
        db = self.db()
        msgs = [("m1", {"role": "user"}), ("m2", {"role": "assistant", "finish": "tool-calls"}),
                ("m3", {"role": "assistant", "finish": "stop"})]
        for t, (mid, data) in enumerate(msgs):
            db.execute("INSERT INTO message VALUES (?, 's', ?, ?)", (mid, t, json.dumps(data)))
        parts = [("m1", {"type": "text", "text": "hola"}), ("m2", {"type": "text", "text": "miro"}),
                 ("m3", {"type": "reasoning", "text": "pienso"}), ("m3", {"type": "text", "text": "Hecho"})]
        for t, (mid, data) in enumerate(parts):
            db.execute("INSERT INTO part VALUES (?, ?, 's', ?, ?)", (f"p{t}", mid, t, json.dumps(data)))
        db.commit()
        self.assertEqual([(m["role"], m["text"]) for m in get_opencode_history("s")],
                         [("user", "hola"), ("agent", "Hecho")])

    def test_missing_database(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": self.tmp}):
            self.assertEqual(get_opencode_history("s"), [])


class TestPi(_Tmp):
    def test_session_file(self):
        path = os.path.join(self.tmp, "2026-12-04T11-18-15-009Z_abc.jsonl")
        entries = [
            {"type": "session", "version": 3, "id": "abc"},
            {"type": "message", "id": "1", "message": {"role": "system", "content": ""}},
            {"type": "message", "id": "2", "message": {"role": "user", "content": "hola"}},
            {"type": "message", "id": "3", "message": {"role": "assistant", "stopReason": "toolUse",
                                                       "content": [{"type": "text", "text": "Miro"}]}},
            {"type": "message", "id": "4", "message": {"role": "toolResult", "content": [{"type": "text", "text": "x"}]}},
            {"type": "message", "id": "5", "message": {"role": "assistant", "stopReason": "stop",
                                                       "content": [{"type": "thinking", "thinking": "hm"},
                                                                   {"type": "text", "text": "Hecho"}]}},
        ]
        with open(path, "w") as f:
            f.write("\n".join(json.dumps(e) for e in entries))
        self.assertEqual([(m["role"], m["text"], m["id"]) for m in get_pi_history(path)],
                         [("user", "hola", "pi:abc:2"), ("agent", "Hecho", "pi:abc:5")])
        with mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": self.tmp}):
            os.makedirs(os.path.join(self.tmp, "sessions", "--proj--"))
            os.rename(path, os.path.join(self.tmp, "sessions", "--proj--", os.path.basename(path)))
            self.assertEqual(len(get_pi_history("abc")), 2)
        self.assertEqual(get_pi_history(os.path.join(self.tmp, "none.jsonl")), [])


class TestAgentsWithoutLog(unittest.IsolatedAsyncioTestCase):
    async def test_screen_is_read_even_with_a_session(self):
        herdr = mock.Mock()
        herdr.read_agent = mock.AsyncMock(return_value="screen")
        msgs = await fetch_recent_history(herdr, "copilot", "sess-1", "w1:p1", lambda out: "respuesta")
        self.assertEqual([(m["role"], m["text"]) for m in msgs], [("agent", "respuesta")])
        self.assertFalse(has_transcript("copilot", "sess-1"))
        self.assertTrue(has_transcript("opencode", "ses_x"))
        self.assertFalse(has_transcript("opencode", None))


class TestScreenAgentTurn(unittest.IsolatedAsyncioTestCase):
    """An agent without a readable log: its answer is read from the screen when the turn ends."""

    async def asyncSetUp(self):
        from tests.test_reliability import _Case
        self.case = _Case()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.coord, self.entry = self.case.coord, self.case.entry
        self.entry.update(agent_kind="copilot", session_id="x")
        self.screen = "What's new in 2.4.4\nSplash"
        self.coord.herdr.read_agent = mock.AsyncMock(side_effect=lambda *a, **k: self.screen)
        self.coord.herdr.read_screen = mock.AsyncMock(return_value="")

    async def poll(self, status):
        self.coord.herdr.list_agents = mock.AsyncMock(return_value=[{
            "pane_id": "w1:p1", "agent": "copilot", "agent_status": status, "agent_session": {"value": "x"},
        }])
        await self.coord.poll_agent_terminal_changes()

    async def test_splash_is_never_sent_and_the_answer_is_sent_once(self):
        await self.poll("idle")
        await self.poll("idle")
        self.assertEqual(self.case.sent, [])
        await self.poll("working")
        self.screen = "> arregla el test\n\nListo, el test pasa."
        with patch_coordinator("extract_latest_response", lambda out: out.split("\n\n")[-1]), \
                patch_coordinator("is_terminal_still_working", lambda out: False):
            await self.poll("idle")
            await self.poll("idle")
        self.assertEqual(self.case.sent, ["Listo, el test pasa."])

    async def test_turn_between_two_checks_is_noticed(self):
        await self.poll("idle")
        self.screen = opencode_screen(("Di hola", "hola"))
        self.coord._last_screens["w1:p1"] = self.screen
        self.screen = opencode_screen(("Di hola", "hola"), ("Escrito en la PC", "listo"))
        self.coord.herdr.list_agents = mock.AsyncMock(return_value=[{
            "pane_id": "w1:p1", "agent": "copilot", "agent_status": "idle", "agent_session": {"value": "x"},
            "state_change_seq": 7,
        }])
        await self.coord.poll_agent_terminal_changes()
        self.assertEqual(self.case.sent, ["listo"])


OPENCODE_FOOTER = """
  ┃
  ┃
  ┃  Build · DeepSeek V4.1 Flash Free OpenCode
  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
  /tmp/proj                                         10.8K (5%)  ctrl+p commands"""


def opencode_screen(*turns):
    body = "".join(
        f"\n  ┃\n  ┃  {prompt}\n  ┃\n\n     + 1 thought\n\n     {answer}\n\n"
        f"     Build · DeepSeek V4.1 Flash Free · 1.3s · 135.9 tok/s\n"
        for prompt, answer in turns
    )
    return body + OPENCODE_FOOTER


class TestScreenAnswer(unittest.TestCase):
    def test_answer_after_the_prompt_without_the_interface(self):
        from shepherd.parsers.terminal import extract_screen_answer
        screen = opencode_screen(("Di hola", "hola"), ("Dos frutas", "Frutas\n\n     - Manzana\n     - Plátano"))
        self.assertEqual(extract_screen_answer(screen, prompt="Dos frutas"), "Frutas\n\n- Manzana\n- Plátano")
        self.assertEqual(extract_screen_answer(screen, prompt="Di hola"), "hola")

    def test_answer_after_the_previous_screen(self):
        from shepherd.parsers.terminal import extract_screen_answer
        before = opencode_screen(("Di hola", "hola"))
        after = opencode_screen(("Di hola", "hola"), ("Escrito en la PC", "listo"))
        self.assertEqual(extract_screen_answer(after, before=before), "listo")
        self.assertEqual(extract_screen_answer(before, before=before), "")


class TestGroupNames(unittest.TestCase):
    def test_agent_labels(self):
        for kind, label in (("opencode", "OpenCode"), ("pi", "Pi"), ("claude", "Claude"), ("agy", "Agy"),
                            ("gemini", "Gemini"), ("qodercli", "Qoder")):
            self.assertEqual(generate_agent_group_title("proj", kind), f"📁 proj ({label})")


if __name__ == "__main__":
    unittest.main()
