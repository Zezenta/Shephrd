"""Tests for agent dialogs (permissions, questions, plans) shown and answered from WhatsApp.

The fixtures are real Claude Code 2.1 screens captured with `herdr agent read --source visible`.
"""

import json
import os
import tempfile
import unittest
from unittest import mock
from unittest.mock import AsyncMock

import shephrd.coordinator
from shephrd.dialogs import (
    Answer,
    describe_tool_use,
    format_dialog,
    parse_answer,
    parse_dialog,
    plan_answer_keys,
)
from shephrd.parsers import history
from tests.test_reliability import _Case
from tests.helpers import patch_coordinator

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "claude_dialogs")


def fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, f"{name}.txt"), encoding="utf-8") as f:
        return f.read()


def dialog(name: str):
    d = parse_dialog(fixture(name))
    assert d is not None, name
    return d


class TestParseDialog(unittest.TestCase):
    def test_permission_bash(self):
        d = dialog("perm_bash")
        self.assertEqual(d.kind, "permission")
        self.assertEqual([o.label for o in d.options][::3], ["Yes", "No"])
        self.assertEqual(len(d.options), 4)
        self.assertEqual(d.cursor, 1)
        self.assertTrue(d.amend_with_tab)
        self.assertIn("touch prueba_bash.txt", d.body)
        self.assertTrue(d.body.endswith("Do you want to proceed?"))
        self.assertNotIn("Tip:", d.body)

    def test_permission_edit_and_create(self):
        for name in ("perm_edit", "perm_create"):
            d = dialog(name)
            self.assertEqual(d.kind, "permission")
            self.assertEqual([o.number for o in d.options], [1, 2, 3])
            self.assertEqual(d.options[2].label, "No")

    def test_permission_while_typing_instructions(self):
        d = dialog("perm_edit_amend")
        self.assertEqual(d.kind, "permission")
        self.assertEqual(d.cursor, 3)
        self.assertTrue(d.options[2].takes_text)

    def test_single_question(self):
        d = dialog("ask_single")
        self.assertEqual(d.kind, "question")
        self.assertFalse(d.multi_select)
        self.assertEqual([o.label for o in d.options], ["Python", "Rust", "Go", "Type something.", "Chat about this"])
        self.assertEqual(d.options[0].description, "Sintaxis sencilla y amplio ecosistema para scripting, datos e IA.")
        self.assertEqual(d.body, "¿Qué lenguaje prefieres?")
        self.assertEqual(d.tabs, ["Lenguaje"])
        self.assertEqual(d.text_option().number, 4)

    def test_multi_select_with_tabs(self):
        d = dialog("ask_multi_q1")
        self.assertTrue(d.multi_select)
        self.assertEqual(d.tabs, ["Features", "Base de datos", "Submit"])
        self.assertEqual([o.checked for o in d.options], [False, False, False, False, None])
        self.assertEqual(d.options[0].label, "Login")
        toggled = dialog("ask_multi_q1_toggled")
        self.assertEqual([o.checked for o in toggled.options[:3]], [True, False, True])
        # Toggling does not make it another dialog
        self.assertEqual(d.signature(), toggled.signature())

    def test_next_question_is_another_dialog(self):
        self.assertNotEqual(dialog("ask_multi_q1").signature(), dialog("ask_multi_q2").signature())

    def test_question_with_previews(self):
        d = dialog("ask_preview")
        self.assertEqual(d.kind, "question")
        self.assertEqual([o.label for o in d.options], ["Sidebar", "Topbar", "Chat about this"])
        self.assertFalse(d.digit_submits)
        self.assertFalse(d.options[2].numbered)
        self.assertEqual(d.options[0].description, "")

    def test_review(self):
        d = dialog("ask_multi_submit")
        self.assertEqual(d.kind, "review")
        self.assertEqual([o.label for o in d.options], ["Submit answers", "Cancel"])
        self.assertIn("→ Login, Chat", d.body)
        self.assertEqual(dialog("ask_multi_single_after_tab").kind, "review")

    def test_plan(self):
        d = dialog("exit_plan")
        self.assertEqual(d.kind, "plan")
        self.assertEqual(len(d.options), 3)
        self.assertEqual(d.options[2].description, "")  # the shift+tab shortcut is dropped
        self.assertEqual(d.text_option().number, 3)

    def test_trust_dialog_without_numbers(self):
        d = dialog("trust")
        self.assertEqual(d.kind, "trust")
        self.assertEqual([o.label for o in d.options], ["No, exit", "Yes, I trust this folder"])
        self.assertFalse(d.options[0].numbered)
        self.assertEqual(d.cursor, 1)

    def test_no_dialog(self):
        self.assertIsNone(parse_dialog(""))
        self.assertIsNone(parse_dialog("● Done.\n\n❯ \n  ⏸ manual mode on"))
        # A numbered list in an answer is not a dialog unless it starts at 1 and has 2+ items
        self.assertIsNone(parse_dialog("Steps:\n3. foo\n"))
        # Nor is a numbered list in a finished answer, with the prompt box below it
        answer = (
            "● Pasos:\n  1. Crear saludo.py\n  2. Verificarlo\n\n✻ Worked for 2s\n\n" + "─" * 60
            + "\n❯ \n" + "─" * 60 + "\n  ⏸ manual mode on · ? for shortcuts"
        )
        self.assertIsNone(parse_dialog(answer))

    def test_format_lists_options_and_hint(self):
        text = format_dialog(dialog("perm_bash"))
        self.assertIn("🔐 *[Permission]*", text)
        self.assertIn("*4.* No", text)
        self.assertIn("`4 <text>`", text)
        multi = format_dialog(dialog("ask_multi_q1_toggled"))
        self.assertIn("*1.* ☑ Login", multi)
        self.assertIn("`1 3`", multi)


