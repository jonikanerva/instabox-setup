import io
import json
import os
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from boxctl import cli, core, doctor, maintenance, storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.home / "data"
        self.data.mkdir()
        self.enterContext(patch.object(core, "HOME", self.home))
        self.enterContext(patch.object(storage, "DATA", self.data))
        for name in ("SWAPS", "MEMINFO", "NO_SWAP"):
            self.enterContext(patch.object(storage, name, self.home / name))
        self.run = Mock(dry=False, errors=[])

    def test_build_defaults_apply_once_and_leave_project_settings_alone(self):
        project = self.home / "app"
        (project / ".cargo").mkdir(parents=True)
        local = project / ".cargo/config.toml"
        local.write_text("[build]\nincremental = true\n")
        storage.configure_builds(self.run)
        cargo = self.home / ".cargo/config.toml"
        pnpm = self.home / ".config/pnpm/config.yaml"
        self.assertFalse(tomllib.loads(cargo.read_text())["build"]["incremental"])
        self.assertEqual(pnpm.read_text(), f'storeDir: "{self.home}/.local/share/pnpm/store"\n')
        self.assertTrue(tomllib.loads(local.read_text())["build"]["incremental"])
        self.assertEqual(list(storage.missing_defaults()), [])
        cargo.write_text("custom")
        pnpm.write_text("custom")
        storage.configure_builds(self.run)
        self.assertEqual((cargo.read_text(), pnpm.read_text()), ("custom", "custom"))

    def test_preserve_legacy_cargo_and_linked_config(self):
        (self.home / ".cargo").mkdir()
        (self.home / ".cargo/config").touch()
        (self.home / ".config").symlink_to(self.data)
        self.assertEqual(list(storage.missing_defaults()), [])
        storage.configure_builds(self.run)
        self.assertFalse((self.home / ".cargo/config.toml").exists())
        self.assertFalse((self.data / "pnpm").exists())

    def test_dry_run_never_allocates_or_runs_system_commands(self):
        self.run.dry = True
        storage.configure_builds(self.run)
        storage.configure_swap(self.run)
        self.run.command.assert_not_called()
        self.assertEqual(list(self.home.iterdir()), [self.data])
        self.assertEqual(list(self.data.iterdir()), [])

    def simulated_swap(self, fail=None):
        # Use tiny real files. Substitute only root ownership, size units and commands.
        self.enterContext(patch("boxctl.storage.shutil.disk_usage", return_value=Mock(free=2**31)))
        self.path = self.data / "swapfile"
        self.path.write_bytes(b"S" * 4096)
        self.path.chmod(0o600)
        self.marker = self.data / ".instabox-swapfile"
        self.marker.write_text(f"{self.path} {4 * storage.GIB}\n")
        original = Path.lstat

        def root_info(path):
            info = original(path)
            if path in (self.path, self.marker):
                values = list(info)
                values[4] = 0
                if path == self.path:
                    values[6] *= 1024**2
                return os.stat_result(values)
            return info

        self.enterContext(patch.object(Path, "lstat", root_info))
        storage.SWAPS.write_text(f"Filename Type Size Used Priority\n{self.path} file 4092 125 -2\n")
        storage.MEMINFO.write_text("MemAvailable:  1048576 kB\n")
        self.active = True
        self.commands = []

        def simulate(*args):
            tool = Path(args[2] if args[0] == "sudo" else args[0]).name
            self.commands.append(tool)
            if tool == fail and self.commands.count(tool) == 1:
                raise core.Failure("simulated failure")
            if tool == "mkswap":
                self.assertEqual(args[1:4], ("--file", "--size", "1G"))
                args[-1].write_bytes(b"N" * 1024)
                args[-1].chmod(0o600)
            elif tool == "swapoff":
                self.assertEqual(args[-1], self.path)
                self.active = False
            elif tool == "swapon":
                self.assertEqual(args[-1], self.path)
                self.assertTrue(self.path.exists())
                self.active = True
            else:
                self.assertEqual(tool, "chown")

        self.run.command.side_effect = simulate

    def test_swap_replacement_and_idempotence(self):
        self.simulated_swap()
        self.assertTrue(storage.stock_swap())
        storage.configure_swap(self.run)
        storage.configure_swap(self.run)
        self.assertTrue(self.active)
        self.assertEqual(self.commands, ["mkswap", "chown", "swapoff", "swapon"])
        self.assertEqual(self.path.read_bytes(), b"N" * 1024)
        self.assertEqual(set(self.data.iterdir()), {self.path, self.marker})

    def test_failed_activation_restores_and_reactivates_original(self):
        self.simulated_swap("swapon")
        with self.assertRaises(core.Failure):
            storage.configure_swap(self.run)
        self.assertTrue(self.active)
        self.assertEqual(self.commands[-2:], ["swapon", "swapon"])
        self.assertEqual(self.path.read_bytes(), b"S" * 4096)
        self.assertEqual(set(self.data.iterdir()), {self.path, self.marker})

    def test_failed_swapoff_and_low_memory_preserve_original(self):
        self.simulated_swap("swapoff")
        with self.assertRaises(core.Failure):
            storage.configure_swap(self.run)
        storage.MEMINFO.write_text("MemAvailable:  1024 kB\n")
        with self.assertRaisesRegex(core.Failure, "memory"):
            storage.configure_swap(self.run)
        self.assertTrue(self.active)
        self.assertEqual(self.commands.count("swapoff"), 1)
        self.assertEqual(self.path.read_bytes(), b"S" * 4096)
        self.assertEqual(set(self.data.iterdir()), {self.path, self.marker})

    def test_capacity_checks_do_not_disable_swap(self):
        self.simulated_swap()
        with patch("boxctl.storage.shutil.disk_usage", return_value=Mock(free=storage.GIB)):
            with self.assertRaisesRegex(core.Failure, "free"):
                storage.configure_swap(self.run)
            self.run.command.assert_not_called()
        storage.SWAPS.write_text(f"{self.path} file 4194300 1048576 -2\n")
        storage.MEMINFO.write_text("MemAvailable:  3000000 kB\n")
        with self.assertRaisesRegex(core.Failure, "memory"):
            storage.configure_swap(self.run)
        self.assertNotIn("swapoff", self.commands)
        self.assertEqual(self.path.read_bytes(), b"S" * 4096)

    def test_custom_disabled_inactive_and_linked_swap_left_alone(self):
        self.simulated_swap()
        storage.NO_SWAP.touch()
        storage.configure_swap(self.run)
        storage.NO_SWAP.unlink()
        self.marker.write_text("other")
        storage.configure_swap(self.run)
        self.marker.write_text(f"{self.path} {4 * storage.GIB}\n")
        self.path.chmod(0o644)
        storage.configure_swap(self.run)
        self.path.chmod(0o600)
        swaps = storage.SWAPS.read_text()
        storage.SWAPS.write_text("")
        storage.configure_swap(self.run)
        storage.SWAPS.write_text(swaps)
        self.path.rename(self.data / "custom")
        self.path.symlink_to(self.data / "custom")
        storage.configure_swap(self.run)
        self.run.command.assert_not_called()

    @patch("boxctl.doctor.shutil.disk_usage")
    def test_warning_is_visible_without_blocking_readiness(self, usage):
        for path, limit in ((Path("/"), 2), (self.data, 8)):
            for free, status in ((0.5, "BROKEN"), (1, "WARN"), (limit - 0.1, "WARN"), (limit, "OK")):
                usage.return_value.free = int(free * storage.GIB)
                row = doctor.disk_check(path)
                self.assertEqual(row.status, status)
                self.assertEqual(row.required, status != "WARN")
        for used, status in ((79, "OK"), (80, "WARN"), (100, "WARN")):
            usage.return_value.used, usage.return_value.total = used, 100
            row = doctor.temp_check(Path("/tmp"))
            self.assertEqual((row.status, row.required), (status, status != "WARN"))
        usage.return_value.free = 5 * storage.GIB
        warning = doctor.disk_check(self.data)
        profile = core.profile("web")
        for as_json in (True, False):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(doctor.report([warning], [], profile, as_json), 0)
            self.assertIn("boxctl clean --dry-run", out.getvalue())
            if as_json:
                self.assertTrue(json.loads(out.getvalue())["ok"])
            else:
                self.assertIn("WARN", out.getvalue())
                self.assertIn("Ready", out.getvalue())
        with (
            patch("boxctl.doctor.inspect", return_value=[warning]),
            patch.dict(os.environ, BOXCTL_PROVISION="retry"),
        ):
            self.assertEqual(cli.update(self.run), 0)
            self.run.step.assert_not_called()

    @patch.dict(os.environ, BOXCTL_PROVISION="retry")
    @patch("boxctl.doctor.inspect")
    def test_retry_repairs_only_missing_defaults_and_stock_swap(self, inspect):
        inspect.return_value = [
            doctor.Check("Swap", "OUTDATED", "stock"),
            doctor.Check("Build defaults", "MISSING", "defaults"),
        ]
        maintenance.apply(self.run, core.profile("web"))
        self.assertEqual([c.args for c in self.run.step.call_args_list], [
            ("Swap", storage.configure_swap),
            ("Build defaults", storage.configure_builds),
        ])
