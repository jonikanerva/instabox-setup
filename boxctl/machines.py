"""Provision a web box and configure the controller for desktop-managed SSH."""

import json
import os
import re
import shlex
import subprocess
import sys

from . import core, maintenance, ssh
from .core import Failure

MARKER = "web-v1"
DISK_GIB = 50
VCPUS = 4
MEMORY_MIB = 8192


def validate(name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}", name):
        raise Failure("Invalid machine name")


def cloud(*args, dry=False):
    command = ["instabox", *args, "--json"]
    if dry:
        print(shlex.join(command))
        return {}
    result = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=dict(os.environ, INSTABOX_NO_UPDATE_CHECK="1"),
    )
    try:
        data = json.loads(result.stdout)
    except ValueError:
        data = None
    if result.returncode:
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if args[0] == "get" and result.returncode == 4 and code == "not_found":
            return None
        hint = {
            3: "Check the InstaBox login and permissions.",
            5: "Check the plan and quota.",
            75: "InstaBox is temporarily unavailable.",
        }.get(result.returncode, "Check the machine status before retrying.")
        raise Failure(f"instabox {args[0]} exited {result.returncode}. {hint}")
    if not isinstance(data, dict) or "error" in data:
        raise Failure("Unexpected InstaBox response")
    return data


def setup(run, name, machine, revision, mode):
    """Stream the same script on first install and retry. Only forward known messages."""
    profile = core.profile("web")
    steps = {
        *maintenance.STAGES,
        *profile.tools,
        *profile.packages,
        "Docker daemon",
        "Docker Compose",
        "boxctl PATH",
        "agent-setup",
        "instabox-setup",
        "T3 service",
        "disk /",
        "disk /data",
    }
    progress = {
        *maintenance.STAGES.values(),
        "Check machine identity",
        "Clone instabox-setup",
        "Check existing checkout",
        "Check login PATH",
        "Check the existing installation before repairing it",
        "Existing installation passed all checks",
        "Checking installation",
        *(
            f"{action} {tool}"
            for tool in profile.tools
            for action in ("Checking", "Updating", "Installing")
        ),
    }
    commands = {
        "git",
        "bash",
        "curl",
        "sudo instabox update",
        *profile.tools,
        "sudo apt-get update",
        "sudo apt-get install",
        "sudo apt-get upgrade",
        "mkswap",
        "sudo chown",
        "sudo swapoff",
        "sudo swapon",
    }
    command = [
        "instabox",
        "exec",
        machine,
        "--timeout",
        "600",
        "--stdin",
        "--stream",
        "--",
        "bash",
        "-s",
        "--",
        revision,
        mode,
    ]
    failed = []
    complete = False
    with (
        (core.ROOT / "bootstrap.sh").open() as script,
        subprocess.Popen(
            command,
            stdin=script,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            env=dict(os.environ, INSTABOX_NO_UPDATE_CHECK="1"),
        ) as process,
    ):
        for raw in process.stdout:
            line = raw.strip()
            action, _, body = line.partition(" ")
            if line == "Box setup complete":
                complete = True
            elif line == "FAILED Guest prerequisites":
                failed.append("guest checks (requires Debian 13 amd64, Python 3.11+, Git and sudo -n)")
            elif line in progress:
                run.note(line)
            elif action == "Run" and body in commands:
                run.trace(line)
            elif action == "Install":
                packages = [p for p in body.split(", ") if p in profile.packages]
                if packages:
                    run.note("Installing " + ", ".join(packages))
            elif action == "WARN" and body.partition(" (")[0] in ("disk /", "disk /data"):
                run.note(f"Low space on {body.split()[1]}. Run boxctl doctor on the box.", color="yellow")
            elif action in ("OK", "FAILED", "BROKEN", "MISSING", "OUTDATED", "UNKNOWN"):
                step = body.partition(" (")[0]
                if step in steps:
                    match = re.search(r"\bexited (-?\d{1,3})\b", line)
                    detail = f" exit {match[1]}" if match else ""
                    if action == "OK":
                        run.trace(f"OK {step}")
                    else:
                        run.note(f"{action} {step}{detail}{maintenance.failure_detail(line)}", color="red")
                        if step not in failed:
                            failed.append(step)
    run.trace(f"Linux setup exited {process.returncode}")
    if process.returncode or not complete or failed:
        reason = "timed out" if process.returncode == 124 else "failed"
        if failed:
            reason += " during " + ", ".join(failed)
        raise Failure(f"Setup {reason}. {name} exists. Retry boxctl create {name}.")


def machine_id(data):
    machine = data.get("id")
    if not isinstance(machine, str) or not re.fullmatch(r"m_[a-zA-Z0-9_-]+", machine):
        raise Failure("Missing machine ID. Check the named machine.")
    return machine


def retry_mode(name, data):
    meta, template = data.get("metadata"), data.get("template")
    if (
        data.get("name") != name
        or not isinstance(meta, dict)
        or not isinstance(template, dict)
        or template.get("id") not in ("universal", "agent-browser")
    ):
        raise Failure(f"{name} does not match a boxctl web box. Left unchanged.")
    status = meta.get("setupStatus")
    if status not in (None, "failed", "succeeded") or data.get("state") not in (
        "running",
        "paused",
        "suspended",
    ):
        raise Failure(f"{name} is not ready for setup. Check instabox get {name}.")
    if "boxctl" not in meta and status in (None, "succeeded"):
        return "manual"
    # Only universal boxes were ever created by boxctl.
    if template["id"] == "universal" and meta.get("boxctl") == MARKER:
        return "retry"
    # The first release did not tag machines. Require its failure text AND the original checkout.
    log = meta.get("setupLog")
    if (
        template["id"] == "universal"
        and "boxctl" not in meta
        and status == "failed"
        and isinstance(log, str)
        and "Fix the reported problems and rerun boxctl update" in log.splitlines()
    ):
        return "existing"
    raise Failure(f"{name} is not identified as a boxctl installation. Left unchanged.")


