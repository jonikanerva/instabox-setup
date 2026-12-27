import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from boxctl import core, doctor, maintenance, prompt


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(core, "HOME", self.home))
        self.bashrc = self.home / ".bashrc"
        self.run_steps = Mock(dry=False)
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ["PATH"],
            "TERM": "xterm-256color",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }

    def git(self, path, *args):
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=path,
            env=self.env,
            check=True,
            capture_output=True,
        )

    def bash(self, script, cwd=None, **env):
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-ic", f'. "$0"\n{script}', prompt.SOURCE],
            cwd=cwd or self.home,
            env=self.env | env,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout

    def segment(self, path):
        """Return the Git part without color codes."""
        text = self.bash('__boxctl_prompt; printf %s "$__boxctl_git"', path)
        for code in ("0", "31", "33", "34", "35", "36", "37"):
            text = text.replace(f"\001\033[{code}m\002", "")
        self.assertNotIn("\033", text)
        return text

    def test_configure_appends_once_and_preserves_user_content(self):
        self.bashrc.write_text("alias mine=true")
        self.assertTrue(prompt.missing())
        for _ in range(2):
            prompt.configure(self.run_steps)
        self.assertFalse(prompt.missing())
        lines = self.bashrc.read_text().splitlines()
        self.assertEqual(lines[0], "alias mine=true")
        self.assertEqual(lines.count(prompt.line()), 1)

    def test_configure_creates_file_and_dry_run_does_not(self):
        self.run_steps.dry = True
        prompt.configure(self.run_steps)
        self.assertFalse(self.bashrc.exists())
        self.run_steps.dry = False
        prompt.configure(self.run_steps)
        self.assertIn(prompt.line(), self.bashrc.read_text())

    def test_linked_bashrc_is_left_alone(self):
        target = self.home / "dotfiles"
        target.write_text("custom")
        self.bashrc.symlink_to(target)
        self.assertFalse(prompt.missing())
        prompt.configure(self.run_steps)
        self.assertEqual(target.read_text(), "custom")

    @patch.dict(os.environ, BOXCTL_PROVISION="retry")
    @patch("boxctl.doctor.inspect")
    def test_retry_repairs_a_missing_prompt(self, inspect):
        inspect.return_value = [doctor.Check("Shell prompt", "MISSING", "prompt")]
        maintenance.apply(self.run_steps, core.profile("web"))
        self.run_steps.step.assert_called_once_with("Shell prompt", prompt.configure)

    def test_git_states(self):
        remote, repo = self.home / "remote", self.home / "repo"
        self.git(self.home, "init", "-b", "main", remote)
        for name in ("changed", "gone", "old"):
            (remote / name).write_text(f"{name}\n" * 5)
        self.git(remote, "add", ".")
        self.git(remote, "commit", "-m", "first")
        self.git(self.home, "clone", remote, repo)
        self.assertEqual(self.segment(self.home), "")
        self.assertEqual(self.segment(repo), " at main")
        self.git(remote, "commit", "--allow-empty", "-m", "second")
        self.git(repo, "fetch")
        self.assertEqual(self.segment(repo), " at main 1↓")
        self.git(repo, "commit", "--allow-empty", "-m", "local")
        self.assertEqual(self.segment(repo), " at main 1↑1↓")
        (repo / "new file").touch()
        self.git(repo, "add", "new file")
        (repo / "untracked").touch()
        (repo / "changed").write_text("edit")
        (repo / "gone").unlink()
        self.git(repo, "mv", "old", "renamed")
        self.assertEqual(self.segment(repo), " at main ✱ ✈ ✭ ➦ ✗ 1↑1↓")
        self.git(repo, "reset", "--hard")
        self.git(repo, "clean", "-f")
        self.git(repo, "checkout", "--detach")
        self.assertEqual(self.segment(repo), "")

    def test_conflict(self):
        self.git(self.home, "init", "-b", "main", "repo")
        repo = self.home / "repo"
        for branch, text in (("main", "a"), ("other", "b"), ("main", "c")):
            if text != "a":
                self.git(repo, "switch", *(["-c"] if branch == "other" else []), branch)
            (repo / "file").write_text(text)
            self.git(repo, "add", "file")
            self.git(repo, "commit", "-m", text)
        with self.assertRaises(subprocess.CalledProcessError):
            self.git(repo, "merge", "other")
        self.assertEqual(self.segment(repo), " at main ✂")

    def test_branch_name_cannot_run_code(self):
        self.git(self.home, "init", "-b", "$(touch${IFS}pwned)", "repo")
        repo = self.home / "repo"
        # An interactive shell expands PS1 before each command that it reads.
        subprocess.run(
            ["bash", "--noprofile", "--rcfile", prompt.SOURCE, "-i"],
            input="true\n",
            cwd=repo,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertFalse((repo / "pwned").exists())
        self.assertEqual(self.segment(repo), " at $(touch${IFS}pwned)")

    def test_prompt_command_and_exit_status_are_preserved(self):
        script = '. "$0"; printf "%s|" "$PROMPT_COMMAND"; (exit 7); __boxctl_prompt; printf %s "$?"'
        self.assertEqual(self.bash(script, PROMPT_COMMAND="mine"), "__boxctl_prompt; mine|7")

    def test_dumb_terminal_keeps_the_default_prompt(self):
        self.assertNotIn("boxctl", self.bash('printf %s "$PS1$PROMPT_COMMAND"', TERM="dumb"))


if __name__ == "__main__":
    unittest.main()
