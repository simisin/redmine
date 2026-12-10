"""Exercise the public source guard against a real Git index."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


GUARD = Path(__file__).resolve().parent.parent / "tools" / "check_public_source_paths.py"


class PublicSourcePathTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.repository = Path(self.temporary.name)
        subprocess.run(["git", "init", "-q", str(self.repository)], check=True)
        tools = self.repository / "tools"
        tools.mkdir()
        shutil.copy2(GUARD, tools / GUARD.name)
        (self.repository / "README.md").write_text("Public source\n")
        self.git("add", "README.md", "tools/check_public_source_paths.py")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repository), *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def run_guard(self, cwd=None):
        return subprocess.run(
            [sys.executable, str(self.repository / "tools" / GUARD.name)],
            cwd=cwd or self.repository,
            capture_output=True,
            text=True,
        )

    def test_clean_index_ignores_local_untracked_private_files(self):
        private = self.repository / "docs" / "private.md"
        private.parent.mkdir()
        private.write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        (self.repository / "CLAUDE.md").write_text("Local only\n")

        result = self.run_guard()

        self.assertEqual(result.returncode, 0)
        self.assertIn("passed", result.stdout)

    def test_direct_markdown_directory_is_allowed(self):
        directory = self.repository / "md"
        directory.mkdir()
        (directory / "guide.md").write_text("Public guide\n")
        (directory / "fixture.MD").write_text("Public fixture\n")
        self.git("add", "md/guide.md", "md/fixture.MD")

        result = self.run_guard()

        self.assertEqual(result.returncode, 0)
        self.assertIn("passed", result.stdout)

    def test_other_markdown_locations_are_rejected_without_content_output(self):
        (self.repository / "OTHER.md").write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        (self.repository / "README.MD").write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        nested = self.repository / "md" / "nested"
        nested.mkdir(parents=True)
        (nested / "guide.md").write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        mixed_case = self.repository / "MD"
        mixed_case.mkdir()
        (mixed_case / "guide.MD").write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        self.git("add", "OTHER.md", "README.MD", "md/nested/guide.md", "MD/guide.MD")

        result = self.run_guard()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Prohibited tracked source paths: 4", result.stdout)
        self.assertNotIn("DO_NOT_PRINT_THIS_PRIVATE_CONTENT", result.stdout + result.stderr)

    def test_mixed_case_nested_paths_are_rejected_without_content_output(self):
        private = self.repository / "nested" / "DoCs" / "private.md"
        private.parent.mkdir(parents=True)
        private.write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        claude = self.repository / "other" / "CLAUDE.MD"
        claude.parent.mkdir()
        claude.write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        self.git("add", "nested/DoCs/private.md", "other/CLAUDE.MD")

        result = self.run_guard(cwd=private.parent)

        self.assertEqual(result.returncode, 1)
        self.assertIn("Prohibited tracked source paths: 2", result.stdout)
        self.assertNotIn("private.md", result.stdout + result.stderr)
        self.assertNotIn("DO_NOT_PRINT_THIS_PRIVATE_CONTENT", result.stdout + result.stderr)

    def test_force_added_ignored_root_paths_are_rejected(self):
        (self.repository / ".gitignore").write_text("docs/\nCLAUDE.md\n")
        private = self.repository / "docs" / "private.md"
        private.parent.mkdir()
        private.write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        (self.repository / "CLAUDE.md").write_text("DO_NOT_PRINT_THIS_PRIVATE_CONTENT\n")
        self.git("add", ".gitignore")
        self.git("add", "-f", "docs/private.md", "CLAUDE.md")

        result = self.run_guard()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Prohibited tracked source paths: 2", result.stdout)
        self.assertNotIn("private.md", result.stdout + result.stderr)
        self.assertNotIn("DO_NOT_PRINT_THIS_PRIVATE_CONTENT", result.stdout + result.stderr)

    def test_removed_index_entry_no_longer_blocks(self):
        private = self.repository / "DOCS" / "old.md"
        private.parent.mkdir()
        private.write_text("Private\n")
        self.git("add", "DOCS/old.md")
        self.assertEqual(self.run_guard().returncode, 1)

        self.git("rm", "--cached", "DOCS/old.md")

        self.assertEqual(self.run_guard().returncode, 0)


if __name__ == "__main__":
    unittest.main()
