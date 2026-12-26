import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boxctl import auth, cli, doctor


def result(code, output):
    return subprocess.CompletedProcess([], code, output, "private@example.test")


SIGNED_OUT = {
    "gh": result(1, "You are not logged into any GitHub hosts."),
    "railway": result(1, "Unauthorized. Please login with `railway login`"),
    "neon": result(1, 'Not signed in: profile "DEFAULT" has no stored credential.'),
    "codex": result(1, "Not logged in"),
    "claude": result(1, '{"loggedIn": false}'),
    "grok": result(0, '{"isAuthenticated": false, "message": "Not logged in"}'),
    "agy": result(1, "Error: not signed in"),
}
SIGNED_IN = {
    "gh": result(0, "Logged in to github.com account private-user"),
    "railway": result(0, "Logged in as private-user"),
    "neon": result(0, '{"login":"private-user"}'),
    "codex": result(0, "Logged in using ChatGPT"),
    "claude": result(0, '{"loggedIn": true}'),
    "grok": result(0, '{"isAuthenticated": true}'),
    "agy": result(0, "Signed in"),
}


class SignInTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(tempfile, "tempdir", str(self.home)))
        self.enterContext(patch("boxctl.core.supported", return_value=True))
        self.installed = [
            doctor.Check(name, "OK", "installed", path=str(self.home / name)) for name in SIGNED_IN
        ]
        self.enterContext(
            patch("boxctl.doctor.inspect", side_effect=lambda _: self.installed.copy())
        )
        self.sessions = SIGNED_OUT.copy()
        self.probe = self.enterContext(patch("boxctl.core.probe", side_effect=self.fake_probe))

    def fake_probe(self, path, *args, timeout):
        self.assertEqual(Path(path).parent, self.home)
        self.assertLessEqual(timeout, 15)
        return self.sessions[Path(path).name]

    def run_doctor(self, expected, *args, tty=False):
        out, err = io.StringIO(), io.StringIO()
        out.isatty = lambda: tty
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cli.main(["doctor", *args]), expected)
        logs = "".join(path.read_text() for path in self.home.glob("*.log"))
        self.assertNotIn("private", out.getvalue() + err.getvalue() + logs)
        self.assertNotIn("\033", logs)
        return out.getvalue()

    def test_fresh_box_shows_exact_commands_and_keeps_sanitized_log(self):
        output = self.run_doctor(1)
        self.assertIn("Not ready", output)
        self.assertIn("1. Sign in to each listed service", output)
        self.assertNotIn("neon login", output)
        self.assertIn("2. Choose ONE agent", output)
        self.assertIn("3. Run boxctl doctor again", output)
        self.assertNotIn("Optional agent sign-ins", output)
        self.assertNotIn("SIGNED_OUT", output)
        self.assertNotIn(str(self.home), output)
        self.assertIn("SIGNED_OUT Agent sign-in", next(self.home.glob("*.log")).read_text())
        for name in ("github", "railway", "neon", "codex", "claude", "grok", "agy"):
            self.assertIn(f"boxctl login {name}", output)
        commands = {(Path(call.args[0]).name, *call.args[1:]) for call in self.probe.call_args_list}
        self.assertEqual(
            commands,
            {
                ("gh", "auth", "status", "--hostname", "github.com", "--active"),
                ("railway", "whoami"),
                ("neon", "me", "--output", "json", "--no-analytics"),
                ("codex", "login", "status"),
                ("claude", "auth", "status"),
                ("grok", "whoami", "--format", "json"),
                ("agy", "login", "--status"),
            },
        )

    def test_optional_agents_follow_numbered_steps(self):
        self.sessions = SIGNED_OUT | {k: SIGNED_IN[k] for k in ("gh", "railway", "codex")}
        output = self.run_doctor(1)
        steps, optional = output.split("Optional agent sign-ins\n")
        self.assertIn("1. Sign in to each listed service", steps)
        self.assertIn("boxctl login neon", steps)
        self.assertTrue(steps.rstrip().endswith("2. Run boxctl doctor again"))
        self.assertNotIn("boxctl login github", output)
        self.assertNotIn("boxctl login codex", output)
        self.assertEqual(
            optional.splitlines(),
            ["boxctl login claude", "boxctl login grok", "boxctl login agy"],
        )

    def test_ready_ends_with_one_copyable_command_per_signed_out_agent(self):
        for missing in (("agy",), ("codex", "claude", "agy")):
            with self.subTest(missing=missing):
                self.sessions = SIGNED_IN | {name: SIGNED_OUT[name] for name in missing}
                output = self.run_doctor(0)
                self.assertIn("Ready  |  Installation OK", output)
                self.assertIn("Signed in  GitHub, Railway, Neon", output)
                self.assertNotIn("Run boxctl doctor again", output)
                summary, commands = output.split("Optional agent sign-ins\n")
                self.assertNotIn("boxctl login", summary)
                self.assertEqual(
                    commands.splitlines(), [f"boxctl login {name}" for name in missing]
                )

    def test_ready_stays_short_without_optional_commands(self):
        self.sessions = SIGNED_IN.copy()
        output = self.run_doctor(0)
        self.assertEqual(len(output.splitlines()), 3)
        self.assertNotIn("boxctl login", output)

    @patch.dict(os.environ, {"TERM": "xterm-256color"})
    def test_color_is_only_for_interactive_text(self):
        os.environ.pop("NO_COLOR", None)
        self.assertIn("\033[", self.run_doctor(1, tty=True))
        self.assertNotIn("\033", self.run_doctor(1))
        report = json.loads(self.run_doctor(1, "--json", tty=True))
        self.assertEqual(report["checks"][0]["path"], str(self.home / "gh"))
        self.assertEqual(len(report["checks"]), len(self.installed) + 8)
        os.environ["NO_COLOR"] = "1"
        self.assertNotIn("\033", self.run_doctor(1, tty=True))
        del os.environ["NO_COLOR"]
        os.environ["TERM"] = "dumb"
        self.assertNotIn("\033", self.run_doctor(1, tty=True))

    def test_any_one_agent_suffices_but_none_does_not(self):
        for agent in ("codex", "claude", "grok", "agy"):
            with self.subTest(agent=agent):
                self.sessions = SIGNED_OUT | {
                    k: SIGNED_IN[k] for k in ("gh", "railway", "neon", agent)
                }
                data = json.loads(self.run_doctor(0, "--json"))
                self.assertTrue(data["ok"])
                rows = {row["name"]: row for row in data["checks"]}
                self.assertFalse(rows[f"{agent} sign-in"]["required"])
                self.assertTrue(rows["Agent sign-in"]["required"])
                self.assertEqual(rows["Agent sign-in"]["status"], "OK")
                self.assertEqual(list(self.home.glob("*.log")), [])
        self.sessions = SIGNED_OUT | {k: SIGNED_IN[k] for k in ("gh", "railway", "neon")}
        self.assertFalse(json.loads(self.run_doctor(1, "--json"))["ok"])

    def test_each_service_is_required_even_with_every_agent_signed_in(self):
        for service in ("gh", "railway", "neon"):
            with self.subTest(service=service):
                self.sessions = SIGNED_IN | {service: SIGNED_OUT[service]}
                data = json.loads(self.run_doctor(1, "--json"))
                self.assertFalse(data["ok"])
                issues = [row["name"] for row in data["checks"] if row["status"] != "OK"]
                self.assertEqual(issues, [f"{service} sign-in"])

    def test_unverified_session_is_not_a_pass_or_a_login_request(self):
        self.sessions = SIGNED_IN | {"railway": None, "grok": result(0, "private garbage")}
        output = self.run_doctor(1)
        self.assertIn("UNKNOWN", output)
        self.assertNotIn("boxctl login railway", output)
        self.assertNotIn("boxctl login grok", output)
        self.assertNotIn("Optional agent sign-ins", output)
        self.assertEqual(auth.status("gh", result(1, "connection refused")), "UNKNOWN")
        expired = result(1, "To re-authenticate, run: gh auth login -h github.com")
        self.assertEqual(auth.status("gh", expired), "SIGNED_OUT")
        self.assertEqual(auth.status("grok", result(0, '{"isAuthenticated":"false"}')), "UNKNOWN")
        self.assertEqual(
            auth.status("neon", result(0, '{"auth_method":"claimable"}')), "SIGNED_OUT"
        )
        self.assertEqual(auth.status("neon", result(0, '{"account_id":"org-id"}')), "OK")

    def test_skip_unusable_tool_and_keep_installation_failure(self):
        self.sessions = SIGNED_IN.copy()
        self.installed[-1].status = "BROKEN"
        output = self.run_doctor(1)
        self.assertIn("fix installation", output)
        self.assertIn("BROKEN  agy", output)
        self.assertNotIn("boxctl login agy", output)
        self.assertIn("boxctl update", output)
        self.assertEqual(self.probe.call_count, 6)
