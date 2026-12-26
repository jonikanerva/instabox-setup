"""Local health checks. Only explicit release and sign-in probes need the network."""

import json
import re
import shutil
import tempfile
import time
import tomllib
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path

from . import core

APT_STAMP = core.HOME / ".local/state/boxctl/apt-success"


@dataclass
class Check:
    name: str
    status: str
    detail: str
    version: str | None = None
    latest: str | None = None
    path: str | None = None


def apt_candidates():
    """Read APT's existing indexes. Never acquire a package manager lock."""
    data = core.output(
        "apt-get",
        "-s",
        "-o",
        "Debug::NoLocking=true",
        "-o",
        "Dir::Cache::pkgcache=",
        "-o",
        "Dir::Cache::srcpkgcache=",
        "upgrade",
        timeout=40,
    )
    if data is None:
        return None
    return dict(re.findall(r"^Inst (\S+?)(?::\w+)? \[[^\]]+\] \((\S+)", data, re.M))


def packages(profile, verify):
    installed = core.package_versions()
    if installed is None:
        yield Check("dpkg", "UNKNOWN", "could not read installed packages")
        return
    upgrades = None if verify else apt_candidates()
    if not verify:
        stamps = [APT_STAMP, Path("/var/lib/apt/periodic/update-success-stamp")]
        last = max((p.stat().st_mtime for p in stamps if p.is_file()), default=0)
        if not 0 <= time.time() - last < 86400:
            yield Check("APT indexes", "UNKNOWN", "no confirmed refresh in the last 24 hours")
        if upgrades is None:
            yield Check("APT updates", "UNKNOWN", "simulation failed")
        else:
            yield Check(
                "APT updates",
                "OUTDATED" if upgrades else "OK",
                f"{len(upgrades)} upgrade(s) in the local indexes",
            )
    for package, command in profile.packages.items():
        version = installed.get(package)
        latest = (upgrades or {}).get(package)
        path = core.binary(command) if command else None
        if not version:
            status, detail = "MISSING", "Debian package"
        elif command and not path:
            status, detail = "BROKEN", f"{command} missing from PATH"
        elif latest:
            status, detail = "OUTDATED", "APT candidate"
        else:
            status, detail = "OK", "installed"
        yield Check(package, status, detail, version, latest, path)


def release(name, method):
    """Read only public release metadata. A failed lookup is never a clean bill of health."""
    feeds = {
        "grok": ("https://x.ai/cli/unified/latest", None),
        "agy": (
            "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/"
            "manifests/linux_amd64.json",
            "version",
        ),
        "mise": ("https://api.github.com/repos/jdx/mise/releases/latest", "tag_name"),
        "t3": ("https://api.github.com/repos/pingdotgg/t3code/releases/latest", "tag_name"),
        "rustup": ("https://static.rust-lang.org/rustup/release-stable.toml", "toml"),
        "instabox": ("https://registry.npmjs.org/instabox/latest", "version"),
    }
    if method.startswith("npm:"):
        package = method[4:].replace("/", "%2f")
        url, field = f"https://registry.npmjs.org/{package}/latest", "version"
    elif name in feeds:
        url, field = feeds[name]
    else:
        return None
    try:
        with urllib.request.urlopen(url, timeout=8) as response:
            body = response.read(2_000_000).decode()
        if field == "toml":
            value = tomllib.loads(body)["version"]
        else:
            value = json.loads(body)[field] if field else body.strip()
        match = core.VERSION.fullmatch(value)
        return match[1] if match else None
    except (OSError, ValueError, KeyError, TypeError, HTTPException):
        return None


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


def tool_check(name, method, online):
    path = core.binary(name)
    if not path:
        return Check(name, "MISSING", "command not found")
    version = version_of(name, path)
    if not version:
        return Check(name, "BROKEN", "version probe failed", path=path)
    latest = None
    status, detail = "OK", "version detected"
    if name == "grok" and int(version.split(".")[0]) < 2:
        status, detail = "OUTDATED", "unified Grok Build required"
    if name in ("node", "npm"):
        detail = "image runtime"
    elif online:
        latest = release(name, method)
        if not latest and status == "OK":
            status, detail = "UNKNOWN", "release lookup failed"
        elif latest and tuple(map(int, latest.split("."))) > tuple(map(int, version.split("."))):
            status, detail = "OUTDATED", "new release"
    return Check(name, status, detail, version, latest, path)