def disk_size(machine, info):
    spec = info.get("spec") if info else None
    value = spec.get("persistentDiskGiB") if isinstance(spec, dict) else None
    if type(value) is not int or value <= 0 or machine_id(info) != machine:
        raise Failure("Cannot verify the persistent disk size")
    return value


def confirm_manual(run, name, machine, data):
    """Remember consent on this controller only, bound to this machine and alias."""
    size = disk_size(machine, data)
    template = data["template"]["id"]
    receipt = core.STATE / f"{machine}.managed"
    expected = f"{MARKER} {name} {template}\n"
    if receipt.is_symlink() or (receipt.exists() and not receipt.is_file()):
        raise Failure("Unexpected boxctl approval file. Left unchanged.")
    if receipt.is_file() and receipt.read_bytes() == expected.encode():
        return None
    if not sys.stdin.isatty():
        raise Failure(f"Run boxctl create {name} in a terminal to confirm managing this existing box.")
    run.note(f"Repair tools and packages on {name} ({template}) and configure SSH on this Mac.")
    run.note("Keep projects, T3 history, sign-ins, CPU and memory. Reduce stock 4 GiB swap to 1 GiB.")
    if size < DISK_GIB:
        run.note(f"Grow /data from {size} to {DISK_GIB} GiB (may incur charges).", color="yellow")
    try:
        answer = input(f"Manage existing box {name} ({machine}) with boxctl? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise Failure(f"Management of {name} declined. Left unchanged.")
    return receipt, expected


def ensure_disk(run, name, machine, data):
    """The API allocates the template disk first. Never request a shrink or restart."""
    try:
        if disk_size(machine, data) >= DISK_GIB:
            return
        run.note(f"Growing /data to {DISK_GIB} GiB")
        cloud("resize", machine, "--disk", str(DISK_GIB))
        if disk_size(machine, cloud("get", machine)) < DISK_GIB:
            raise Failure("Disk growth was not confirmed")
    except Failure as exc:
        raise Failure(
            f"{name} exists. {exc}. Check instabox get {name} and retry boxctl create {name}."
        ) from None


def create(name, run):
    if not run.dry:
        run.note("Checking SSH configuration")
        ssh.preflight(name)
    revision = core.git(core.ROOT, "rev-parse", "HEAD")
    if not run.dry and (not revision or core.git(core.ROOT, "rev-parse", "origin/main") != revision):
        raise Failure("Provisioning requires the published main revision")
    run.note(f"Looking up {name}")
    data = None if run.dry else cloud("get", name)
    mode = "new" if data is None else retry_mode(name, data)
    if data is None:
        run.note(
            f"Create {name} if absent, otherwise check and repair it" if run.dry else f"Creating {name}"
        )
        data = cloud(
            "create",
            "--name",
            name,
            "--template",
            "universal",
            "--meta",
            f"boxctl={MARKER}",
            "--vcpus",
            str(VCPUS),
            "--mem-mib",
            str(MEMORY_MIB),
            "--auto-suspend",
            "10m",
            "--no-vault",
            "--secrets",
            "none",
            dry=run.dry,
        )
        if run.dry:
            run.note("For a manual universal or agent-browser box, confirm once on this Mac before setup")
            run.note("Check compatibility and repair in place, keeping projects, T3 history and sign-ins")
            run.note(f"Grow a smaller /data disk to {DISK_GIB} GiB without restarting (may incur charges)")
            cloud("resize", name, "--disk", str(DISK_GIB), dry=True)
            run.note("Run bootstrap.sh on the selected machine with instabox exec --stream")
            run.note(f"Configure SSH alias {name} with on-demand certificate renewal")
            run.note("Verify the SSH destination and the remote login PATH for T3 Code")
            return
        if data.get("name") != name:
            raise Failure("New machine did not confirm the requested name")
    else:
        run.note(f"Found {name}. Checking the existing machine")
    machine = machine_id(data)
    approval = confirm_manual(run, name, machine, data) if mode == "manual" else None
    # Unmarked boxes must pass guest checks before any billable disk change.
    deferred = mode in ("existing", "manual") or data.get("state") in ("paused", "suspended")
    if not deferred:
        ensure_disk(run, name, machine, data)
    setup(run, name, machine, revision, mode)
    if approval:
        ssh.write_private(*approval)
    if deferred:
        ensure_disk(run, name, machine, cloud("get", machine))
    try:
        run.note(f"Configuring and verifying SSH for {name}")
        entry = cloud("ssh-config", machine)
        ssh.configure(name, machine, entry)
    except (OSError, Failure) as exc:
        reason = str(exc) if isinstance(exc, Failure) else type(exc).__name__
        raise Failure(
            f"{name} exists. SSH setup failed ({reason}). Retry boxctl create {name}."
        ) from None
    run.note(f"Installation and SSH checks passed for {name}.", color="green")
    print(f"In T3 Code, choose Settings > Environments > Add environment > SSH and enter {name}.")
    print(f"Next, run ssh {name} on the Mac, then boxctl doctor on the box.")
    print("Sign in to GitHub, Railway, Neon and at least one agent if needed.")
