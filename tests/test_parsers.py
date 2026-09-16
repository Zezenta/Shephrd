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
        output = "\n".join([f"Dialog line {i}" for i in range(15)])
        question = extract_question_dialog(output)
        lines = question.splitlines()
        self.assertEqual(len(lines), 8)
        self.assertEqual(lines[-1], "Dialog line 14")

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


if __name__ == "__main__":
    unittest.main()
