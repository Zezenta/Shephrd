import unittest
from shepherd.parsers.terminal import (
    is_terminal_idle_prompt,
    is_terminal_still_working,
    extract_desktop_prompt,
    extract_question_dialog,
    extract_latest_response,
)


class TestParsers(unittest.TestCase):
    def test_extract_desktop_prompt(self):
        output = """
        Some previous agent logs
        › write a python test
        Working...
        """
        prompt = extract_desktop_prompt(output)
        self.assertEqual(prompt, "write a python test")

    def test_extract_question_dialog(self):
        output = "\n".join([f"Dialog line {i}" for i in range(20)] + ["─" * 40])
        question = extract_question_dialog(output)
        lines = question.splitlines()
        self.assertEqual(len(lines), 15)
        self.assertEqual(lines[-1], "Dialog line 19")

    def test_is_terminal_working_spinners(self):
        working_out = "Agent thinking...\n○ Running bash tool"
        self.assertTrue(is_terminal_still_working(working_out))

        idle_out = "All done.\n>\n? for shortcuts"
        self.assertFalse(is_terminal_still_working(idle_out))

    def test_is_terminal_idle_prompt(self):
        idle_out = "Completed turn.\n>\n────────────────\n  ● [00:10:29] npm run visualizer running\n────────────────\n? for shortcuts"
        self.assertTrue(is_terminal_idle_prompt(idle_out))

        working_out = "Working on files...\n○ Bash(git push)\n"
        self.assertFalse(is_terminal_idle_prompt(working_out))

    def test_extract_latest_response_strips_debris(self):
        raw = """
        > write a function
        ▸ Thought for 10s
        Thinking Process:
        plan ...
        ...)
        ● Bash(ls -la) (ctrl+o to expand)
        
        ### Resultado:
        Aquí está la solución solicitada.
        
        ? for shortcuts
        Gemini 3.7 Flash · medium
        """
        cleaned = extract_latest_response(raw)
        self.assertIn("### Resultado:", cleaned)
        self.assertIn("Aquí está la solución solicitada.", cleaned)
        self.assertNotIn("Thought for 10s", cleaned)
        self.assertNotIn("plan ...", cleaned)
        self.assertNotIn("Bash(ls -la)", cleaned)
        self.assertNotIn("? for shortcuts", cleaned)

    def test_strip_terminal_escapes_osc8(self):
        from shepherd.parsers.terminal import strip_terminal_escapes
        text_with_hyperlink = "Check this out: \x1b]8;;https://example.com\x1b\\Example Link\x1b]8;;\x1b\\ in terminal"
        cleaned = strip_terminal_escapes(text_with_hyperlink)
        self.assertEqual(cleaned, "Check this out: Example Link in terminal")

    def test_sanitize_user_input_xml_envelopes(self):
        from shepherd.parsers.history import sanitize_user_input
        wrapped = "<system_reminder>some hidden instruction</system_reminder><USER_REQUEST>Fix the bug in main.py</USER_REQUEST>"
        clean = sanitize_user_input(wrapped)
        self.assertEqual(clean, "Fix the bug in main.py")

        wrapped2 = "<CONTEXT_SUMMARY>Long summary of prior context</CONTEXT_SUMMARY>\nExplain how async works"
        clean2 = sanitize_user_input(wrapped2)
        self.assertEqual(clean2, "Explain how async works")

    def test_get_agent_history_mtime_none_or_missing(self):
        from shepherd.parsers.history import get_agent_history_mtime
        self.assertEqual(get_agent_history_mtime("agy", None), 0.0)
        self.assertEqual(get_agent_history_mtime("agy", "nonexistent-session-12345"), 0.0)
        self.assertEqual(get_agent_history_mtime("codex", "nonexistent-session-12345"), 0.0)
        self.assertEqual(get_agent_history_mtime("hermes", "nonexistent-session-12345"), 0.0)


if __name__ == "__main__":
    unittest.main()
