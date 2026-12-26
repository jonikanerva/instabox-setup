"""Provision a web box and configure the controller for desktop-managed SSH."""

import json
import os
import re
import shlex
import subprocess

from . import core, maintenance, ssh
from .core import Failure

MARKER = "web-v1"
DISK_GIB = 30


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
        or template.get("id") != "universal"
    ):
        raise Failure(f"{name} does not match a boxctl web box. Left unchanged.")
    status = meta.get("setupStatus")
    if status not in (None, "failed", "succeeded") or data.get("state") not in (
        "running",
        "paused",
        "suspended",
    ):
        raise Failure(f"{name} is not ready for setup. Check instabox get {name}.")
    if meta.get("boxctl") == MARKER:
        return "retry"
    # The first release did not tag machines. Require its failure text AND the original checkout.
    log = meta.get("setupLog")
    if (
        "boxctl" not in meta
        and status == "failed"
        and isinstance(log, str)
        and "Fix the reported problems and rerun boxctl update" in log.splitlines()
    ):
        return "existing"
    raise Failure(f"{name} is not identified as a boxctl installation. Left unchanged.")


def ensure_disk(run, name, machine, data):
    """The API allocates the template disk first. Never request a shrink or restart."""
    def size(info):
        spec = info.get("spec") if info else None
        value = spec.get("persistentDiskGiB") if isinstance(spec, dict) else None
        if type(value) is not int or value <= 0 or machine_id(info) != machine:
            raise Failure("Cannot verify the persistent disk size")
        return value

    try:
        if size(data) >= DISK_GIB:
            return
        run.note(f"Growing /data to {DISK_GIB} GiB")
        cloud("resize", machine, "--disk", str(DISK_GIB))
        if size(cloud("get", machine)) < DISK_GIB:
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
            "2",
            "--mem-mib",
            "4096",
            "--auto-suspend",
            "10m",
            "--no-vault",
            "--secrets",
            "none",
            dry=run.dry,
        )
        if run.dry:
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
    # Exec wakes paused boxes. Legacy installations must pass the checkout guard first.
    deferred = mode == "existing" or data.get("state") in ("paused", "suspended")
    if not deferred:
        ensure_disk(run, name, machine, data)
    setup(run, name, machine, revision, mode)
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
    print("Sign in to GitHub, Railway, Neon and at least one agent on the box.")
