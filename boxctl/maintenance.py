"""Fallible maintenance steps. Apply the web profile and report failed steps."""

import contextlib
import fcntl
import os
import re
import shlex
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import core, doctor, prompt, storage, terminal
from .core import Failure

STAGES = {
    "Swap": "Checking swap for the 1 GiB default",
    "Build defaults": "Setting Cargo and pnpm defaults",
    "Shell prompt": "Setting the Bash prompt",
    "Debian packages": "Updating Debian packages",
    "Link boxctl": "Linking boxctl",
    "Agent roles and skills": "Setting up agent roles and skills",
}
VENDOR = {
    "agy": "https://antigravity.google/cli/install.sh",
    "grok": "https://x.ai/cli/unified/install.sh",
    "mise": "https://mise.run",
    "rustup": "https://sh.rustup.rs",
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
        self.log = None
        self.remote = False
        self.compact = False
        self.tool_line = False

    def start(self, action):
        # The controller collects a bootstrap update through the setup result.
        self.remote = action == "update" and os.environ.get("BOXCTL_PROVISION") in (
            "new",
            "retry",
            "existing",
            "manual",
        )
        self.compact = action == "update" and not self.dry and not self.remote
        if not self.dry and not self.remote:
            self.log = tempfile.NamedTemporaryFile(
                "w", prefix=f"boxctl-{action}-", suffix=".log", delete=False
            )
            self.trace(f"Start {action}")

    def trace(self, text):
        if self.log:
            self.log.write(f"{datetime.now(UTC).isoformat()} {text}\n")
            self.log.flush()

    def finish(self, success):
        if self.log:
            path = Path(self.log.name)
            self.log.close()
            self.log = None
            if success:
                path.unlink(missing_ok=True)
            else:
                sys.stdout.flush()
                print(f"boxctl log: cat {shlex.quote(str(path))}", file=sys.stderr)

    def note(self, text, *, color=None, short=None):
        self.trace(text)
        if self.compact:
            if self.tool_line:
                print()
                self.tool_line = False
            text = short or text
            if not color:
                text = terminal.style(">", "cyan") + " " + text
        if color and not self.remote and not self.dry:
            text = terminal.style(text, color)
        print(("PLAN " if self.dry else "") + text, flush=True)

    def tool_progress(self, action, name):
        if not self.compact:
            self.note(f"{action} {name}")
            return
        self.trace(f"{action} {name}")
        # Append names as work starts, without terminal cursor controls.
        print(f"  {name}", end="", flush=True)
        self.tool_line = True

    def step(self, title, function, *args):
        try:
            if title in STAGES:
                self.note(STAGES[title])
            function(self, *args)
            if self.remote:
                print(f"OK {title}", flush=True)
            self.trace(f"OK {title}")
        except (Failure, OSError) as exc:
            reason = str(exc) if isinstance(exc, Failure) else type(exc).__name__
            self.errors.append(title)
            self.note(f"FAILED {title} ({reason})", color="red")

    def command(self, *args, env=None, timeout=1200):
        if self.dry:
            print(f"  {shlex.join(map(str, args))}")
            return
        command = Path(args[0]).name
        if command == "sudo":
            name = Path(args[2]).name
            command = f"sudo {name}"
            if name in ("apt-get", "instabox"):
                command += " install" if "install" in args else f" {args[-1]}"
        if self.remote:
            print(f"Run {command}", flush=True)
        self.trace(f"Run {command}")
        try:
            process = subprocess.run(
                args,
                cwd=core.HOME,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                env=env,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise Failure(f"{Path(args[0]).name} timed out") from None
        if process.returncode:
            detail = failure_detail(process.stderr or "")
            raise Failure(f"{Path(args[0]).name} exited {process.returncode}{detail}")


def failure_detail(text):
    # Preserve common actionable diagnostics, never arbitrary subprocess text.
    for reason in (
        "unknown channel",
        "permission denied",
        "no space left on device",
        "could not resolve",
        "failed to fetch",
        "unable to locate package",
        "could not get lock",
        "connection timed out",
        "certificate verify failed",
    ):
        if reason in text.lower():
            return f" ({reason})"
    return ""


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


def link_agents(run):
    path = core.AGENTS
    if not path.exists() and not path.is_symlink():
        run.command(
            "git", "clone", "--branch", "main", f"https://github.com/{core.OWNER}/agent-setup.git", path
        )
    else:
        update_checkout(run, path, "agent-setup")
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


def apt(run, profile):
    installed = core.package_versions()
    if installed is None:
        raise Failure("dpkg query failed")
    missing = sorted(profile.packages.keys() - installed.keys())
    cmd = ("sudo", "-n", "/usr/bin/apt-get")
    run.command(*cmd, "-o", "APT::Update::Error-Mode=any", "update")
    if missing:
        run.note("Install " + ", ".join(missing), short=f"Installing missing packages ({len(missing)})")
        run.command(*cmd, "--no-remove", "-y", "install", *missing)
    if not run.dry:
        candidates = apt_candidates()
        if candidates is None:
            raise Failure("cannot simulate the package upgrade")
        if any(k.startswith(("docker", "containerd")) for k in candidates):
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


def tool(run, name, method):
    path = core.binary(name)
    action = "Checking" if method == "image" else ("Updating" if path else "Installing")
    run.tool_progress(action, name)
    if not path and method == "image":
        raise Failure("missing image prerequisite, check the box template")
    if path and name in ("node", "npm"):
        return
    if path and name == "grok":
        version = doctor.version_of(name, path)
        if not version:
            raise Failure("cannot identify the installed Grok Build")
        if int(version.split(".")[0]) < 2:
            # A stock 1.x install has no unified channel until the installer defines it.
            vendor_install(run, name)
            return
    if method.startswith("npm:"):
        npm_install(run, name, method[4:], path)
    elif not path:
        vendor_install(run, name)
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


def apply(run, profile):
    issues = None
    mode = os.environ.get("BOXCTL_PROVISION")
    if mode in ("retry", "existing", "manual"):
        run.note("Check the existing installation before repairing it")
        issues = {row.name for row in doctor.inspect(profile) if row.required and row.status != "OK"}
        if mode == "manual":
            for name, method in profile.tools.items():
                if method == "image" and name in issues:
                    run.note(f"FAILED {name} (image prerequisite)")
                    raise Failure("Check the tools supplied by the box template")
        if not issues:
            run.note("Existing installation passed all checks")
            return
    if issues is None or "Swap" in issues:
        run.step("Swap", storage.configure_swap)
    if issues is None or "Build defaults" in issues:
        run.step("Build defaults", storage.configure_builds)
    if issues is None or "Shell prompt" in issues:
        run.step("Shell prompt", prompt.configure)
    if issues is None or issues.intersection(profile.packages) or "dpkg" in issues:
        run.step("Debian packages", apt, profile)
    if issues is None or issues.intersection({"boxctl PATH", "link .local/bin/boxctl"}):
        run.step("Link boxctl", link_boxctl)
    if (
        issues is None
        or "agent-setup" in issues
        or any(i.startswith(("link .claude/", "link .agents/", "link .codex/")) for i in issues)
    ):
        run.step("Agent roles and skills", link_agents)
    if run.compact:
        run.note("Checking and updating tools")
    for name, method in profile.tools.items():
        if issues is None or name in issues:
            run.step(name, tool, name, method)
