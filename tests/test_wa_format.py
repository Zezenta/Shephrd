import unittest

from shepherd.dialogs import Dialog, Option, answer_label, format_dialog, Answer
from shepherd.wa_format import markdown_to_whatsapp as wa


class TestMarkdownToWhatsApp(unittest.TestCase):
    def test_emphasis(self):
        self.assertEqual(wa("**Mango** y **Lunes y Viernes**."), "*Mango* y *Lunes y Viernes*.")
        self.assertEqual(wa("*cursiva*, ***ambas***, ~~fuera~~, _igual_"), "_cursiva_, *_ambas_*, ~fuera~, _igual_")
        self.assertEqual(wa("**`main.py` cambió** y **Nota:** algo"), "*`main.py` cambió* y *Nota:* algo")

    def test_plain_stars_and_underscores_are_kept(self):
        for text in ("2 * 3 * 4 = 24", "archivo_de_prueba.py y __init__.py", "a*b*c", "**/*.py", "**sin cerrar"):
            self.assertEqual(wa(text), text)

    def test_code_is_never_changed(self):
        self.assertEqual(wa("usa `**x**` y `*y*`"), "usa `**x**` y `*y*`")
        self.assertEqual(wa("```python\nx = **y** * 2  # *no*\n```\n**sí**"), "```\nx = **y** * 2  # *no*\n```\n*sí*")
        self.assertEqual(wa("```\n# no es título\n- **x**"), "```\n# no es título\n- **x**\n```")

    def test_blocks(self):
        self.assertEqual(wa("## Qué *cambió*\n* uno\n  + dos\n- tres\n> cita\n---"),
                         "*Qué cambió*\n- uno\n  - dos\n- tres\n> cita\n──────────")
        self.assertEqual(wa("1. **Paso** uno"), "1. *Paso* uno")

    def test_links(self):
        self.assertEqual(wa("[la doc](https://herdr.dev), [https://x.com](https://x.com), ![i](https://a/b.png)"),
                         "la doc (https://herdr.dev), https://x.com, https://a/b.png")
        self.assertEqual(wa("[**`a_b`**](https://x.io/a_b_c)"), "**`a_b`** (https://x.io/a_b_c)")

    def test_table_becomes_aligned_block(self):
        self.assertEqual(wa("| Col | **Valor** |\n|-----|:---:|\n| a | `1` |\n| larga | 22 |\nfin"),
                         "```\nCol    Valor\n-----  -----\na      1\nlarga  22\n```\nfin")


class TestDialogLabels(unittest.TestCase):
    def test_claude_labels_are_shown_as_claude_wrote_them(self):
        d = Dialog("question", "Fruit?", [Option(1, "Mango"), Option(2, "Type something."),
                                          Option(3, "Chat about this")], None)
        text = format_dialog(d)
        self.assertIn("*2.* Type something.", text)
        self.assertIn("*3.* Chat about this", text)
        self.assertEqual(answer_label(d, Answer([2], "Pineapple")), "Pineapple")
        self.assertEqual(answer_label(Dialog("review", "", [Option(1, "Submit answers")], None), Answer([1])),
                         "Submit answers")


if __name__ == "__main__":
    unittest.main()
