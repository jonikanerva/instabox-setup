import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

from boxctl import core, t3

CONNECTED = json.dumps(
    {
        "service": {"installed": True, "otherBaseDir": None},
        "connect": {"enabled": True, "revoked": False},
        "lan": {"enabled": False},
    }
)


class T3Tests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(core, "HOME", home))
        self.enterContext(patch.dict(os.environ, HOME=str(home), T3CODE_HOME=""))
        self.enterContext(patch.object(core, "binary", return_value="/test/t3"))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.unit = self.enterContext(patch.object(t3, "unit", return_value="not-found"))
        self.services = self.enterContext(
            patch.object(t3, "services", return_value=("inactive", "inactive"))
        )
        self.output = self.enterContext(patch.object(core, "output", return_value=CONNECTED))
        self.invoke = self.enterContext(
            patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0))
        )

    def test_health_does_not_require_connect_or_initialize_a_home(self):
        for state, expected in (
            (("active", "active"), "BROKEN"),
            (("inactive", "active"), "OK"),
            (("inactive", "inactive"), "OK"),
            (("failed", "inactive"), "BROKEN"),
            (("", "inactive"), "UNKNOWN"),
        ):
            self.services.return_value = state
            self.assertEqual(t3.health()[0], expected)
        self.output.assert_not_called()
        self.invoke.assert_not_called()

    def test_link_only_signs_in_interactively_then_verifies_and_names(self):
        self.services.side_effect = [("inactive", "inactive"), ("active", "inactive")]
        self.invoke.return_value = subprocess.CompletedProcess([], 0, "sensitive example")
        t3.link("box-2")
        self.invoke.assert_called_once_with(["t3", "up", "--connect", "--no-lan", "--headless"])
        self.assertEqual(
            self.output.call_args_list,
            [
                call("t3", "status", "--json"),
                call("t3", "environment", "name", "box-2", timeout=30),
            ],
        )
        self.assertNotIn("sensitive", self.out.getvalue())

    def test_sign_in_failure_or_conflict_never_renames(self):
        self.invoke.return_value = subprocess.CompletedProcess([], 1)
        with self.assertRaises(core.Failure):
            t3.link("box-2")
        self.invoke.return_value = subprocess.CompletedProcess([], 0)
        self.services.side_effect = [("inactive", "inactive"), ("active", "active")]
        with self.assertRaises(core.Failure):
            t3.link("box-2")
        self.output.assert_not_called()

    def test_connected_box_keeps_name_and_identity(self):
        self.services.return_value = ("active", "inactive")
        self.assertEqual(t3.health()[0], "OK")
        t3.link("box-2")
        self.assertIn("already enabled", self.out.getvalue())
        self.invoke.assert_not_called()
        self.assertEqual(self.output.call_args_list, [call("t3", "status", "--json")] * 2)

    def test_existing_service_without_confirmed_connect_is_left_alone(self):
        self.services.return_value = ("active", "inactive")
        for status in (
            None,
            "{}",
            "invalid",
            CONNECTED.replace("false", "true"),
            CONNECTED.replace("null", '"another"'),
            CONNECTED.replace("true", "false"),
        ):
            self.output.return_value = status
            with self.assertRaises(core.Failure):
                t3.link("box-2")
        self.invoke.assert_not_called()

    def test_disabled_connect_is_optional_but_revoked_access_needs_attention(self):
        self.services.return_value = ("active", "inactive")
        config = json.loads(CONNECTED)
        config["connect"]["enabled"] = False
        self.output.return_value = json.dumps(config)
        self.assertEqual(t3.health()[0], "OK")
        config["connect"]["revoked"] = True
        self.output.return_value = json.dumps(config)
        self.assertEqual(t3.health()[0], "AUTH_REQUIRED")

    def test_unexpected_lan_access_blocks_success(self):
        self.services.side_effect = [("inactive", "inactive"), ("active", "inactive")]
        config = json.loads(CONNECTED)
        config["lan"]["enabled"] = True
        self.output.return_value = json.dumps(config)
        with self.assertRaises(core.Failure):
            t3.link("box-2")
        self.output.assert_called_once_with("t3", "status", "--json")

    def test_competing_or_unknown_services_block_sign_in(self):
        for states in (
            ("active", "active"),
            ("inactive", "active"),
            ("failed", "inactive"),
            ("inactive", ""),
            ("", "inactive"),
        ):
            self.services.return_value = states
            with self.assertRaises(core.Failure):
                t3.link("box-2")
        self.services.return_value = ("inactive", "inactive")
        self.unit.return_value = "enabled"
        with self.assertRaises(core.Failure):
            t3.link("box-2")
        self.output.assert_not_called()
        self.invoke.assert_not_called()

    def test_existing_data_or_custom_home_blocks_automatic_setup(self):
        with patch.dict(os.environ, T3CODE_HOME="/custom"), self.assertRaises(core.Failure):
            t3.link("box-2")
        for folder in (".t3/userdata", ".t3-instabox"):
            data = core.HOME / folder
            data.mkdir(parents=True)
            with self.assertRaises(core.Failure):
                t3.link("box-2")
            data.rmdir()
        self.output.assert_not_called()
        self.invoke.assert_not_called()
