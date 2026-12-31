"""Local installation checks shared by doctor and update, and readiness reporting."""

import json
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from . import clean, core, prompt, storage, terminal


@dataclass
class Check:
    name: str
    status: str
    detail: str
    version: str | None = None
    path: str | None = None
    required: bool = True


def packages(profile):
    installed = core.package_versions()
    if installed is None:
        yield Check("dpkg", "UNKNOWN", "could not read installed packages")
        return
    for package, command in profile.packages.items():
        version = installed.get(package)
        path = core.binary(command) if command else None
        if not version:
            status, detail = "MISSING", "Debian package"
        elif command and not path:
            status, detail = "BROKEN", f"{command} missing from PATH"
        else:
            status, detail = "OK", "installed"
        yield Check(package, status, detail, version, path)


def version_of(name, path):
    # Keep first-run caches and provider state out of the user's home.
    with tempfile.TemporaryDirectory(prefix="boxctl-version-") as scratch:
        env = {
            k: scratch
            for k in (
                "HOME",
                "XDG_CONFIG_HOME",
                "XDG_DATA_HOME",
                "XDG_CACHE_HOME",
                "XDG_STATE_HOME",
                "T3CODE_HOME",
                "CODEX_HOME",
                "CLAUDE_CONFIG_DIR",
                "GROK_HOME",
            )
        }
        env.update(PATH="/usr/local/bin:/usr/bin:/bin", npm_config_cache=scratch)
        # A pre-existing Instabox Neon shim resolves its install relative to HOME.
        if name == "neon" and Path(path) == core.LOCAL_BIN / "neon":
            neon_dir = core.HOME / ".local/share/neon-cli"
            if neon_dir.is_dir():
                dest = Path(scratch) / ".local/share/neon-cli"
                dest.parent.mkdir(parents=True)
                dest.symlink_to(neon_dir)
        result = core.probe(path, "--version", cwd=scratch, extra=env, timeout=15)
        if result is None or result.returncode:
            return None
        match = core.VERSION.search(result.stdout or result.stderr)
        return match[1] if match else None


def tool_check(name):
    path = core.binary(name)
    if not path:
        return Check(name, "MISSING", "command not found")
    version = version_of(name, path)
    if not version:
        return Check(name, "BROKEN", "version probe failed", path=path)
    status, detail = "OK", "version detected"
    if name == "grok" and int(version.split(".")[0]) < 2:
        status, detail = "OUTDATED", "unified Grok Build required"
    if name in ("node", "npm"):
        detail = "image runtime"
    return Check(name, status, detail, version, path)


def services(profile):
    if "docker-ce" in profile.packages:
        for name, args in (
            ("Docker daemon", ("info", "--format", "{{.ServerVersion}}")),
            ("Docker Compose", ("compose", "version", "--short")),
        ):
            data = core.output("docker", *args)
            match = core.VERSION.search(data or "")
            yield Check(
                name,
                "OK" if match else "BROKEN",
                "available" if match else "check Docker and user access",
                match[1] if match else None,
            )
    # Desktop SSH requires no guest service. Only flag an actual conflict on older machines.
    if core.output("systemctl", "is-active", "t3-instabox.service") == "active":
        if core.output("systemctl", "--user", "is-active", "t3code.service") == "active":
            yield Check("T3 service", "BROKEN", "two active T3 services, review manually")
        else:
            yield Check("T3 service", "OK", "separate InstaBox integration active")


def checkouts():
    for name, path in ((core.REPO, core.ROOT), ("agent-setup", core.AGENTS)):
        if not path.is_dir():
            yield Check(name, "MISSING", "checkout not found", path=str(path))
            continue
        issue = core.repository_issue(path, name)
        version = core.git(path, "rev-parse", "--short", "HEAD")
        if issue:
            yield Check(name, "UNKNOWN", issue, version, path=str(path))
        elif core.git(path, "merge-base", "--is-ancestor", "HEAD", "origin/main") is None:
            yield Check(
                name, "UNKNOWN", "local commits or missing origin/main", version, path=str(path)
            )
        elif core.git(path, "rev-parse", "HEAD") != core.git(path, "rev-parse", "origin/main"):
            yield Check(name, "OUTDATED", "behind last fetched origin/main", version, path=str(path))
        else:
            yield Check(name, "OK", "clean checkout", version, path=str(path))
    for dest, target in core.expected_links():
        if not dest.is_symlink() or not target.exists() or dest.resolve() != target.resolve():
            status = "BROKEN" if dest.exists() or dest.is_symlink() else "MISSING"
            yield Check(f"link {dest.relative_to(core.HOME)}", status, "check symlink target")
    command = shutil.which("boxctl")
    if command is None:
        yield Check("boxctl PATH", "MISSING", "add ~/.local/bin to PATH")
    elif Path(command).resolve() != (core.ROOT / "bin/boxctl").resolve():
        yield Check("boxctl PATH", "BROKEN", "another boxctl takes precedence")


def disk_check(path):
    free = shutil.disk_usage(path).free / storage.GIB
    data = path != Path("/")
    status = "OK"
    detail = f"{free:.1f} GiB free"
    if free < (8 if data else 2):
        status = "BROKEN" if free < 1 else "WARN"
        detail += ". Run boxctl clean --dry-run" if data else ". Check system disk usage"
    return Check(f"disk {path}", status, detail, required=status != "WARN")


def temp_check(path):
    """A full memory-backed /tmp fails builds while the disks still have room."""
    usage = shutil.disk_usage(path)
    share = usage.used * 100 // max(usage.total, 1)
    if share < 80:
        return Check(f"disk {path}", "OK", f"{share}% used")
    return Check(f"disk {path}", "WARN", f"{share}% used. Run boxctl clean --dry-run", required=False)


def inspect(profile):
    if not core.supported():
        return [Check("platform", "BROKEN", " ".join(core.host()) + " (requires Debian 13 amd64)")]
    rows = [Check("platform", "OK", " ".join(core.host()))]
    for path in dict.fromkeys([Path("/"), Path("/data") if Path("/data").is_dir() else core.HOME]):
        rows.append(disk_check(path))
    if clean.TMP.is_mount():
        rows.append(temp_check(clean.TMP))
    if storage.stock_swap():
        rows.append(Check("Swap", "OUTDATED", "4 GiB stock swap. Run boxctl update"))
    if any(storage.missing_defaults()):
        rows.append(Check("Build defaults", "MISSING", "run boxctl update"))
    if prompt.missing():
        rows.append(Check("Shell prompt", "MISSING", "run boxctl update"))
    rows.extend(packages(profile))
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows.extend(pool.map(tool_check, profile.tools))
    rows.extend(services(profile))
    rows.extend(checkouts())
    return rows


def report(installation, sign_ins, profile, as_json):
    rows = installation + sign_ins
    issues = [r for r in rows if r.required and r.status != "OK"]
    if as_json:
        print(
            json.dumps(
                {"profile": profile.name, "ok": not issues, "checks": [asdict(r) for r in rows]},
                indent=2,
            )
        )
    else:
        terminal.summary(installation, sign_ins, not issues, profile)
    return int(bool(issues))
