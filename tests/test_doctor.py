import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boxctl import cli, core, doctor, maintenance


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
        self.assertEqual(maintenance.apt_candidates(), {"gh": "2.108", "lib": "2"})
        self.assertIn("-s", output.call_args.args)
        output.return_value = None
        self.assertIsNone(maintenance.apt_candidates())

    @patch("boxctl.core.package_versions", return_value={"gh": "2.105.0"})
    @patch("boxctl.core.binary", return_value="/test/gh")
    @patch("boxctl.maintenance.apt_candidates", side_effect=AssertionError("upgrade check"))
    def test_only_local_installation_matters(self, *_):
        profile = core.Profile("test", {"gh": "gh", "jq": "jq"}, {})
        rows = {r.name: r for r in doctor.packages(profile)}
        self.assertEqual(rows["gh"].status, "OK")
        self.assertEqual(rows["gh"].version, "2.105.0")
        self.assertEqual(rows["jq"].status, "MISSING")

    @patch("boxctl.doctor.version_of", return_value="2.9.0")
    @patch("boxctl.core.binary", return_value="/bin/cli")
    def test_installed_version_and_legacy_grok(self, _, version):
        self.assertEqual(doctor.tool_check("cli").status, "OK")
        version.return_value = "1.0.116"
        self.assertEqual(doctor.tool_check("grok").status, "OUTDATED")

    @patch("boxctl.t3.services", return_value=("active", "inactive"))
    @patch("boxctl.core.output", return_value='{"private":"sensitive example"}')
    def test_unknown_status_never_prints_command_output(self, *_):
        profile = core.profile("base")
        rows = list(doctor.services(profile))
        self.assertEqual(rows[0].status, "UNKNOWN")
        report = io.StringIO()
        with redirect_stdout(report):
            self.assertEqual(doctor.report(rows, profile, True), 1)
        self.assertNotIn("sensitive", report.getvalue())
        self.assertFalse(json.loads(report.getvalue())["ok"])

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
