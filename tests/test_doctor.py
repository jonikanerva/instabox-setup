import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boxctl import cli, core, doctor


class DoctorTests(unittest.TestCase):
    def test_profiles(self):
        base = core.profile("base")
        web = core.profile("web")
        self.assertLess(base.packages.items(), web.packages.items())
        self.assertLess(base.tools.items(), web.tools.items())
        self.assertTrue({"agy", "grok", "claude", "codex", "t3"} <= base.tools.keys())
        self.assertEqual(set(web.tools) - set(base.tools), {"railway", "neon"})
        self.assertIn("libatk-bridge2.0-0t64", web.packages)
        self.assertTrue(all(isinstance(v, str) for v in web.packages.values()))
        self.assertNotIn("pnpm", web.tools)

    @patch("boxctl.core.output")
    def test_dpkg_status(self, output):
        output.return_value = "git\tinstalled\t1:2.3\nfoo\tconfig-files\t2.34\n"
        self.assertEqual(core.package_versions(), {"git": "1:2.3"})

    @patch("boxctl.core.output")
    def test_apt_simulation(self, output):
        output.return_value = "Inst gh [2.106] (2.108 source [amd64])\nInst lib:amd64 [1] (2 repo)"
        self.assertEqual(doctor.apt_candidates(), {"gh": "2.108", "lib": "2"})
        self.assertIn("-s", output.call_args.args)
        output.return_value = None
        self.assertIsNone(doctor.apt_candidates())

    @patch("boxctl.core.package_versions", return_value={"gh": "2.105.0"})
    @patch("boxctl.core.binary", return_value="/test/gh")
    @patch("boxctl.doctor.apt_candidates", return_value={"gh": "2.108.0"})
    def test_outdated_and_missing(self, apt, *_):
        profile = core.Profile("test", {"gh": "gh", "jq": "jq"}, {})
        rows = {r.name: r for r in doctor.packages(profile, False)}
        self.assertEqual(rows["gh"].status, "OUTDATED")
        self.assertEqual(rows["gh"].latest, "2.108.0")
        self.assertEqual(rows["jq"].status, "MISSING")
        self.assertEqual(list(doctor.packages(profile, True))[0].status, "OK")
        apt.assert_called_once()

    @patch("boxctl.doctor.release")
    @patch("boxctl.doctor.version_of", return_value="2.9.0")
    @patch("boxctl.core.binary", return_value="/bin/cli")
    def test_release_lookup_is_opt_in(self, _, version, release):
        self.assertEqual(doctor.tool_check("cli", "vendor", False).status, "OK")
        release.assert_not_called()
        release.return_value = "2.10.0"
        self.assertEqual(doctor.tool_check("cli", "vendor", True).status, "OUTDATED")
        release.return_value = None
        self.assertEqual(doctor.tool_check("cli", "vendor", True).status, "UNKNOWN")
        version.return_value = "1.0.116"
        self.assertEqual(doctor.tool_check("grok", "vendor", False).status, "OUTDATED")

    @patch("boxctl.doctor.urllib.request.urlopen")
    def test_release_metadata(self, urlopen):
        read = urlopen.return_value.__enter__.return_value.read
        read.return_value = b'{"version": "9.24.0"}'
        self.assertEqual(doctor.release("neon", "npm:neon"), "9.24.0")
        read.return_value = b"invalid data"
        self.assertIsNone(doctor.release("neon", "npm:neon"))
        urlopen.side_effect = TimeoutError()
        self.assertIsNone(doctor.release("grok", "vendor"))

    @patch("boxctl.core.probe")
    def test_auth_never_prints_credentials(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, "sensitive example", "Not signed in")
        row = doctor.check_auth("neon")
        self.assertEqual(row.status, "AUTH_REQUIRED")
        report = io.StringIO()
        with redirect_stdout(report):
            self.assertEqual(doctor.report([row], core.profile("web"), True), 1)
        self.assertNotIn("sensitive", report.getvalue())
        self.assertFalse(json.loads(report.getvalue())["ok"])
        run.return_value = None
        self.assertEqual(doctor.check_auth("neon").status, "UNKNOWN")

    @patch("boxctl.core.probe")
    def test_t3_states(self, probe):
        active = subprocess.CompletedProcess([], 0, "active\n", "")
        inactive = subprocess.CompletedProcess([], 3, "inactive\n", "")
        profile = core.profile("base")
        for states, expected in (
            ([active, active], "BROKEN"),
            ([inactive, inactive], "AUTH_REQUIRED"),
            ([None, inactive], "UNKNOWN"),
            (
                [
                    active,
                    inactive,
                    subprocess.CompletedProcess(
                        [], 0, '{"connect":{"enabled":true,"revoked":false}}', ""
                    ),
                ],
                "OK",
            ),
        ):
            probe.side_effect = states
            self.assertEqual(list(doctor.services(profile))[0].status, expected)
        self.assertFalse(any("up" in call.args for call in probe.call_args_list))

    @patch("boxctl.core.supported", return_value=False)
    @patch("boxctl.core.probe")
    def test_other_os_returns_json_without_running_commands(self, probe, _):
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(cli.main(["doctor", "--json"]), 1)
        result = json.loads(stream.getvalue())
        self.assertEqual(result["checks"][0]["name"], "platform")
        probe.assert_not_called()

    @patch("boxctl.core.probe")
    def test_version_uses_disposable_home(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "tool v1.2.3\n", "")
        self.assertEqual(doctor.version_of("tool", "/tmp/tool"), "1.2.3")
        directory = Path(run.call_args.kwargs["extra"]["HOME"])
        self.assertNotEqual(directory, core.HOME)
        self.assertFalse(directory.exists())
