import io
import json
import subprocess
import tempfile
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
        self.assertTrue({"agy", "grok", "claude", "codex"} <= base.tools.keys())
        self.assertEqual(set(web.tools) - set(base.tools), {"railway", "neon"})
        self.assertIn("libatk-bridge2.0-0t64", web.packages)
        self.assertTrue(all(isinstance(v, str) for v in web.packages.values()))
        self.assertNotIn("pnpm", web.tools)
        self.assertNotIn("t3", web.tools)
        self.assertNotIn("chromium", web.packages)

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

    @patch("boxctl.core.output")
    def test_t3_services_are_optional_and_conflicts_are_visible(self, output):
        profile = core.profile("base")
        output.return_value = None
        self.assertEqual(list(doctor.services(profile)), [])
        output.side_effect = ["active", "active"]
        self.assertEqual(list(doctor.services(profile))[0].status, "BROKEN")
        self.assertTrue(all(c.args[0] == "systemctl" for c in output.call_args_list))

    @patch("boxctl.core.supported", return_value=False)
    @patch("boxctl.core.probe")
    def test_other_os_returns_json_without_running_commands(self, probe, _):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(tempfile, "tempdir", home))
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(cli.main(["doctor", "--json"]), 1)
        result = json.loads(stream.getvalue())
        self.assertEqual(result["checks"][0]["name"], "platform")
        self.assertIn("BROKEN platform", next(Path(home).glob("boxctl-doctor-*.log")).read_text())
        probe.assert_not_called()

    @patch("boxctl.core.probe")
    def test_version_uses_disposable_home(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "tool v1.2.3\n", "")
        self.assertEqual(doctor.version_of("tool", "/tmp/tool"), "1.2.3")
        directory = Path(run.call_args.kwargs["extra"]["HOME"])
        self.assertNotEqual(directory, core.HOME)
        self.assertFalse(directory.exists())
