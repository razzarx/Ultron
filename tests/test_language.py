"""Run with: python -m unittest discover tests"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class EnglishOnlyTest(unittest.TestCase):
    """Ultron speaks only English, whatever language it hears."""

    def test_the_prompt_says_so(self):
        prompt = (ROOT / "core" / "prompt.txt").read_text(encoding="utf-8")
        self.assertIn("Always speak and answer in English", prompt)

    def test_nothing_tells_it_to_follow_another_language(self):
        files = [ROOT / "main.py", ROOT / "core" / "prompt.txt"]
        for folder in ("core", "core/tasks", "core/routines", "actions", "plugins", "dashboard", "gui"):
            files += (ROOT / folder).glob("*.py")
        files += (ROOT / "agents").glob("*.md")
        # Messages to other people keep the language the user asks for.
        files = [f for f in files if f.name != "send_message.py"]
        follow = re.compile(r"(own|their|user's|match the) language|language of the (command|user)"
                            r"|[\u0900-\u097f]|theek hai|yeh raha", re.IGNORECASE)
        found = [f"{f.name}: {m[0]}" for f in files for m in follow.finditer(f.read_text(encoding="utf-8"))]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
