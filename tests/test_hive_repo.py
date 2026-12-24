"""Run with: python -m unittest discover tests"""
import base64
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import hive_repo as repo
from core.plugin_loader import discover_plugins
from plugins import hive_repo as plugin

FILES = {
    "README.md": "# Notes\nStart here.\n",
    "garden/tomatoes.md": "# Tomatoes\nPlant the seedlings in May.\nWater them daily.\n",
    "garden/tools.md": "Buy a spade.\nThe tomato cages are in the shed.\n",
    "journal/may.md": "A private thought about tomatoes.\n",
    "long.md": "x" * 30_000,
    "photo.png": "\x89PNG\0\0",
    ".env": "MODE=tomatoes\n",
    "setup/notes.md": "Tomatoes camera\npassword: hunter2024\n",
    "setup/key.txt": "tomatoes\n-----BEGIN RSA PRIVATE " + "KEY-----\nabc\n",
    "safety.md": "Never store a password: use a manager. Tokens expire.\n",
}


class HiveRepoTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "source"
        self.settings = {"repository": "someone/notes", "hidden": "journal"}
        self.source.mkdir()
        self.git("init", "--quiet")
        self.commit(FILES)
        for name, value in (
            ("_COPY_DIR", Path(folder.name) / "copy"),
            ("_settings", lambda: self.settings),
            ("_sources", lambda name, token: [str(self.source)]),
            ("_checked", {}),
            ("_texts", {}),
        ):
            patch = mock.patch.object(repo, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.source), "-c", "user.name=t", "-c", "user.email=t@example.com",
             "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, text=True).stdout

    def commit(self, files):
        for name, text in files.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.git("add", "-A", "-f")
        self.git("commit", "--quiet", "-m", "change")

    def ask(self, action, **parameters):
        return plugin.run({"action": action, **parameters})

    def test_the_app_loads_it_as_a_plugin(self):
        found = discover_plugins(Path(plugin.__file__).parent, set(), logger=lambda _: None)
        self.assertTrue(found.has("hive_repo"))
        self.assertEqual(found.settings_schemas()[0]["namespace"], "hive_repo")

    def test_search_puts_the_file_about_it_first(self):
        answer = self.ask("search", query="tomato seedlings")
        self.assertLess(answer.index("garden/tomatoes.md"), answer.index("garden/tools.md"))
        self.assertIn("2: Plant the seedlings in May.", answer)

    def test_read_finds_a_file_by_its_name_in_any_case(self):
        self.assertIn("Water them daily", self.ask("read", path="Tomatoes.MD"))

    def test_a_long_file_comes_in_parts(self):
        self.assertIn("Part 1 of 3", self.ask("read", path="long.md"))
        self.assertIn("Part 3 of 3", self.ask("read", path="long.md", part=9))

    def test_passwords_and_keys_are_never_returned(self):
        everything = self.ask("search", query="tomatoes") + self.ask("list")
        for path in (".env", "setup/notes.md", "setup/key.txt"):
            answer = self.ask("read", path=path)
            self.assertNotIn("omatoes", answer, path)
        self.assertNotIn(".env", everything)
        self.assertNotIn("setup/", self.ask("search", query="tomatoes"))
        # and again, when the verdict comes from the cache
        self.assertNotIn("hunter2024", self.ask("read", path="setup/notes.md"))

    def test_writing_about_passwords_does_not_hide_a_file(self):
        self.assertIn("use a manager", self.ask("read", path="safety.md"))

    def test_secret_forms(self):
        for text in ("ghp_" + "a1" * 18, "AIza" + "b2" * 18, "https://me:letmein@example.com",
                     'api_key = "abc123def"', "| Password | abc123 |", "парола: тайна123",
                     "**Password:** abc123"):
            self.assertTrue(repo._SECRET_TEXT.search(text), text)
        for text in ("token = make_token()", "API key: ask the admin", "tokens: 2000", "password policy 2024"):
            self.assertFalse(repo._SECRET_TEXT.search(text), text)

    def test_folders_the_user_keeps_private(self):
        self.assertNotIn("journal", self.ask("list"))
        self.assertNotIn("private thought", self.ask("search", query="tomatoes"))
        self.assertNotIn("private thought", self.ask("read", path="journal/may.md"))

    def test_a_picture_is_refused_politely(self):
        self.assertIn("not a text file", self.ask("read", path="photo.png"))

    def test_new_commits_are_seen(self):
        self.ask("list")
        self.commit({"garden/tomatoes.md": "Harvest in August.\n"})
        repo.refresh(force=True)
        self.assertIn("August", self.ask("read", path="tomatoes.md"))

    def test_an_older_copy_is_used_offline_and_said_to_be_old(self):
        self.ask("list")
        repo._checked.clear()
        self.source.rename(self.source.with_name("gone"))
        answer = self.ask("read", path="tomatoes.md")
        self.assertIn("Using an older copy", answer)
        self.assertIn("Water them daily", answer)

    def test_another_repository_never_shows_the_old_files(self):
        self.ask("list")
        self.settings["repository"] = "someone/else"
        self.source.rename(self.source.with_name("gone"))
        self.assertNotIn("tomatoes", self.ask("list"))

    def test_the_source_is_not_changed(self):
        before = self.git("rev-parse", "HEAD") + self.git("status", "--porcelain")
        self.ask("search", query="tomatoes")
        self.assertEqual(before, self.git("rev-parse", "HEAD") + self.git("status", "--porcelain"))

    def test_only_github_addresses(self):
        for given in ("someone/notes", "https://github.com/someone/notes.git", "git@github.com:someone/notes"):
            self.settings["repository"] = given
            self.assertEqual(repo._repo_name(), "someone/notes")
        for given in ("", "https://evil.example/someone/notes", "--upload-pack=x"):
            self.settings["repository"] = given
            self.assertRaises(repo.HiveError, repo._repo_name)

    def test_the_token_is_not_on_the_command_line(self):
        with mock.patch.object(repo.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout=b"")
            repo._git("fetch", token="s3cret")
        args, options = run.call_args
        self.assertNotIn("s3cret", " ".join(args[0]))
        login = base64.b64encode(b"x-access-token:s3cret").decode()
        self.assertIn(f"Authorization: Basic {login}", options["env"].values())


if __name__ == "__main__":
    unittest.main()
