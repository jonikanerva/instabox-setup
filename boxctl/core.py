"""Shared configuration, platform detection and bounded subprocess probes."""

import os
import platform
import re
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
LOCAL_BIN = HOME / ".local/bin"
AGENTS = HOME / "agent-setup"
OWNER = "jonikanerva"
REPO = "instabox-setup"
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+){0,2})(?![\d.])")


class Failure(Exception):
    """A user-facing error. Do not include subprocess output or credentials."""


@dataclass(frozen=True)
class Profile:
    name: str
    packages: dict[str, str]
    tools: dict[str, str]
    snapshot: str | None = None


def profile(name):
    if name not in ("base", "web"):
        raise Failure("Unknown profile")
    packages, tools = {}, {}
    for layer in ["base"] if name == "base" else ["base", "web"]:
        with (ROOT / "profiles" / f"{layer}.toml").open("rb") as source:
            config = tomllib.load(source)
        packages.update(config["packages"])
        tools.update(config["tools"])
    return Profile(name, packages, tools, config.get("snapshot"))


def host():
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        release = {}
    return (release.get("ID", platform.system()), release.get("VERSION_ID", "?"), platform.machine())


def supported():
    return host() == ("debian", "13", "x86_64")


def probe(*args, cwd=HOME, timeout=8, extra=None):
    """Run without a terminal. Callers must allow-list any text they print."""
    env = dict(
        os.environ,
        LC_ALL="C",
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        INSTABOX_NO_UPDATE_CHECK="1",
        GH_NO_UPDATE_NOTIFIER="1",
        MISE_AUTO_INSTALL="false",
        MISE_OFFLINE="true",
        NO_COLOR="1",
        CI="1",
        DO_NOT_TRACK="1",
    )
    env.update(extra or {})
    try:
        return subprocess.run(
            args,
            env=env,
            cwd=cwd,
            timeout=timeout,
            text=True,
            errors="replace",
            capture_output=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def output(*args, **kwargs):
    result = probe(*args, **kwargs)
    if result is not None and result.returncode == 0:
        return result.stdout.strip()
    return None


def git(path, *args):
    return output("git", "-C", str(path), *args, timeout=60)


def repository_issue(path, name):
    """Only operate on the expected clone, never an enclosing project."""
    top = git(path, "rev-parse", "--show-toplevel")
    if not top or Path(top).resolve() != path.resolve():
        return "expected a Git checkout"
    url = git(path, "remote", "get-url", "origin")
    allowed = (
        f"https://github.com/{OWNER}/{name}",
        f"git@github.com:{OWNER}/{name}",
        f"ssh://git@github.com/{OWNER}/{name}",
    )
    if not url or url.removesuffix(".git") not in allowed:
        return "unexpected origin"
    if git(path, "branch", "--show-current") != "main":
        return "checkout is not on main"
    if git(path, "status", "--porcelain", "--untracked-files=normal") != "":
        return "local changes or unreadable checkout"
    return None


def binary(name):
    # Never let a project's mise shims select the runtime for global npm tools.
    system = Path("/usr/local/bin") / name
    if name in ("node", "npm", "rustup") and system.is_file() and os.access(system, os.X_OK):
        return str(system)
    return shutil.which(name)


def package_versions():
    result = output("dpkg-query", "-W", "-f=${Package}\\t${db:Status-Status}\\t${Version}\\n")
    if result is None:
        return None
    versions = {}
    for line in result.splitlines():
        fields = line.split("\t")
        if len(fields) == 3 and fields[1] == "installed":
            versions[fields[0]] = fields[2]
    return versions


def expected_links():
    yield LOCAL_BIN / "boxctl", ROOT / "bin/boxctl"
    for folder, pattern, dest in (
        ("template/.claude/agents", "*.md", ".claude/agents"),
        ("template/.codex/agents", "*.toml", ".codex/agents"),
        ("template/.claude/skills", "*", ".claude/skills"),
        ("template/.agents/skills", "*", ".agents/skills"),
        ("global/skills", "*", ".claude/skills"),
        ("global/skills", "*", ".agents/skills"),
    ):
        for source in sorted((AGENTS / folder).glob(pattern)):
            if pattern != "*" or source.is_dir():
                yield HOME / dest / source.name, source
