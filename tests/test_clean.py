import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boxctl import clean, cli, core, storage


class CleanTests(unittest.TestCase):
    def setUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        home = data / "home"
        home.mkdir()
        self.enterContext(patch.object(tempfile, "tempdir", str(data)))
        self.enterContext(patch.object(storage, "DATA", data))
        self.enterContext(patch.object(core, "HOME", home))
        self.enterContext(patch.object(core, "STATE", home / ".state"))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        }))
        self.enterContext(patch("boxctl.core.supported", return_value=True))
        self.enterContext(patch("boxctl.cli.os.getuid", return_value=1000))
        self.enterContext(patch("boxctl.maintenance.update_checkout", side_effect=AssertionError))
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))
        self.app = home / "my projects" / "app"
        self.web = data / "workspace" / "site"
        for repo in (self.app, self.web):
            repo.mkdir(parents=True)
            self.git(repo, "init", "-b", "main")
            (repo / ".gitignore").write_text("target/\nnode_modules/\n.next/\ndist/\n")
        (self.app / "Cargo.toml").touch()
        (self.web / "package.json").touch()
        self.target = self.app / "target"
        self.debug = self.target / "debug"
        self.release = self.target / "release"
        self.cache = self.web / "node_modules/.vite"
        for folder in (self.debug, self.release, self.cache):
            folder.mkdir(parents=True)
            (folder / "generated").write_text("file")
        self.tag = self.target / "CACHEDIR.TAG"
        self.tag.write_text("Signature: 8a477f597d28d172789f06886806bc55\n")
        self.keep = self.web / "node_modules/dependency"
        self.keep.write_text("installed")

    def git(self, repo, *args):
        subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)

    def test_preview_and_confirm_across_projects(self):
        self.assertEqual(cli.main(["clean", "--dry-run"]), 0)
        self.assertFalse(core.STATE.exists())
        for path in (self.debug, self.release, self.cache):
            self.assertIn(str(path), self.stdout.getvalue())
            self.assertTrue(path.is_dir())
        self.assertEqual(cli.main(["clean", "--yes"]), 0)
        for path in (self.debug, self.release, self.cache):
            self.assertFalse(path.exists())
        self.assertEqual(self.keep.read_text(), "installed")
        self.assertTrue(self.tag.exists())
        self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertIn("No ignored build outputs", self.stdout.getvalue())

    def test_no_implicit_consent(self):
        with patch("sys.stdin.isatty", return_value=False):
            self.assertEqual(cli.main(["clean"]), 2)
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value=""):
            self.assertEqual(cli.main(["clean"]), 0)
        self.assertTrue(self.debug.is_dir())
        self.assertTrue(self.cache.is_dir())

    def test_preserve_tracked_nested_and_non_ignored_files(self):
        self.git(self.app, "add", "-f", "target/debug/generated")
        (self.release / ".git").mkdir()
        (self.web / ".gitignore").unlink()
        self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertTrue(all(d.exists() for d in (self.debug, self.release, self.cache)))

    def test_skip_missing_tag_links_user_data_and_tool_state(self):
        self.tag.unlink()
        (self.web / "node_modules").rename(self.web / "dist")
        (self.web / "node_modules").symlink_to(self.web / "dist")
        (self.web / ".next").mkdir()
        (self.web / ".next/cache").symlink_to(self.debug)
        private = core.HOME / ".t3/project"
        private.mkdir(parents=True)
        (private / "package.json").touch()
        (private / "node_modules/.cache").mkdir(parents=True)
        self.assertNotIn(private, list(clean.projects()))
        self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertTrue(self.debug.exists())
        self.assertTrue(self.cache.exists())
        self.assertTrue((self.web / ".next/cache").is_symlink())

    def test_recheck_git_after_confirmation(self):
        def changed(_):
            (self.app / ".gitignore").unlink()
            (self.web / ".gitignore").unlink()
            return "yes"

        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", changed):
            self.assertEqual(cli.main(["clean"]), 2)
        self.assertTrue(self.debug.exists())
        self.assertTrue(self.cache.exists())

    def test_inner_symlink_is_unlinked_without_following_it(self):
        (self.debug / "out").symlink_to(self.keep)
        self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertFalse(self.debug.exists())
        self.assertEqual(self.keep.read_text(), "installed")

    def test_parent_replaced_during_cleanup_cannot_redirect_removal(self):
        elsewhere = core.HOME / "keep"
        (elsewhere / ".vite").mkdir(parents=True)
        remove = clean.shutil.rmtree

        def redirect(name, **kwargs):
            remove(name, **kwargs)
            if name == "debug":
                self.cache.parent.rename(self.web / "old")
                self.cache.parent.symlink_to(elsewhere)

        with patch("boxctl.clean.shutil.rmtree", side_effect=redirect):
            self.assertEqual(cli.main(["clean", "--yes"]), 2)
        self.assertTrue((elsewhere / ".vite").is_dir())
        self.assertTrue((self.web / "old/.vite/generated").is_file())
