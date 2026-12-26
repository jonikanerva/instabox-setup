"""Exercise OpenSSH's config parser with temporary homes and a fake certificate issuer."""

import concurrent.futures
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from boxctl import core, ssh

OPENSSH = shutil.which("ssh")


class ControllerSSH(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="boxctl home ")))
        self.enterContext(patch.object(core, "HOME", self.home))
        self.enterContext(patch.object(core, "STATE", self.home / "state"))
        self.enterContext(
            patch.dict(os.environ, HOME=str(self.home), PATH=str(self.home) + os.pathsep + os.defpath)
        )
        self.config, self.alias, self.include = ssh.paths("box-2")
        self.config.parent.mkdir(mode=0o700)
        self.config.write_text("Host existing\n  HostName previous.example\n  User developer\n")
        self.initial = self.config.read_bytes()
        self.cert = self.home / "certificate.pub"
        self.cert.touch()
        self.entry = {
            "id": "m_abc",
            "host": "instabox-box-2",
            "user": "m_abc",
            "port": 2222,
            "hostName": "gateway.example",
            "certificateFile": str(self.cert),
            "certificateExpiresAt": "2099-01-01T00:00:00Z",
            "config": f"""Host instabox-box-2
  HostName gateway.example
  Port 2222
  User m_abc
  IdentityFile {self.home}/identity
  CertificateFile {self.cert}
  IdentitiesOnly yes
  UserKnownHostsFile {self.home}/known_hosts
  StrictHostKeyChecking yes
  UpdateHostKeys no
""",
        }
        self.issued = self.home / "issued"
        self.stamp = core.STATE / "m_abc.expiry"
        self.cli = self.home / "instabox"
        self.cli.write_text("""#!/bin/sh
set -eu
test "$1" = ssh-cert && test "$3" = --json || exit 1
echo "$2" >> "$HOME/issued"
cat "$HOME/response"
""")
        self.cli.chmod(0o755)
        self.response = self.home / "response"
        self.response.write_text(
            json.dumps(
                {"id": "m_abc", "expiresAt": "2099-02-01T00:00:00Z", "certificateFile": str(self.cert)}
            )
        )

    def install(self, name="box-2", machine="m_abc"):
        entry = self.entry | {"id": machine, "user": machine}
        with patch("boxctl.ssh.verify") as check:
            ssh.configure(name, machine, entry)
        check.assert_called_once_with(name, machine, "gateway.example", 2222)

    def resolve(self, name):
        result = subprocess.run(
            [OPENSSH, "-G", "-F", self.config, name],
            capture_output=True,
            text=True,
            env={"HOME": str(self.home), "PATH": os.defpath, "SHELL": "/bin/sh"},
            cwd=self.home,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_preserve_existing_config_and_recreate_same_name(self):
        ssh.preflight("box-2")
        self.install()
        self.install(machine="m_new")
        self.assertEqual(self.config.read_bytes(), self.include.encode() + self.initial)
        for path in (self.config, self.alias, self.stamp):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIn("user m_new\n", self.resolve("box-2").stdout)
        other = self.resolve("existing")
        self.assertIn("hostname previous.example\n", other.stdout)
        self.assertIn("user developer\n", other.stdout)
        self.assertNotIn("certificatefile ", other.stdout)
        self.assertFalse(self.issued.exists())

    def test_initial_install_without_user_config(self):
        self.config.unlink()
        self.install()
        self.assertEqual(self.config.read_text(), self.include)
        options = self.resolve("box-2").stdout
        self.assertIn("hostname gateway.example\n", options)
        self.assertIn("port 2222\n", options)
        self.assertIn(f"certificatefile {self.cert}\n", options)
        self.assertIn("identitiesonly yes\n", options)
        self.assertIn("forwardagent no\n", options)
        self.assertNotRegex(options, r"(?m)^proxycommand\s")

    def test_parallel_renewal_for_selected_machine_only(self):
        self.install()
        self.install("box-3", "m_def")
        self.stamp.write_text("0")
        self.resolve("box-3")
        self.resolve("existing")
        self.assertFalse(self.issued.exists())
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for result in pool.map(self.resolve, ["box-2"] * 4):
                self.assertNotRegex(result.stdout, r"(?m)^proxycommand\s")
        self.assertEqual(self.issued.read_text(), "m_abc\n")

    def test_missing_or_expired_cert_does_not_fall_back_to_another_identity(self):
        self.install()
        self.cert.unlink()
        result = self.resolve("box-2")
        self.assertIn("proxycommand /usr/bin/false", result.stdout.splitlines())
        self.cert.touch()
        self.stamp.write_text("0")
        for response in ("sensitive example", '{"id":"m_wrong","expiresAt":"2099-01-01T00:00:00Z"}'):
            self.response.write_text(response)
            result = self.resolve("box-2")
            self.assertIn("proxycommand /usr/bin/false", result.stdout.splitlines())
            self.assertNotIn(response, result.stderr)

    def test_reject_existing_alias_in_user_config_or_included_file(self):
        with self.assertRaises(core.Failure):
            ssh.preflight("existing")
        separate = self.home / "hosts"
        separate.write_text("Host box-2\n  User existing\n")
        self.config.write_text(f'Include "{separate}"\n')
        with self.assertRaises(core.Failure):
            ssh.preflight("box-2")

    def test_preserve_foreign_files_and_local_edits(self):
        self.alias.parent.mkdir()
        self.alias.write_text("mine")
        with self.assertRaises(core.Failure):
            ssh.preflight("box-2")
        self.assertEqual(self.alias.read_text(), "mine")
        self.alias.unlink()
        self.install()
        content = self.alias.read_text() + "# edited\n"
        self.alias.write_text(content)
        with self.assertRaises(core.Failure):
            self.install(machine="m_new")
        self.assertEqual(self.alias.read_text(), content)

    def test_preserve_linked_config(self):
        real = self.home / "config"
        self.config.rename(real)
        self.config.symlink_to(real)
        with self.assertRaises(core.Failure):
            ssh.preflight("box-2")
        self.assertEqual(real.read_bytes(), self.initial)

    def test_untrusted_config_cannot_install_commands_or_redirect_identity(self):
        self.entry["config"] += "  ProxyCommand sensitive example\n  LocalCommand bad\n"
        self.install()
        self.assertNotIn("sensitive", self.alias.read_text())
        self.assertNotIn("LocalCommand", self.alias.read_text())
        for field, value in (
            ("id", "m_other"),
            ("user", "m_other"),
            ("port", 0),
            ("hostName", "x\nHost *"),
            ("certificateFile", "/tmp/x%h"),
            ("certificateExpiresAt", "invalid"),
            ("config", "IdentityFile /test\nIdentityFile /other\nUserKnownHostsFile /path"),
        ):
            with self.subTest(field=field), self.assertRaises(core.Failure):
                ssh.settings("m_abc", self.entry | {field: value})

    @patch("boxctl.core.output", return_value=None)
    def test_invalid_generated_config_never_replaces_a_working_user_config(self, _):
        with self.assertRaises(core.Failure):
            self.install()
        self.assertFalse(self.alias.exists())
        self.assertEqual(self.config.read_bytes(), self.initial)

    def test_login_uses_normal_ssh_and_verifies_all_agent_commands(self):
        self.install()
        probe = self.enterContext(patch("boxctl.core.probe"))
        settings = self.resolve("box-2")
        probe.side_effect = [settings, subprocess.CompletedProcess([], 0)]
        ssh.verify("box-2", "m_abc", "gateway.example", 2222)
        call = probe.call_args.args
        self.assertEqual(call[:2], ("ssh", "-T"))
        self.assertIn("BatchMode=yes", call)
        self.assertEqual(call[-2], "box-2")
        for tool in ("claude", "codex", "agy", "grok", "boxctl"):
            self.assertIn("command -v " + tool, call[-1])
        probe.side_effect = [settings, None]
        with self.assertRaises(core.Failure):
            ssh.verify("box-2", "m_abc", "gateway.example", 2222)
        probe.side_effect = [settings]
        with self.assertRaises(core.Failure):
            ssh.verify("box-2", "m_other", "gateway.example", 2222)
