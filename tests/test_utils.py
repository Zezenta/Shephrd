import unittest
from shepherd.utils import norm_hash, chunk_markdown


class TestUtils(unittest.TestCase):
    def test_norm_hash_consistency(self):
        text1 = "  Hello   world  \n"
        text2 = "Hello world"
        self.assertEqual(norm_hash(text1), norm_hash(text2))
        self.assertEqual(len(norm_hash(text1)), 16)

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
