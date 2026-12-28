import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boxctl import cli, core, machines


def isolated_bootstrap(home):
    # A host integration under /etc must not affect the simulated box.
    script = home / "bootstrap.sh"
    source = (core.ROOT / "bootstrap.sh").read_text()
    script.write_text(source.replace("/etc/systemd/system/", '"$HOME"/etc/systemd/system/'))
    return script


class MachineTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = home
        self.enterContext(patch.object(tempfile, "tempdir", str(home)))
        self.enterContext(patch.object(core, "STATE", home / "state"))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch("boxctl.core.git", return_value="abc123"))
        self.update = self.enterContext(patch("boxctl.maintenance.update_checkout", return_value=False))
        self.preflight = self.enterContext(patch("boxctl.ssh.preflight"))
        self.configure = self.enterContext(patch("boxctl.ssh.configure"))

    def stream(self, output="Box setup complete\n", code=0):
        popen = self.enterContext(patch("boxctl.machines.subprocess.Popen"))
        process = popen.return_value.__enter__.return_value
        process.stdout = output.splitlines(keepends=True)
        process.returncode = code
        return popen

    @patch("boxctl.machines.cloud")
    @patch("boxctl.core.supported", return_value=False)
    def test_controller_creates_only_a_clean_web_box(self, _, cloud):
        stream = self.stream()
        cloud.side_effect = [
            None,
            {"id": "m_fresh", "name": "box-2", "spec": {"persistentDiskGiB": 20}},
            {},
            {"id": "m_fresh", "spec": {"persistentDiskGiB": 50}},
            {"id": "m_fresh"},
        ]
        self.assertEqual(cli.main(["create", "box-2"]), 0)
        self.update.assert_called_once()
        self.preflight.assert_called_once_with("box-2")
        lookup, create, resize, confirm, config = cloud.call_args_list
        self.assertEqual(lookup.args, ("get", "box-2"))
        self.assertEqual(resize.args, ("resize", "m_fresh", "--disk", "50"))
        self.assertEqual(confirm.args, ("get", "m_fresh"))
        self.assertEqual(config.args, ("ssh-config", "m_fresh"))
        self.configure.assert_called_once_with("box-2", "m_fresh", {"id": "m_fresh"})
        self.assertEqual(
            create.args,
            (
                "create",
                "--name",
                "box-2",
                "--template",
                "universal",
                "--meta",
                "boxctl=web-v1",
                "--vcpus",
                "4",
                "--mem-mib",
                "8192",
                "--auto-suspend",
                "10m",
                "--no-vault",
                "--secrets",
                "none",
            ),
        )
        self.assertEqual(stream.call_args.args[0][-3:], ["--", "abc123", "new"])
        self.assertIn("m_fresh", stream.call_args.args[0])
        script = Path(stream.call_args.kwargs["stdin"].name).read_text()
        self.assertIn("bin/boxctl update", script)
        self.assertNotIn("t3 up", script)
        self.assertIn("Add environment > SSH and enter box-2", self.out.getvalue())
        self.assertIn("Installation and SSH checks passed for box-2", self.out.getvalue())
        self.assertIn("ssh box-2 on the Mac, then boxctl doctor on the box", self.out.getvalue())
        self.assertNotIn("box-2 is ready", self.out.getvalue())

    @patch("boxctl.machines.cloud")
    def test_failed_setup_never_continues_or_deletes(self, cloud):
        for output, code in (("", 0), ("Box setup complete", 1), ("partial", 124)):
            cloud.reset_mock()
            cloud.side_effect = [None, self.machine()]
            self.stream(output, code)
            self.assertEqual(cli.main(["create", "box-2"]), 2)
            self.assertEqual([c.args[0] for c in cloud.call_args_list], ["get", "create"])
        self.assertNotIn("Installation and SSH checks passed", self.out.getvalue())
        self.configure.assert_not_called()

    @patch("boxctl.machines.cloud")
    def test_wrong_creation_response_never_runs_a_script(self, cloud):
        stream = self.stream()
        for data in ({"id": "m_x", "name": "other"}, {"id": "wrong", "name": "box-2"}, {}):
            cloud.side_effect = [None, data]
            self.assertEqual(cli.main(["create", "box-2"]), 2)
        stream.assert_not_called()

    def machine(self, status="failed"):
        return {
            "id": "m_existing",
            "name": "box-2",
            "state": "running",
            "spec": {"persistentDiskGiB": 50},
            "template": {"id": "universal"},
            "metadata": {"boxctl": "web-v1", "setupStatus": status},
        }

    def manual(self):
        return self.machine() | {
            "template": {"id": "agent-browser"},
            "metadata": {},
            "spec": {"persistentDiskGiB": 20, "vcpus": 4, "memMiB": 8192},
        }

    @patch("boxctl.machines.cloud")
    def test_confirm_manual_once_then_repair_by_id_and_reinstall_ssh(self, cloud):
        small = self.manual()
        grown = small | {"spec": small["spec"] | {"persistentDiskGiB": 50}}
        entry = {"id": "m_existing"}
        cloud.side_effect = [small, small, {}, grown, entry, grown, grown, entry]
        stream = self.stream()
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value="Yes") as ask,
        ):
            self.assertEqual(cli.main(["create", "box-2"]), 0, self.err.getvalue())
            ask.assert_called_once()
            self.assertIn("box-2", ask.call_args.args[0])
            self.assertIn("m_existing", ask.call_args.args[0])
            self.assertIn("Grow /data from 20 to 50 GiB (may incur charges)", self.out.getvalue())
        with patch("sys.stdin.isatty", return_value=False):
            self.assertEqual(cli.main(["create", "box-2"]), 0, self.err.getvalue())
        self.assertEqual(
            [call.args for call in cloud.call_args_list],
            [
                ("get", "box-2"), ("get", "m_existing"), ("resize", "m_existing", "--disk", "50"),
                ("get", "m_existing"), ("ssh-config", "m_existing"),
                ("get", "box-2"), ("get", "m_existing"), ("ssh-config", "m_existing"),
            ],
        )
        self.assertEqual(stream.call_count, 2)
        for call in stream.call_args_list:
            self.assertEqual(call.args[0][:3], ["instabox", "exec", "m_existing"])
            self.assertEqual(call.args[0][-2:], ["abc123", "manual"])
        self.assertEqual(self.configure.call_count, 2)
        self.configure.assert_called_with("box-2", "m_existing", entry)
        self.assertEqual((core.STATE / "m_existing.managed").stat().st_mode & 0o777, 0o600)

        # A replacement with the same name, or a renamed machine, requires new consent.
        for data in (grown | {"id": "m_replacement"}, grown | {"name": "other"}):
            cloud.reset_mock()
            cloud.side_effect = [data]
            with (
                patch("sys.stdin.isatty", return_value=True),
                patch("builtins.input", return_value="n") as ask,
            ):
                self.assertEqual(cli.main(["create", data["name"]]), 2)
                ask.assert_called_once()
            cloud.assert_called_once_with("get", data["name"])
        self.assertEqual(stream.call_count, 2)

    @patch("boxctl.machines.cloud")
    def test_manual_choice_defaults_to_no_before_guest_or_disk_changes(self, cloud):
        cloud.return_value = self.manual() | {"template": {"id": "universal"}, "state": "paused"}
        stream = self.stream()
        for tty, answer in (
            (False, "yes"), (True, ""), (True, "no"), (True, EOFError), (True, KeyboardInterrupt)
        ):
            cloud.reset_mock()
            with (
                patch("sys.stdin.isatty", return_value=tty),
                patch("builtins.input", side_effect=[answer]) as ask,
            ):
                self.assertEqual(cli.main(["create", "box-2"]), 2)
                self.assertEqual(ask.called, tty)
            cloud.assert_called_once_with("get", "box-2")
        stream.assert_not_called()
        self.configure.assert_not_called()
        self.assertFalse(list(core.STATE.glob("*.managed")))

    @patch("boxctl.machines.cloud")
    def test_manual_failure_defers_disk_and_approval_until_setup_succeeds(self, cloud):
        box = self.manual() | {"metadata": {"setupStatus": "succeeded"}}
        cloud.return_value = box
        self.stream("private\nFAILED Guest prerequisites\n", 1)
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="y") as ask:
            self.assertEqual(cli.main(["create", "box-2"]), 2)
            cloud.assert_called_once_with("get", "box-2")
            self.assertIn("Debian 13", self.err.getvalue())
            self.assertNotIn("private", self.err.getvalue() + self.out.getvalue())
            self.assertFalse(list(core.STATE.glob("*.managed")))
            self.stream()
            cloud.side_effect = [box, box, core.Failure("quota")]
            self.assertEqual(cli.main(["create", "box-2"]), 2)
            self.assertEqual(ask.call_count, 2)
            self.configure.assert_not_called()
            cloud.side_effect = [box, box, {}, self.machine(), {}]
            self.assertEqual(cli.main(["create", "box-2"]), 0)
            self.assertEqual(ask.call_count, 2)
            self.configure.assert_called_once()

    @patch("boxctl.machines.cloud")
    def test_retry_and_repeat_target_the_same_machine_by_id(self, cloud):
        original = self.machine()
        original["metadata"] = {
            "setupStatus": "failed",
            "setupLog": "FAILED grok (grok exited 1)\nFix the reported problems and rerun boxctl update\n",
        }
        for data, mode in (
            (original, "existing"),
            (self.machine(), "retry"),
            (self.machine() | {"metadata": {"boxctl": "web-v1"}, "state": "paused"}, "retry"),
        ):
            cloud.reset_mock()
            stream = self.stream()
            deferred = mode == "existing" or data["state"] == "paused"
            cloud.side_effect = [data] + ([self.machine()] if deferred else []) + [{"id": "m_existing"}]
            self.assertEqual(cli.main(["create", "box-2"]), 0, self.err.getvalue())
            get, *checks, config = cloud.call_args_list
            self.assertEqual([c.args for c in checks], [("get", "m_existing")] if deferred else [])
            self.assertEqual(get.args, ("get", "box-2"))
            self.assertEqual(stream.call_args.args[0][:3], ["instabox", "exec", "m_existing"])
            self.assertEqual(stream.call_args.args[0][-2:], ["abc123", mode])
            self.assertEqual(config.args, ("ssh-config", "m_existing"))
        self.assertEqual(list(self.home.glob("*.log")), [])

    @patch("boxctl.machines.cloud")
    def test_repairs_grow_only_smaller_disks(self, cloud):
        self.stream()
        for size in (20, 30, 50, 80):
            with self.subTest(size=size):
                cloud.reset_mock()
                data = self.machine() | {"spec": {"persistentDiskGiB": size}}
                cloud.side_effect = [data] + ([{}, self.machine()] if size < 50 else []) + [{}]
                self.assertEqual(cli.main(["create", "box-2"]), 0, self.err.getvalue())
                resize = [c.args for c in cloud.call_args_list if c.args[0] == "resize"]
                expected = [("resize", "m_existing", "--disk", "50")] if size < 50 else []
                self.assertEqual(resize, expected)

    @patch("boxctl.machines.cloud")
    def test_paused_box_must_wake_successfully_before_growing(self, cloud):
        small = self.machine() | {"spec": {"persistentDiskGiB": 20}}
        paused = small | {"state": "paused"}
        self.stream("FAILED Swap (private)", 1)
        cloud.return_value = paused
        self.assertEqual(cli.main(["create", "box-2"]), 2)
        cloud.assert_called_once_with("get", "box-2")
        cloud.reset_mock()
        self.stream("WARN disk /data (private)\nBox setup complete\n")
        cloud.side_effect = [paused, small, {}, self.machine(), {}]
        self.assertEqual(cli.main(["create", "box-2"]), 0)
        self.assertEqual(
            [c.args[0] for c in cloud.call_args_list], ["get", "get", "resize", "get", "ssh-config"]
        )
        self.assertIn("Low space on /data", self.out.getvalue())
        self.assertNotIn("private", self.out.getvalue() + self.err.getvalue())

    @patch("boxctl.machines.cloud")
    def test_unverified_or_failed_resize_does_not_restart_or_claim_success(self, cloud):
        small = self.machine() | {"spec": {"persistentDiskGiB": 20}}
        for responses in (
            [self.machine() | {"spec": {}}],
            [self.machine() | {"spec": {"persistentDiskGiB": True}}],
            [small, core.Failure("quota")],
            [small, {}, small],
            [small, {}, self.machine() | {"id": "m_other"}],
        ):
            cloud.reset_mock()
            cloud.side_effect = responses
            self.assertEqual(cli.main(["create", "box-2"]), 2)
            self.assertTrue(all(c.args[0] in ("get", "resize") for c in cloud.call_args_list))
        self.configure.assert_not_called()

    @patch("boxctl.machines.cloud")
    def test_no_changes_to_other_or_unready_machines(self, cloud):
        for data in (
            {},
            self.machine("running"),
            self.machine("pending"),
            self.machine() | {"state": "stopped"},
            self.machine() | {"metadata": {"setupStatus": "failed", "setupLog": "unrelated"}},
            self.machine() | {"name": "other"},
            self.machine() | {"id": "invalid"},
            self.machine() | {"template": {"id": "t3"}},
            self.manual() | {"metadata": {"boxctl": "unknown"}},
            self.manual() | {"metadata": {"setupStatus": "pending"}},
            self.manual() | {"template": {"id": "android"}},
            self.manual() | {"metadata": None},
            self.manual() | {"spec": {}},
            self.manual() | {"id": "invalid"},
        ):
            cloud.reset_mock()
            cloud.return_value = data
            with patch("sys.stdin.isatty", return_value=True), patch("builtins.input") as ask:
                self.assertEqual(cli.main(["create", "box-2"]), 2)
                ask.assert_not_called()
            cloud.assert_called_once_with("get", "box-2")
        self.configure.assert_not_called()

    @patch("boxctl.machines.subprocess.run")
    def test_only_a_confirmed_not_found_may_allocate(self, invoke):
        for code, output in ((3, "not_found"), (4, "denied"), (75, "unavailable"), (0, "not_found")):
            invoke.reset_mock()
            invoke.return_value = subprocess.CompletedProcess(
                [], code, json.dumps({"error": {"code": output}})
            )
            self.assertEqual(cli.main(["create", "box-2"]), 2)
            self.assertEqual(invoke.call_count, 1)
        invoke.return_value = subprocess.CompletedProcess([], 4, '{"error":{"code":"not_found"}}')
        self.assertIsNone(machines.cloud("get", "box-2"))

    @patch("boxctl.machines.subprocess.run")
    def test_one_private_log_covers_create_and_remote_failure(self, invoke):
        self.stream(
            "Updating Debian packages\nRun sudo apt-get update\nOK rustup\nUpdating grok\n"
            "FAILED grok (grok exited 1)\nOUTDATED grok (private)\nprivate",
            1,
        )
        invoke.side_effect = [
            subprocess.CompletedProcess([], 4, '{"error":{"code":"not_found"}}'),
            subprocess.CompletedProcess([], 0, json.dumps(self.machine()), "private"),
        ]
        self.assertEqual(cli.main(["create", "box-2"]), 2)
        (log,) = self.home.glob("*.log")
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertIn("cat ", self.err.getvalue())
        self.assertIn(str(log), self.err.getvalue())
        self.assertIn("failed during grok", self.err.getvalue())
        text = log.read_text()
        for stage in (
            "Looking up box-2",
            "Creating box-2",
            "Run sudo apt-get update",
            "OK rustup",
            "FAILED grok exit 1",
            "OUTDATED grok",
        ):
            self.assertIn(stage, text)
        self.assertIn("Updating Debian packages", self.out.getvalue())
        self.assertIn("Updating grok", self.out.getvalue())
        self.assertNotIn("private", text + self.err.getvalue() + self.out.getvalue())
        self.configure.assert_not_called()

    @patch("boxctl.machines.subprocess.run")
    def test_failed_retry_never_creates_or_configures_ssh(self, invoke):
        stream = self.stream("FAILED grok (private)", 1)
        invoke.return_value = subprocess.CompletedProcess([], 0, json.dumps(self.machine()))
        self.assertEqual(cli.main(["create", "box-2"]), 2)
        invoke.assert_called_once()
        self.assertEqual(
            stream.call_args.args[0],
            [
                "instabox",
                "exec",
                "m_existing",
                "--timeout",
                "600",
                "--stdin",
                "--stream",
                "--",
                "bash",
                "-s",
                "--",
                "abc123",
                "retry",
            ],
        )
        self.assertIn("failed during grok", self.err.getvalue())
        self.configure.assert_not_called()

    @patch("boxctl.machines.cloud")
    def test_unpublished_code_never_allocates(self, cloud):
        with patch("boxctl.core.git", side_effect=["local", "remote"]):
            self.assertEqual(cli.main(["create", "box-2"]), 2)
        self.update.side_effect = core.Failure("dirty")
        self.assertEqual(cli.main(["create", "box-2"]), 2)
        cloud.assert_not_called()

    @patch("boxctl.machines.subprocess.run")
    def test_dry_run_has_no_side_effects(self, run):
        self.assertEqual(cli.main(["create", "box-2", "--dry-run"]), 0)
        self.assertIn("instabox resize box-2 --disk 50", self.out.getvalue())
        self.assertIn("confirm once", self.out.getvalue())
        self.assertIn("agent-browser", self.out.getvalue())
        self.preflight.assert_not_called()
        self.configure.assert_not_called()
        self.update.assert_not_called()
        run.assert_not_called()
        self.assertFalse(core.STATE.exists())

    @patch("boxctl.machines.cloud")
    def test_invalid_name_never_updates_or_reaches_cloud(self, cloud):
        self.assertEqual(cli.main(["create", "box;command"]), 2)
        self.update.assert_not_called()
        cloud.assert_not_called()

    @patch("boxctl.machines.cloud")
    def test_alias_conflict_stops_before_billing(self, cloud):
        self.preflight.side_effect = core.Failure("alias taken")
        self.assertEqual(cli.main(["create", "box-2"]), 2)
        cloud.assert_not_called()

    @patch("boxctl.machines.cloud")
    def test_failed_ssh_never_claims_success_or_deletes_the_box(self, cloud):
        self.stream()
        cloud.side_effect = [None, self.machine(), {}]
        self.configure.side_effect = core.Failure("login PATH")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["create", "box-2"]), 2)
        self.assertIn("box-2 exists", err.getvalue())
        self.assertNotIn("Installation and SSH checks passed", self.out.getvalue())
        self.assertEqual(cloud.call_count, 3)

    def test_removed_commands_and_flags_are_not_accepted(self):
        for args in (
            "snapshot build",
            "install",
            "verify",
            "self-update",
            "doctor --online",
            "doctor --auth",
            "create x --snapshot old",
            "update --no-self",
            "update --tools",
            "link-t3 box",
            "ssh-config box",
            "update --profile base",
        ):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                cli.main(args.split())
        self.update.assert_not_called()

    @patch("boxctl.machines.subprocess.run")
    def test_no_unfiltered_cloud_errors(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, "credentials", "credentials")
        with self.assertRaises(core.Failure) as caught:
            machines.cloud("create")
        self.assertNotIn("credentials", str(caught.exception))

    def test_bootstrap_only_updates_a_matching_checkout_and_rechecks_identity(self):
        for revision, seed_state, expected in (
            ("abc123", "", 0),
            ("wrong", "", 1),
            ("abc123", "yes", 1),
        ):
            with (
                self.subTest(revision=revision, seed_state=seed_state),
                tempfile.TemporaryDirectory() as directory,
            ):
                home = Path(directory)
                binary = home / ".local/bin"
                binary.mkdir(parents=True)
                git = binary / "git"
                git.write_text("""#!/bin/bash
set -eu
if [[ "$1" == clone ]]; then
    mkdir -p instabox-setup/bin
    cp "$HOME/stub" instabox-setup/bin/boxctl
else
    [[ "$*" == 'rev-parse HEAD' ]]
    echo abc123
fi
""")
                git.chmod(0o755)
                stub = home / "stub"
                stub.write_text("""#!/bin/bash
set -eu
[[ "$*" == update ]]
touch "$HOME/updated"
if [[ -n "$SEED_STATE" ]]; then mkdir -p "$HOME/.t3/userdata"; fi
""")
                stub.chmod(0o755)
                result = subprocess.run(
                    ["/bin/bash", isolated_bootstrap(home), revision],
                    cwd=home,
                    capture_output=True,
                    env={
                        "HOME": directory,
                        "PATH": str(binary),
                        "SEED_STATE": seed_state,
                        "GIT_ALLOW_PROTOCOL": "",
                    },
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual((home / "updated").exists(), revision == "abc123")

    def bootstrap_repo(self, *, clone=True):
        home = self.home.resolve()
        repo = home / "source" / "instabox-setup"
        checkout = home / "instabox-setup"
        env = {
            "HOME": str(home), "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
        }
        script = isolated_bootstrap(home)
        script.write_text(
            script.read_text().replace("https://github.com/jonikanerva/instabox-setup.git", str(repo))
        )

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                env=env,
                cwd=home,
                stderr=subprocess.PIPE,
                text=True,
            ).strip()

        git("init", "-b", "main", repo)
        (repo / "bin").mkdir()
        stub = repo / "bin/boxctl"
        stub.write_text("#!/bin/bash\nexit 99\n")
        stub.chmod(0o755)
        git("-C", repo, "add", "bin/boxctl")
        git("-C", repo, "commit", "-m", "old")
        if clone:
            git("clone", repo, checkout)
        stub.write_text('#!/bin/bash\nset -eu\necho "$BOXCTL_PROVISION $1" >> "$HOME/attempts"\n')
        git("-C", repo, "commit", "-am", "fixed")
        head = git("-C", repo, "rev-parse", "HEAD")

        def resume(revision=head, mode="existing"):
            return subprocess.run(
                ["/bin/bash", "-s", "--", revision, mode],
                input=script.read_text(),
                cwd=home,
                env=env,
                text=True,
                capture_output=True,
            )

        return git, resume, checkout

    def test_manual_bootstrap_keeps_existing_state_without_a_provisioned_marker(self):
        git, resume, checkout = self.bootstrap_repo(clone=False)
        binary = self.home / ".local/bin"
        binary.mkdir(parents=True)
        # No host OS, sudo access or real provider state is needed.
        python = binary / "python3"
        sudo = binary / "sudo"
        python.write_text('#!/bin/sh\nexit 1\n')
        sudo.write_text('#!/bin/sh\ntest "$*" = "-n true"\n')
        for path in (python, sudo):
            path.chmod(0o755)
        saved = [
            self.home / ".t3/userdata/statev2.sqlite", self.home / ".codex/auth.json",
            self.home / ".config/gh/hosts.yml", self.home / "project/local-edit",
        ]
        for path in saved:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("keep")
        refused = resume(mode="manual")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("FAILED Guest prerequisites", refused.stderr)
        self.assertFalse(checkout.exists())
        python.write_text('#!/bin/sh\ntest "$1" = -I && test "$2" = -c\n')
        for mode in ("new", "retry", "existing"):
            self.assertNotEqual(resume(mode=mode).returncode, 0)
            self.assertFalse(checkout.exists())
        result = resume(mode="manual")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Clone instabox-setup", result.stdout)
        dirty = checkout / "local"
        dirty.write_text("keep")
        self.assertNotEqual(resume(mode="manual").returncode, 0)
        self.assertEqual(dirty.read_text(), "keep")
        dirty.unlink()
        original = git("-C", checkout, "remote", "get-url", "origin")
        git("-C", checkout, "remote", "set-url", "origin", str(self.home / "other"))
        self.assertNotEqual(resume(mode="manual").returncode, 0)
        git("-C", checkout, "remote", "set-url", "origin", original)
        result = resume(mode="manual")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Check existing checkout", result.stdout)
        self.assertEqual((self.home / "attempts").read_text().splitlines(), ["manual update"] * 2)
        for path in saved:
            self.assertEqual(path.read_text(), "keep")

    def test_resume_fast_forwards_a_clean_checkout_and_preserves_later_sign_ins(self):
        git, resume, checkout = self.bootstrap_repo()
        home = self.home.resolve()
        before = git("-C", checkout, "rev-parse", "HEAD")
        git("-C", checkout, "config", "status.showUntrackedFiles", "no")
        dirty = checkout / "keep"
        dirty.write_text("local edits")
        self.assertNotEqual(resume().returncode, 0)
        self.assertEqual(dirty.read_text(), "local edits")
        dirty.unlink()
        git("-C", checkout, "switch", "-c", "local")
        self.assertNotEqual(resume().returncode, 0)
        git("-C", checkout, "switch", "main")
        self.assertNotEqual(resume(before).returncode, 0)
        self.assertEqual(git("-C", checkout, "rev-parse", "HEAD"), before)
        self.assertFalse((home / "attempts").exists())
        result = resume()
        self.assertEqual(result.returncode, 0, result.stderr)
        state = home / ".t3/userdata"
        state.mkdir(parents=True)
        self.assertEqual(resume().returncode, 0)
        self.assertTrue(state.is_dir())
        self.assertEqual((home / "attempts").read_text().splitlines(), ["existing update"] * 2)
        if (home / ".profile").exists():
            self.assertEqual((home / ".profile").read_text().count(".local/bin"), 1)

    def test_fresh_machine_guard_precedes_git_and_setup(self):
        for artifact in (
            ".t3/userdata",
            ".t3-instabox",
            ".codex/auth.json",
            ".config/gh/hosts.yml",
            "etc/systemd/system/t3-instabox.service",
        ):
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                location = home / artifact
                location.parent.mkdir(parents=True, exist_ok=True)
                location.touch()
                git = home / ".local/bin/git"
                git.parent.mkdir(parents=True)
                git.write_text("#!/bin/sh\nexit 77\n")
                git.chmod(0o755)
                result = subprocess.run(
                    ["/bin/bash", isolated_bootstrap(home)],
                    cwd=home,
                    env={"HOME": directory, "PATH": directory, "GIT_ALLOW_PROTOCOL": ""},
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("clean machine", result.stderr)
                self.assertFalse((home / "instabox-setup").exists())


class CommandSmokeTest(unittest.TestCase):
    def test_symlink_resolves_repo_and_help_works_outside_checkout(self):
        with tempfile.TemporaryDirectory() as home:
            link = Path(home) / "boxctl"
            link.symlink_to(core.ROOT / "bin/boxctl")
            result = subprocess.run(
                [link, "--help"],
                cwd=home,
                capture_output=True,
                env=dict(os.environ, HOME=home),
                text=True,
                check=True,
            )
            self.assertIn("doctor", result.stdout)
            self.assertEqual(list(Path(home).iterdir()), [link])
