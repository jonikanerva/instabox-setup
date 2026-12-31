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
        self.tmp = data / "tmp"
        self.tmp.mkdir()
        self.enterContext(patch.object(clean, "TMP", self.tmp))
        self.enterContext(patch.object(clean, "TMP_MIB", 0))
        self.proc = data / "proc"
        self.proc.mkdir()
        self.enterContext(patch.object(clean, "PROC", self.proc))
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
        self.assertIn("No build outputs", self.stdout.getvalue())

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

    def later(self, days=4):
        return patch("boxctl.clean.time.time", return_value=clean.time.time() + days * 86400)

    def test_worktree_builds_are_found_under_t3(self):
        tree = core.HOME / ".t3/worktrees/app/t3-1"
        tree.parent.mkdir(parents=True)
        self.git(self.app, "worktree", "add", "-b", "side", tree)
        (tree / "Cargo.toml").touch()
        (tree / ".gitignore").write_text("target/\n")
        (tree / "target/debug").mkdir(parents=True)
        (tree / "target/CACHEDIR.TAG").write_bytes(clean.CACHE_TAG)
        self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertFalse((tree / "target/debug").exists())
        self.assertTrue((tree / "Cargo.toml").exists())

    def test_temporary_files_need_age_owner_and_no_user(self):
        old, held, pipe, hidden = (self.tmp / name for name in ("old", "held", "pipe", ".X11-unix"))
        for folder in (old, held, pipe, hidden):
            (folder / "sub").mkdir(parents=True)
            (folder / "sub/file").write_text("data")
        os.mkfifo(pipe / "sub/socket")
        (self.tmp / "note.txt").write_text("data")
        (self.tmp / "link").symlink_to(self.keep)
        with patch("boxctl.clean.busy", return_value={f"{held}/sub/file"}):
            self.assertEqual(cli.main(["clean", "--yes"]), 0)
            self.assertTrue(old.exists())
            with self.later():
                self.assertEqual(cli.main(["clean", "--dry-run"]), 0)
                self.assertTrue(old.exists())
                with patch("boxctl.clean.os.geteuid", return_value=os.geteuid() + 1):
                    self.assertEqual(cli.main(["clean", "--yes"]), 0)
                with patch.object(clean, "TMP_MIB", 1):
                    self.assertEqual(cli.main(["clean", "--yes"]), 0)
                self.assertTrue(old.exists())
                self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertFalse(old.exists())
        self.assertFalse((self.tmp / "note.txt").exists())
        (self.tmp / "unknown").mkdir()
        with self.later(), patch.object(clean, "PROC", self.proc / "missing"):
            self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertTrue((self.tmp / "unknown").exists())
        for path in (held, pipe, hidden, self.tmp / "link"):
            self.assertTrue(os.path.lexists(path))
        self.assertEqual(self.keep.read_text(), "installed")

    def test_busy_reads_open_files_and_arguments(self):
        proc = self.tmp / "proc"
        (proc / "12/fd").mkdir(parents=True)
        (proc / "12/fd/3").symlink_to("/tmp/open/log")
        (proc / "12/cwd").symlink_to("/tmp/work")
        (proc / "12/maps").write_text("7f00-7f01 r-xp 00000000 00:1f 9  /tmp/lib/x.so\n7f02-7f03 rw-p 0 00:00 0\n")
        (proc / "12/cmdline").write_bytes(b"tool\0--dir=/tmp/profile\0")
        (proc / "self").mkdir()
        with patch.object(clean, "PROC", proc):
            self.assertEqual(
                clean.busy(), {"/tmp/open/log", "/tmp/work", "/tmp/lib/x.so", "/tmp/profile"},
            )

    def test_temporary_item_claimed_after_review_is_kept(self):
        old = self.tmp / "old"
        old.mkdir()
        with self.later(), patch("boxctl.clean.busy", side_effect=[set(), set(), {str(old)}]):
            self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertTrue(old.exists())

    def test_tool_caches_are_removed_and_hidden_state_is_only_reported(self):
        cache = core.HOME / ".npm/_cacache"
        state = core.HOME / ".agent/sessions"
        store = core.HOME / ".local/share/pnpm/store"
        for folder in (cache, state, store):
            folder.mkdir(parents=True)
            (folder / "blob").write_bytes(b"x" * 8192)
        linked = core.HOME / ".cache/pnpm"
        linked.parent.mkdir()
        linked.symlink_to(state)
        with patch.object(clean, "REPORT_MIB", 0):
            self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertFalse(cache.exists())
        self.assertTrue((core.HOME / ".npm").is_dir())
        self.assertTrue((state / "blob").exists())
        self.assertTrue((store / "blob").exists())
        self.assertIn(str(core.HOME / ".agent"), self.stdout.getvalue())

    def publish(self):
        """A repository with an origin, merged and unmerged branches and worktrees."""
        self.repo = core.HOME / "proj"
        self.git(core.HOME, "init", "-b", "main", self.repo)
        (self.repo / ".gitignore").write_text("target/\n")
        origin = storage.DATA / "origin.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", origin], check=True, capture_output=True)
        commit = ("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m")
        self.git(self.repo, "add", ".gitignore")
        self.git(self.repo, *commit, "base")
        self.git(self.repo, "remote", "add", "origin", origin)
        self.git(self.repo, "branch", "done")
        self.git(self.repo, "switch", "-c", "wip")
        self.git(self.repo, *commit, "unfinished")
        self.git(self.repo, "switch", "main")
        self.git(self.repo, "push", "origin", "main", "done", "wip")
        trees = core.HOME / ".t3/worktrees/proj"
        trees.mkdir(parents=True)
        for name in ("side", "dirty", "ahead"):
            self.git(self.repo, "worktree", "add", "-b", name, trees / name)
        (trees / "dirty/note").write_text("unsaved")
        self.git(trees / "ahead", *commit, "local only")
        return origin, trees

    def branches(self, repo):
        out = subprocess.run(
            ["git", "-C", repo, "for-each-ref", "--format=%(refname:strip=2)", "refs/heads"],
            check=True, capture_output=True, text=True,
        )
        return set(out.stdout.split())

    def test_only_merged_branches_and_idle_clean_worktrees_are_removed(self):
        origin, trees = self.publish()
        self.assertEqual(cli.main(["clean", "--dry-run"]), 0)
        self.assertEqual(self.branches(origin), {"main", "done", "wip"})
        self.assertEqual(cli.main(["clean", "--yes"]), 0)
        # Fresh worktrees may belong to a waiting agent. Their branches stay too.
        self.assertEqual(self.branches(self.repo), {"main", "wip", "side", "dirty", "ahead"})
        self.assertEqual(self.branches(origin), {"main", "wip"})
        with self.later(), patch("boxctl.clean.busy", return_value={f"{trees}/side/src"}):
            self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertTrue((trees / "side").is_dir())
        with self.later():
            self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertFalse((trees / "side").exists())
        self.assertEqual((trees / "dirty/note").read_text(), "unsaved")
        self.assertTrue((trees / "ahead").is_dir())
        self.assertEqual(self.branches(self.repo), {"main", "wip", "dirty", "ahead"})
        self.assertEqual(self.branches(origin), {"main", "wip"})

    def test_branch_that_moved_on_the_server_after_review_is_kept(self):
        origin, _ = self.publish()

        def moved(_):
            self.git(self.repo, "push", "origin", "wip:done")
            return "yes"

        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", moved):
            self.assertEqual(cli.main(["clean"]), 0)
        self.assertEqual(self.branches(origin), {"main", "done", "wip"})
        self.assertIn("Kept items", self.stdout.getvalue())

    def test_current_branch_and_repositories_without_origin_are_left_alone(self):
        origin, _ = self.publish()
        self.git(self.repo, "switch", "done")
        self.assertEqual(cli.main(["clean", "--yes"]), 0)
        self.assertIn("done", self.branches(self.repo))
        self.assertIn("done", self.branches(origin))