def check_auth(name):
    commands = {
        "gh": ("auth", "status", "--hostname", "github.com", "--active"),
        "railway": ("whoami", "--json"),
        "neon": ("me", "--output", "json"),
    }
    # Do not print account names, URLs, service errors or authorization headers.
    result = core.probe(name, *commands[name], timeout=15)
    if result is not None:
        combined = (result.stdout + result.stderr).lower()
        if any(
            msg in combined
            for msg in (
                "not logged",
                "not signed in",
                "unauthorized",
                "please login",
                "please log in",
                "invalid token",
            )
        ):
            return Check(f"{name} auth", "AUTH_REQUIRED", "sign in separately")
        if result.returncode == 0:
            return Check(f"{name} auth", "OK", "signed in")
    return Check(f"{name} auth", "UNKNOWN", "could not verify sign-in")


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
    states = []
    for flags, unit in ((("--user",), "t3code.service"), ((), "t3-instabox.service")):
        result = core.probe("systemctl", *flags, "is-active", unit)
        states.append(result.stdout.strip() if result is not None else "unknown")
    if states.count("active") == 2:
        yield Check("T3 service", "BROKEN", "two active services, review manually")
    elif "unknown" in states or not all(s in ("active", "inactive", "failed") for s in states):
        yield Check("T3 service", "UNKNOWN", "service status unavailable")
    elif "active" not in states:
        yield Check("T3 service", "AUTH_REQUIRED", "set up T3 Connect on this machine")
    elif states[0] != "active":
        yield Check("T3 service", "UNKNOWN", "only the separate InstaBox integration is active")
    else:
        # Never run a T3 setup command or initialize a new home to inspect it.
        try:
            config = json.loads(core.output("t3", "status", "--json") or "{}")["connect"]
            connected = config["enabled"] and not config.get("revoked")
        except (KeyError, TypeError, ValueError):
            yield Check("T3 service", "UNKNOWN", "could not inspect T3 Connect")
        else:
            yield Check(
                "T3 service",
                "OK" if connected else "AUTH_REQUIRED",
                "Connect enabled" if connected else "sign in to T3 Connect",
            )


def checkouts(verify):
    for name, path in ((core.REPO, core.ROOT), ("agent-setup", core.AGENTS)):
        if not path.is_dir():
            yield Check(name, "MISSING", "checkout not found", path=str(path))
            continue
        issue = core.repository_issue(path, name)
        version = core.git(path, "rev-parse", "--short", "HEAD")
        if issue:
            yield Check(name, "UNKNOWN", issue, version, path=str(path))
        elif (
            not verify and core.git(path, "merge-base", "--is-ancestor", "HEAD", "origin/main") is None
        ):
            yield Check(
                name, "UNKNOWN", "local commits or missing origin/main", version, path=str(path)
            )
        elif not verify and core.git(path, "rev-parse", "HEAD") != core.git(
            path, "rev-parse", "origin/main"
        ):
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


def inspect(profile, *, verify=False, online=False, auth=False):
    if not core.supported():
        return [Check("platform", "BROKEN", " ".join(core.host()) + " (requires Debian 13 amd64)")]
    rows = [Check("platform", "OK", " ".join(core.host()))]
    for path in dict.fromkeys([Path("/"), Path("/data") if Path("/data").is_dir() else core.HOME]):
        free = shutil.disk_usage(path).free / 2**30
        rows.append(Check(f"disk {path}", "OK" if free >= 1 else "BROKEN", f"{free:.1f} GiB free"))
    rows.extend(packages(profile, verify))
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows.extend(pool.map(lambda item: tool_check(*item, online), profile.tools.items()))
    rows.extend(services(profile))
    rows.extend(checkouts(verify))
    if auth:
        for name in ("gh", "railway", "neon"):
            if core.binary(name) and (name == "gh" or name in profile.tools):
                rows.append(check_auth(name))
    return rows


def report(rows, profile, as_json):
    issues = [r for r in rows if r.status != "OK"]
    if as_json:
        print(
            json.dumps(
                {"profile": profile.name, "ok": not issues, "checks": [asdict(r) for r in rows]},
                indent=2,
            )
        )
    else:
        print(f"boxctl / {profile.name}")
        for row in rows:
            info = row.version or ""
            if row.latest and row.status == "OUTDATED":
                info += f" -> {row.latest}"
            if row.path:
                info += f"  {row.path}"
            print(f"{row.status:14} {row.name:25} {info:24}  {row.detail}".rstrip())
        print(f"{len(rows)} checks, {len(issues)} need attention")
    return int(bool(issues))
