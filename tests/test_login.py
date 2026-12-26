import getpass
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boxctl import cli, core


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(tempfile, "tempdir", str(self.home)))
        self.enterContext(patch.object(core, "HOME", self.home))
        self.enterContext(
            patch.dict(os.environ, {"HOME": str(self.home), "TERM": "xterm"}, clear=True)
        )
        self.enterContext(patch("boxctl.core.supported", return_value=True))
        self.enterContext(patch("boxctl.cli.os.getuid", return_value=1000))
        self.enterContext(
            patch("boxctl.core.binary", side_effect=lambda name: str(self.home / name))
        )
        self.enterContext(patch("boxctl.maintenance.update_checkout", side_effect=AssertionError))
        self.tty = self.enterContext(patch("sys.stdin.isatty", return_value=True))
        self.prompt = self.enterContext(
            patch("boxctl.auth.getpass.getpass", return_value="fake-key")
        )
        self.run = self.enterContext(patch("boxctl.auth.subprocess.run"))
        self.run.return_value = subprocess.CompletedProcess([], 0, "private", "private")
        self.session = self.enterContext(patch("boxctl.auth.session", return_value="OK"))

    def login(self, provider, code=0):
        out, err = io.StringIO(), io.StringIO()
        out.isatty = err.isatty = lambda: True
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cli.main(["login", provider]), code)
        logs = "".join(path.read_text() for path in self.home.glob("*.log"))
        for secret in ("private", "fake-key"):
            self.assertNotIn(secret, out.getvalue() + err.getvalue() + logs)
        self.assertNotIn("\033", logs)
        self.assertNotIn("KEY", os.environ)
        self.assertNotIn("NEON_API_KEY", os.environ)
        if code == 0:
            self.assertEqual(logs, "")
        else:
            self.assertIn("FAILED", logs)
        return out.getvalue() + err.getvalue()

    def test_interactive_commands_inherit_the_terminal_and_verify_only_one_session(self):
        for provider, command in {
            "github": "gh auth login --hostname github.com --git-protocol https --web",
            "railway": "railway login --browserless",
            "codex": "codex login --device-auth",
            "claude": "claude auth login",
            "grok": "grok login --device-auth",
            "agy": "agy login --no-browser",
        }.items():
            with self.subTest(provider=provider):
                self.run.reset_mock()
                self.session.reset_mock()
                self.assertIn("Signed in", self.login(provider))
                name, *args = command.split()
                path = str(self.home / name)
                self.run.assert_called_once_with([path, *args], cwd=self.home, check=False)
                self.session.assert_called_once_with(name, path)
        self.prompt.assert_not_called()

    def test_neon_key_only_goes_to_stdin(self):
        output = self.login("neon")
        self.assertIn("https://console.neon.tech/app/settings/api-keys", output)
        self.assertIn("\033[1;32mSigned in to Neon.", output)
        self.prompt.assert_called_once()
        path = str(self.home / "neon")
        self.run.assert_called_once_with(
            [path, "profile", "create", "DEFAULT", "--api-key", "-"],
            input="fake-key\n",
            cwd=self.home,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        self.session.assert_called_once_with("neon", path)

    def test_cancel_empty_or_visible_input_never_starts_neon(self):
        self.tty.return_value = False
        self.assertIn("interactive", self.login("neon", 2))
        self.prompt.assert_not_called()
        self.tty.return_value = True
        self.prompt.side_effect = [" ", EOFError, KeyboardInterrupt, getpass.GetPassWarning]
        for reason in ("Empty", "cancelled", "cancelled", "Cannot hide"):
            self.assertIn(reason, self.login("neon", 2))
        self.run.assert_not_called()
        self.session.assert_not_called()

    def test_failed_sign_in_and_failed_verification_do_not_claim_success(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, "fake-key", "private")
        self.assertIn("\033[1;31m", self.login("neon", 2))
        self.session.assert_not_called()
        self.run.return_value = subprocess.CompletedProcess([], 0)
        self.session.return_value = "UNKNOWN"
        self.assertIn("Could not verify", self.login("github", 2))
