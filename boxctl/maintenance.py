"""Fallible maintenance steps. Plan first, then change only the selected scope."""

import contextlib
import fcntl
import os
import shlex
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import core, doctor
from .core import Failure

AGENT_TOOLS = {"agy", "claude", "codex", "grok", "t3"}
VENDOR = {
    "agy": "https://antigravity.google/cli/install.sh",
    "grok": "https://x.ai/cli/unified/install.sh",
    "mise": "https://mise.run",
    "rustup": "https://sh.rustup.rs",
    "t3": "https://t3.codes/install.sh",
}
UPDATES = {
    "agy": ["update"],
    "grok": ["update"],
    "mise": ["self-update", "--yes", "--no-plugins"],
    "rustup": ["self", "update"],
    "instabox": ["update"],
}


@contextlib.contextmanager
def lock(directory):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "maintenance.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("Another boxctl operation is in progress") from None
        yield


class Run:
    def __init__(self, dry):
        self.dry = dry
        self.errors = []

    def note(self, text):
        print(("PLAN " if self.dry else "") + text, flush=True)
        if not self.dry:
            with (doctor.APT_STAMP.parent / "maintenance.log").open("a") as log:
                log.write(f"{datetime.now(UTC).isoformat()} {text}\n")

    def step(self, title, function, *args):
        try:
            self.note(title)
            function(self, *args)
        except (Failure, OSError) as exc:
            reason = str(exc) if isinstance(exc, Failure) else type(exc).__name__
            self.errors.append(title)
            self.note(f"FAILED {title} ({reason})")

    def command(self, *args, env=None, timeout=1200):
        if self.dry:
            print(f"  {shlex.join(map(str, args))}")
            return
        try:
            process = subprocess.run(
                args,
                cwd=core.HOME,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise Failure(f"{Path(args[0]).name} timed out") from None
        if process.returncode:
            raise Failure(f"{Path(args[0]).name} exited {process.returncode}")


def update_checkout(run, path, name):
    issue = core.repository_issue(path, name)
    if issue:
        raise Failure(f"{name} left alone ({issue})")
    if run.dry:
        run.note(f"Fast-forward {name} from origin/main")
        return False
    old = core.git(path, "rev-parse", "HEAD")
    if (
        core.git(path, "fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
        is None
    ):
        raise Failure(f"could not fetch {name}")
    new = core.git(path, "rev-parse", "origin/main")
    if not new or not old or core.git(path, "merge-base", "--is-ancestor", old, new) is None:
        raise Failure(f"{name} has local commits or diverged history")
    if old == new:
        return False
    if core.repository_issue(path, name) or core.git(path, "merge", "--ff-only", new) is None:
        raise Failure(f"could not fast-forward {name}")
    run.note(f"Updated {name} {old[:10]} -> {new[:10]}")
    return True


def link_agents(run, update):
    path = core.AGENTS
    if not path.exists() and not path.is_symlink():
        run.command(
            "git", "clone", "--branch", "main", f"https://github.com/{core.OWNER}/agent-setup.git", path
        )
    elif update:
        update_checkout(run, path, "agent-setup")
    else:
        issue = core.repository_issue(path, "agent-setup")
        if issue:
            raise Failure(f"agent-setup left alone ({issue})")
    for dest, src in core.expected_links():
        if dest == core.LOCAL_BIN / "boxctl":
            continue
        if dest.is_symlink() and dest.resolve() != src.resolve():
            raise Failure(f"unrelated symlink at {dest.name}")
        if not dest.is_symlink() and dest.exists():
            raise Failure(f"existing file at {dest.name}")
    run.command(
        "bash",
        path / "bin/link-global.sh",
        "--host",
        "all",
        "--prune",
        env=dict(os.environ, AGENT_SETUP_HOME=str(core.HOME)),
    )


def link_boxctl(run):
    dest = core.LOCAL_BIN / "boxctl"
    source = core.ROOT / "bin/boxctl"
    if dest.is_symlink() and dest.resolve() == source.resolve():
        return
    if dest.is_symlink() or dest.exists():
        raise Failure("existing boxctl path left alone")
    if not run.dry:
        core.LOCAL_BIN.mkdir(parents=True, exist_ok=True)
        dest.symlink_to(source)


def apt(run, profile, upgrade):
    installed = core.package_versions()
    if installed is None:
        raise Failure("dpkg query failed")
    missing = sorted(profile.packages.keys() - installed.keys())
    if not missing and not upgrade:
        run.note("No missing Debian packages")
        return
    cmd = ("sudo", "-n", "/usr/bin/apt-get")
    run.command(*cmd, "-o", "APT::Update::Error-Mode=any", "update")
    if not run.dry:
        doctor.APT_STAMP.touch()
    if missing:
        run.note("Install " + ", ".join(missing))
        run.command(*cmd, "--no-remove", "-y", "install", *missing)
    if upgrade:
        candidates = doctor.apt_candidates()
        if candidates is None:
            raise Failure("cannot simulate the package upgrade")
        if not run.dry and any(k.startswith(("docker", "containerd")) for k in candidates):
            if core.output("docker", "ps", "-q") != "":
                raise Failure("Docker unavailable or running containers, retry during downtime")
        run.command(*cmd, "--no-remove", "-y", "upgrade")


def vendor_install(run, name):
    args = ["-y", "--no-modify-path", "--default-toolchain", "none"] if name == "rustup" else []
    url = VENDOR[name]
    if run.dry:
        run.note(f"Install {name} from {url} as the current user")
        return
    # Download completely before invoking the vendor installer. Never run it with sudo.
    with tempfile.TemporaryDirectory(prefix="boxctl-installer-") as directory:
        script = Path(directory) / "install.sh"
        run.command(
            "/usr/bin/curl",
            "-qfsSL",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--max-time",
            "90",
            "-o",
            script,
            url,
        )
        run.command("/bin/bash", script, *args)


def npm_install(run, name, package, path):
    # Reuse known Instabox layouts. Never let a project's npm prefix select the target.
    private = core.HOME / ".local/share/boxctl/npm"
    prefix = private
    target = core.LOCAL_BIN / name
    if path:
        real = Path(path).resolve()
        if real.is_relative_to("/opt/npm"):
            prefix = Path("/opt/npm")
        elif real == target:
            old = core.HOME / ".local/share/neon-cli" if name == "neon" else Path("/opt/npm")
            if (private / "lib/node_modules" / package / "package.json").is_file():
                prefix = private
            elif (old / "lib/node_modules" / package / "package.json").is_file():
                prefix = old
            else:
                raise Failure("unrecognized CLI installation, update manually")
        else:
            raise Failure("unrecognized CLI installation, update manually")
    if prefix == private and not path and (target.exists() or target.is_symlink()):
        raise Failure("existing CLI path left alone")
    env = dict(os.environ, PATH="/usr/local/bin:/usr/bin:/bin", npm_config_update_notifier="false")
    run.command(
        "/usr/local/bin/npm",
        "install",
        "--global",
        "--prefix",
        str(prefix),
        "--no-fund",
        "--no-audit",
        package + "@latest",
        env=env,
    )
    if prefix == private and not path and not run.dry:
        target.parent.mkdir(parents=True, exist_ok=True)
        launcher = shlex.quote(str(private / "bin" / name))
        with target.open("x") as handle:
            handle.write('#!/bin/sh\nexport PATH="/usr/local/bin:$PATH"\nexec ' + launcher + ' "$@"\n')
        target.chmod(0o755)


def tool(run, name, method, update):
    path = core.binary(name)
    if not path and method == "image":
        raise Failure("missing image prerequisite, check the agent-browser template")
    if path and name in ("node", "npm"):
        return
    if path and name == "grok":
        version = doctor.version_of(name, path)
        if not version:
            raise Failure("cannot identify the installed Grok Build")
        if int(version.split(".")[0]) < 2:
            run.command(path, "update", "--channel", "unified")
            return
    if path and not update:
        return
    if method.startswith("npm:"):
        npm_install(run, name, method[4:], path)
    elif not path:
        vendor_install(run, name)
    elif name == "t3":
        run.note("Check T3 separately and run t3 update during downtime")
    elif (
        name == "rustup"
        and Path(path) == Path("/usr/local/bin/rustup")
        and Path("/opt/rust/cargo/bin/rustup").is_file()
    ):
        run.command(
            "/opt/rust/cargo/bin/rustup",
            "self",
            "update",
            env=dict(os.environ, CARGO_HOME="/opt/rust/cargo", RUSTUP_HOME="/opt/rust/rustup"),
        )
    elif name == "instabox" and Path(path) == Path("/usr/local/bin/instabox"):
        run.command("sudo", "-n", "/usr/local/bin/instabox", "update")
    else:
        run.command(path, *UPDATES[name])


def apply(run, profile, *, update, scope=None):
    if scope in (None, "os"):
        run.step("Debian packages", apt, profile, update)
    if scope == "os":
        return
    if scope in (None, "agents"):
        run.step("Link boxctl", link_boxctl)
        run.step("Agent roles and skills", link_agents, update)
    for name, method in profile.tools.items():
        if scope == "agents" and name not in AGENT_TOOLS:
            continue
        if scope == "tools" and name in AGENT_TOOLS:
            continue
        run.step(name, tool, name, method, update)