class TestParseAnswer(unittest.TestCase):
    def test_numbers(self):
        d = dialog("perm_bash")
        self.assertEqual(parse_answer("2", d), Answer([2]))
        self.assertEqual(parse_answer(" 1. ", d), Answer([1]))
        self.assertIn("There is no option 7", parse_answer("7", d))

    def test_number_words_and_yes_no(self):
        d = dialog("perm_bash")
        self.assertEqual(parse_answer("Dos.", d), Answer([2]))
        self.assertEqual(parse_answer("opción tres", d), Answer([3]))
        self.assertEqual(parse_answer("Sí.", d), Answer([1]))
        self.assertEqual(parse_answer("no", d), Answer([4]))
        self.assertEqual(parse_answer("No, exit".split(",")[0], dialog("trust")), Answer([1]))
        self.assertEqual(parse_answer("yes", dialog("trust")), Answer([2]))
        self.assertIn("ambiguous", parse_answer("sí", dialog("exit_plan")))

    def test_permission_instructions(self):
        d = dialog("perm_bash")
        self.assertEqual(parse_answer("4 usa mkdir primero", d), Answer([4], "usa mkdir primero"))
        self.assertEqual(parse_answer("1: y luego corre los tests", d), Answer([1], "y luego corre los tests"))
        # Plain text rejects with instructions
        self.assertEqual(parse_answer("mejor bórralo", d), Answer([4], "mejor bórralo"))
        self.assertEqual(parse_answer("No, pon chao", d), Answer([4], "pon chao"))

    def test_question_free_text(self):
        d = dialog("ask_single")
        self.assertEqual(parse_answer("Kotlin", d), Answer([4], "Kotlin"))
        self.assertEqual(parse_answer("4 Kotlin", d), Answer([4], "Kotlin"))
        self.assertIn("needs your text", parse_answer("4", d))
        self.assertIn("does not take text", parse_answer("2 porque sí", d))

    def test_plan_feedback(self):
        d = dialog("exit_plan")
        self.assertEqual(parse_answer("que reciba un idioma", d), Answer([3], "que reciba un idioma"))

    def test_multi_select(self):
        d = dialog("ask_multi_q1")
        self.assertEqual(parse_answer("1 3", d), Answer([1, 3]))
        self.assertEqual(parse_answer("3, 1", d), Answer([1, 3]))
        self.assertEqual(parse_answer("1 y 2", d), Answer([1, 2]))
        self.assertEqual(parse_answer("1 4 Morado", d), Answer([1, 4], "Morado"))
        self.assertEqual(parse_answer("Morado", d), Answer([4], "Morado"))
        self.assertIn("needs your text", parse_answer("1 4", d))
        self.assertIn("needs your text", parse_answer("1 Morado", d))

    def test_review_needs_a_number(self):
        self.assertIsInstance(parse_answer("hola", dialog("ask_multi_submit")), str)


class TestAnswerKeys(unittest.TestCase):
    def test_claude_digit_submits(self):
        self.assertEqual(plan_answer_keys(dialog("perm_bash"), Answer([2]), "claude"), [("key", "2")])
        self.assertEqual(plan_answer_keys(dialog("ask_multi_submit"), Answer([1]), "claude"), [("key", "1")])

    def test_permission_amend_uses_tab(self):
        steps = plan_answer_keys(dialog("perm_edit"), Answer([3], "pon chao"), "claude")
        self.assertEqual(steps, [("key", "down"), ("key", "down"), ("key", "tab"), ("text", "pon chao"), ("key", "enter")])

    def test_text_option_is_focused_by_its_digit(self):
        steps = plan_answer_keys(dialog("ask_single"), Answer([4], "Kotlin"), "claude")
        self.assertEqual(steps, [("key", "4"), ("text", "Kotlin"), ("key", "enter")])
        steps = plan_answer_keys(dialog("exit_plan"), Answer([3], "más tests"), "claude")
        self.assertEqual(steps, [("key", "3"), ("text", "más tests"), ("key", "enter")])

    def test_multi_select_toggles_only_what_changes(self):
        steps = plan_answer_keys(dialog("ask_multi_q1_toggled"), Answer([1, 2]), "claude")
        self.assertEqual(steps, [("key", "2"), ("key", "3"), ("key", "tab")])

    def test_multi_select_with_typed_option(self):
        steps = plan_answer_keys(dialog("ask_multi_q1"), Answer([1, 4], "Morado"), "claude")
        self.assertEqual(steps, [("key", "1"), ("key", "down"), ("key", "down"), ("key", "down"), ("text", "Morado"), ("key", "tab"), ("key", "enter")])

    def test_preview_and_trust_use_arrows_and_enter(self):
        self.assertEqual(plan_answer_keys(dialog("ask_preview"), Answer([2]), "claude"), [("key", "down"), ("key", "enter")])
        self.assertEqual(
            plan_answer_keys(dialog("ask_preview"), Answer([3]), "claude"),
            [("key", "down"), ("key", "down"), ("key", "enter")],
        )
        self.assertEqual(plan_answer_keys(dialog("trust"), Answer([2]), "claude"), [("key", "down"), ("key", "enter")])

    def test_other_agents_use_arrows(self):
        self.assertEqual(plan_answer_keys(dialog("perm_bash"), Answer([3]), "codex"), [("key", "down")] * 2 + [("key", "enter")])


class TestToolContext(unittest.TestCase):
    def test_describe(self):
        self.assertIn("rm -rf build", describe_tool_use({"name": "Bash", "input": {"command": "rm -rf build"}}))
        edit = describe_tool_use({"name": "Edit", "input": {"file_path": "/a.py", "old_string": "x", "new_string": "y"}})
        self.assertIn("- x", edit)
        self.assertIn("+ y", edit)
        self.assertEqual(describe_tool_use({"name": "ExitPlanMode", "input": {"plan": "# Plan\n1. a"}}), "# Plan\n1. a")
        self.assertIn("mcp__x__y", describe_tool_use({"name": "mcp__x__y", "input": {"a": 1}}))
        self.assertEqual(describe_tool_use(None), "")

    def test_plan_and_command_come_from_the_transcript(self):
        plan = format_dialog(dialog("exit_plan"), {"name": "ExitPlanMode", "input": {"plan": "# Plan: saludar\n1. Crear saludo.py"}})
        self.assertIn("1. Crear saludo.py", plan)
        self.assertIn("*1.* Yes, and use auto mode", plan)
        create = format_dialog(dialog("perm_create"), {"name": "Write", "input": {"file_path": "/p/saludo.py", "content": "SALUDOS = {}"}})
        self.assertIn("SALUDOS = {}", create)
        self.assertIn("*Do you want to create saludo.py?*", create)

    def test_tool_matches(self):
        from shephrd.dialogs import tool_matches

        bash, edit = {"name": "Bash"}, {"name": "Edit"}
        self.assertTrue(tool_matches(dialog("perm_bash"), bash))
        self.assertFalse(tool_matches(dialog("perm_bash"), edit))
        self.assertTrue(tool_matches(dialog("perm_edit"), edit))
        self.assertTrue(tool_matches(dialog("perm_create"), {"name": "Write"}))
        self.assertTrue(tool_matches(dialog("exit_plan"), {"name": "ExitPlanMode"}))
        self.assertFalse(tool_matches(dialog("exit_plan"), bash))
        self.assertTrue(tool_matches(dialog("ask_single"), {"name": "AskUserQuestion"}))
        self.assertTrue(tool_matches(dialog("perm_bash"), {"name": "mcp__github__create_issue"}))
        self.assertFalse(tool_matches(dialog("trust"), bash))
        self.assertFalse(tool_matches(dialog("perm_bash"), None))

    def test_pick_among_parallel_calls(self):
        from shephrd.dialogs import pick_tool_use

        write = {"id": "w", "name": "Write", "input": {"file_path": "/p/saludo.py"}}
        bash = {"id": "b", "name": "Bash", "input": {"command": "touch prueba_bash.txt"}}
        other = {"id": "o", "name": "Bash", "input": {"command": "ls"}}
        self.assertIs(pick_tool_use(dialog("perm_create"), [write, bash]), write)
        self.assertIs(pick_tool_use(dialog("perm_bash"), [write, other, bash]), bash)
        self.assertIsNone(pick_tool_use(dialog("exit_plan"), [write, bash]))

    def test_question_position(self):
        tool = {"name": "AskUserQuestion", "input": {"questions": [{"question": "¿Qué features quieres?"}, {"question": "¿Qué base de datos?"}]}}
        self.assertIn("[Question 2/2]", format_dialog(dialog("ask_multi_q2"), tool))
        self.assertIn("[Question]*", format_dialog(dialog("ask_single"), {"name": "AskUserQuestion", "input": {"questions": [{"question": "¿Qué lenguaje prefieres?"}]}}))

    def test_previews_are_shown(self):
        tool = {"name": "AskUserQuestion", "input": {"questions": [{"question": "¿Qué layout?", "options": [
            {"label": "Sidebar", "preview": "+--+\n|  |"}, {"label": "Topbar", "preview": "====="}]}]}}
        text = format_dialog(dialog("ask_preview"), tool)
        self.assertIn("*1.* Sidebar\n```\n+--+\n|  |\n```", text)
        self.assertIn("=====", text)

    def test_answer_label(self):
        from shephrd.dialogs import answer_label

        self.assertEqual(answer_label(dialog("ask_single"), Answer([4], "Kotlin")), "Kotlin")
        self.assertEqual(answer_label(dialog("perm_bash"), Answer([4], "usa b")), "No: usa b")
        self.assertEqual(answer_label(dialog("ask_multi_q1"), Answer([1, 3])), "Login, Chat")
        self.assertEqual(answer_label(dialog("ask_multi_q1"), Answer([2, 4], "Morado")), "Pagos, Morado")

    def test_pending_tool_use(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.makedirs(os.path.join(tmp.name, "proj"))
        path = os.path.join(tmp.name, "proj", "sess.jsonl")
        rows = [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]}},
            {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "tool_use", "id": "sub", "name": "Read"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t2", "name": "Edit", "input": {}}]}},
        ]
        with open(path, "w") as f:
            f.write("\n".join(json.dumps(r) for r in rows))
        with mock.patch.object(history, "CLAUDE_PROJECTS_DIR", tmp.name):
            history._claude_path_cache.clear()
            self.assertEqual([t["id"] for t in history.get_claude_pending_tool_uses("sess")], ["t2"])
            with open(path, "a") as f:
                f.write("\n" + json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2"}]}}))
            self.assertEqual(history.get_claude_pending_tool_uses("sess"), [])
        history._claude_path_cache.clear()


class TestHerdrDialogClient(unittest.IsolatedAsyncioTestCase):
    async def test_read_screen_ignores_cli_errors(self):
        from shephrd.clients.herdr import HerdrClient

        c = HerdrClient("/nope")
        c._run_cli = AsyncMock(return_value=(0, '{"error":{"code":"agent_not_idle"}}', ""))
        self.assertEqual(await c.read_screen("w1:p1"), "")
        self.assertEqual(await c.read_agent("w1:p1"), "")
        c._run_cli = AsyncMock(return_value=(0, "screen", ""))
        self.assertEqual(await c.read_screen("w1:p1"), "screen")
        c._run_cli.assert_awaited_with("agent", "read", "w1:p1", "--source", "visible")

    async def test_key_steps_go_one_at_a_time(self):
        import shephrd.clients.herdr as herdr_mod

        c = herdr_mod.HerdrClient("/nope")
        calls = []

        async def run(*args, **kw):
            calls.append(args)
            return 0, "", ""

        c._run_cli = run
        with mock.patch.object(herdr_mod, "KEY_GAP_SECONDS", 0):
            ok = await c.run_key_steps("w1:p1", [("key", "down"), ("key", "tab"), ("text", "hola"), ("key", "enter")])
        self.assertTrue(ok)
        self.assertEqual(calls, [
            ("agent", "send-keys", "w1:p1", "down"),
            ("agent", "send-keys", "w1:p1", "tab"),
            ("pane", "send-text", "w1:p1", "hola"),
            ("agent", "send-keys", "w1:p1", "enter"),
        ])


class TestDialogFlow(_Case):
    """Coordinator: the dialog reaches WhatsApp and the reply answers it."""

    def setUp(self):
        super().setUp()
        self.screen = fixture("perm_bash")
        self.live = {"pane_id": "w1:p1", "agent": "claude", "agent_status": "blocked",
                     "agent_session": {"value": "s"}}
        herdr = self.coord.herdr
        herdr.list_agents = AsyncMock(return_value=[self.live])
        herdr.read_screen = AsyncMock(side_effect=lambda pane: self.screen)
        self.steps = []

        async def run(pane, steps):
            self.steps.append(steps)
            return True

        herdr.run_key_steps = run
        herdr.prompt_agent = AsyncMock(return_value=True)
        self.pending = None
        for name, value in (
            ("DIALOG_SETTLE_SECONDS", 0),
            ("DIALOG_CONTEXT_WAIT_SECONDS", 0),
            ("get_claude_pending_tool_uses", lambda s: [self.pending] if self.pending else []),
            ("get_claude_plan", lambda s: ""),
        ):
            patcher = patch_coordinator(name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def show(self, first=True):
        await self.coord._show_dialog("g@g.us", "w1:p1", "claude", "s", first=first)

    async def test_dialog_is_sent_once(self):
        await self.show()
        await self.show(first=False)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("*4.* No", self.sent[0])

    async def test_next_dialog_while_still_blocked_is_sent(self):
        await self.show()
        self.screen = fixture("perm_edit")
        await self.show(first=False)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("notas.txt", self.sent[1])

    async def test_reply_answers_the_dialog(self):
        await self.show()

        async def answered(pane, steps):
            self.steps.append(steps)
            self.screen = "● Done\n❯ "
            return True

        self.coord.herdr.run_key_steps = answered
        await self.coord.handle_message(self.wa("2"))
        self.assertEqual(self.steps, [[("key", "2")]])
        self.assertIn("Answered: *Yes, and always allow", self.sent[-1])
        self.coord.herdr.prompt_agent.assert_not_called()
        self.assertTrue(self.entry["awaiting_turn_completion"])

    async def test_same_dialog_asked_again_after_an_answer_is_sent_again(self):
        await self.show()

        async def answered(pane, steps):
            self.steps.append(steps)
            self.screen = "● Running…\n"
            return True

        self.coord.herdr.run_key_steps = answered
        await self.coord.handle_message(self.wa("1"))
        self.screen = fixture("perm_bash")  # the same command asked again
        await self.show(first=False)
        self.assertEqual(sum("*[Permission]*" in s for s in self.sent), 2)

    async def test_transcript_catching_up_does_not_resend(self):
        await self.show()
        self.pending = {"id": "t1", "name": "Bash", "input": {"command": "touch prueba_bash.txt"}}
        await self.show(first=False)
        self.assertEqual(len(self.sent), 1)

    async def test_plan_without_tool_call_in_transcript(self):
        self.screen = fixture("exit_plan")
        with patch_coordinator("get_claude_plan", lambda s: "# The plan"):
            await self.show()
        self.assertIn("*The plan*", self.sent[0])

    async def test_reply_to_an_older_dialog_is_not_applied(self):
        await self.show()
        self.screen = fixture("perm_edit")  # changed before the poll loop noticed
        await self.coord.handle_message(self.wa("1"))
        self.assertEqual(self.steps, [])
        self.assertIn("asking something else", self.sent[-1])
        self.assertIn("notas.txt", self.sent[-1])

    async def test_invalid_reply_explains(self):
        await self.show()
        await self.coord.handle_message(self.wa("9"))
        self.assertEqual(self.steps, [])
        self.assertIn("There is no option 9", self.sent[-1])

    async def test_unchanged_dialog_is_reported(self):
        await self.show()
        await self.coord.handle_message(self.wa("1"))
        self.assertIn("did not change", self.sent[-1])

    async def test_commands_still_work_while_blocked(self):
        await self.show()
        await self.coord.handle_message(self.wa("/status"))
        self.assertEqual(self.steps, [])
        self.assertIn("Shephrd Status", self.sent[-1])

    async def test_prompt_never_lands_in_a_dialog_herdr_calls_idle(self):
        self.live["agent_status"] = "idle"
        self.screen = fixture("exit_plan")  # not seen by the poll loop yet
        await self.coord.handle_message(self.wa("añade tests"))
        self.coord.herdr.prompt_agent.assert_not_called()
        self.assertIn("asking something else", self.sent[-1])

    async def test_prompt_to_an_idle_agent_without_dialog_is_sent(self):
        self.live["agent_status"] = "idle"
        self.screen = "● Hecho.\n❯ "
        await self.coord.handle_message(self.wa("añade tests"))
        self.coord.herdr.prompt_agent.assert_awaited_once_with("w1:p1", "añade tests")

    async def test_voice_note_answers_too(self):
        from shephrd.transcription import Transcript

        await self.show()
        self.coord.transcriber.transcribe = AsyncMock(return_value=Transcript("Sí.", "openai"))
        await self.coord.handle_message({**self.wa("[ptt]"), "mediaType": "ptt", "mediaUrls": ["/x.ogg"]})
        self.assertEqual(self.steps, [[("key", "1")]])

    async def test_unrecognized_dialog_falls_back_to_typing(self):
        self.screen = "Some agent\nAllow this? [y/N]"
        await self.show()
        self.assertIn("Approval Needed", self.sent[-1])
        self.assertIn("Allow this? [y/N]", self.sent[-1])
        await self.coord.handle_message(self.wa("y"))
        self.coord.herdr.prompt_agent.assert_awaited_once()

    async def test_waits_for_the_tool_call_in_the_transcript(self):
        patcher = patch_coordinator("DIALOG_CONTEXT_WAIT_SECONDS", 60)
        patcher.start()
        self.addCleanup(patcher.stop)
        await self.show()
        self.assertEqual(self.sent, [])
        self.pending = {"id": "t1", "name": "Bash", "input": {"command": "touch prueba_bash.txt", "description": "Crea"}}
        await self.show(first=False)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("```\ntouch prueba_bash.txt\n```", self.sent[0])

    async def test_unrelated_tool_call_is_not_shown(self):
        self.pending = {"id": "t1", "name": "Edit", "input": {"file_path": "/x.py", "old_string": "a", "new_string": "b"}}
        await self.show()
        self.assertNotIn("/x.py", self.sent[0])

    async def test_plan_comes_from_the_plan_file(self):
        self.screen = fixture("exit_plan")
        self.pending = {"id": "t1", "name": "ExitPlanMode", "input": {"plan": "old plan"}}
        with patch_coordinator("get_claude_plan", lambda s: "# Revised plan"):
            await self.show()
        self.assertIn("*Revised plan*", self.sent[0])
        self.assertNotIn("old plan", self.sent[0])

    async def test_plan_dialog_reported_as_idle_is_still_shown_and_answered(self):
        # Herdr reports Claude's plan approval as idle
        self.screen = fixture("exit_plan")
        self.live["agent_status"] = "idle"
        self.coord.last_seen_status["w1:p1"] = "working"
        with patch_coordinator("fetch_recent_history", AsyncMock(return_value=[])):
            await self.coord.poll_agent_terminal_changes()
        self.assertTrue(any("[Plan]" in s for s in self.sent))
        await self.coord.handle_message(self.wa("2"))
        self.assertEqual(self.steps, [[("key", "2")]])
        self.coord.herdr.prompt_agent.assert_not_called()

    async def test_idle_agent_is_not_checked_long_after_its_last_change(self):
        self.screen = fixture("exit_plan")
        self.live["agent_status"] = "idle"
        self.coord.last_seen_status["w1:p1"] = "idle"
        self.coord.last_seen_seq["w1:p1"] = 0
        self.coord.last_seen_mtime["w1:p1"] = 0.0
        with patch_coordinator("fetch_recent_history", AsyncMock(return_value=[])):
            await self.coord.poll_agent_terminal_changes()
        self.coord.herdr.read_screen.assert_not_called()

    async def test_poll_shows_dialog_and_forgets_it_when_unblocked(self):
        with patch_coordinator("fetch_recent_history", AsyncMock(return_value=[])):
            await self.coord.poll_agent_terminal_changes()
            self.assertTrue(any("[Permission]" in s for s in self.sent))
            self.assertIn("g@g.us", self.coord._dialogs)
            self.live["agent_status"] = "working"
            await self.coord.poll_agent_terminal_changes()
            self.assertNotIn("g@g.us", self.coord._dialogs)

    async def test_dialog_answered_in_herdr_is_reported(self):
        await self.show()
        self.screen = "● Running…\n"
        await self.show(first=False)
        self.assertEqual(self.sent[-1], "✅ *[Shephrd]* Answered in Herdr.")
        await self.show(first=False)
        self.assertEqual(len(self.sent), 2)

    async def test_dialog_answered_in_herdr_while_working_is_reported(self):
        with patch_coordinator("fetch_recent_history", AsyncMock(return_value=[])):
            await self.coord.poll_agent_terminal_changes()
            self.live["agent_status"] = "working"
            await self.coord.poll_agent_terminal_changes()
        self.assertIn("Answered in Herdr", self.sent[-1])

    async def test_answer_from_the_chat_is_not_reported_as_herdr(self):
        await self.show()

        async def answered(pane, steps):
            self.steps.append(steps)
            self.screen = "● Running…\n"
            return True

        self.coord.herdr.run_key_steps = answered
        await self.coord.handle_message(self.wa("1"))
        await self.show(first=False)
        self.assertFalse(any("Answered in Herdr" in s for s in self.sent))

    async def test_dialog_closed_with_keys_from_the_chat_is_not_reported(self):
        await self.show()
        self.coord.herdr.send_keys_agent = AsyncMock(return_value=True)
        await self.coord.handle_message(self.wa("/keys esc"))
        self.screen = "❯ "
        await self.show(first=False)
        self.assertFalse(any("Answered in Herdr" in s for s in self.sent))


if __name__ == "__main__":
    unittest.main()
