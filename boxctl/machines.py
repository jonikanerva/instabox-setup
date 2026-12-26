"""Provision a fresh box and configure the controller for desktop-managed SSH."""

import json
import os
import re
import shlex
import subprocess

from . import core, ssh
from .core import Failure


def validate(name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}", name):
        raise Failure("Invalid machine name")


def cloud(*args, script=None, dry=False):
    command = ["instabox", *args, "--json"]
    if dry:
        print(shlex.join(command))
        return {}
    result = subprocess.run(
        command,
        input=script or "",
        capture_output=True,
        text=True,
        env=dict(os.environ, INSTABOX_NO_UPDATE_CHECK="1"),
    )
    if result.returncode:
        raise Failure(
            f"instabox {args[0]} exited {result.returncode}. Check the named machine "
            "and its setup status before retrying."
        )
    try:
        data = json.loads(result.stdout)
    except ValueError:
        raise Failure("Unreadable InstaBox response") from None
    if not isinstance(data, dict):
        raise Failure("Unexpected InstaBox response")
    return data


def machine_id(data):
    machine = data.get("id")
    if not isinstance(machine, str) or not re.fullmatch(r"m_[a-zA-Z0-9_-]+", machine):
        raise Failure("Missing machine ID. Check the named machine.")
    return machine


def create(name, dry):
    if not dry:
        ssh.preflight(name)
    # The controller fast-forwarded from the published branch before entering here.
    revision = core.git(core.ROOT, "rev-parse", "HEAD")
    if not dry and (not revision or core.git(core.ROOT, "rev-parse", "origin/main") != revision):
        raise Failure("Provisioning requires the published main revision")
    first, rest = (core.ROOT / "bootstrap.sh").read_text().split("\n", 1)
    script = f"{first}\nset -- {shlex.quote(revision or '')}\n{rest}"
    data = cloud(
        "create",
        "--name",
        name,
        "--template",
        "universal",
        "--vcpus",
        "2",
        "--mem-mib",
        "4096",
        "--auto-suspend",
        "10m",
        "--no-vault",
        "--secrets",
        "none",
        "--setup-file",
        "-",
        script=script,
        dry=dry,
    )
    if dry:
        print(f"Configure SSH alias {name} with on-demand certificate renewal")
        print("Verify the SSH destination and the remote login PATH for T3 Code")
        return
    machine = machine_id(data)
    setup = data.get("setup")
    if (
        data.get("name") != name
        or not isinstance(setup, dict)
        or setup.get("exitCode") != 0
        or setup.get("timedOut")
    ):
        raise Failure("New machine did not confirm the requested name and a successful setup")
    try:
        entry = cloud("ssh-config", machine)
        ssh.configure(name, machine, entry)
    except (OSError, Failure) as exc:
        raise Failure(
            f"{name} exists. SSH setup failed ({exc}). Inspect it before creating another box."
        ) from None
    print(
        f"{name} is ready. In T3 Code, choose Settings > Environments > Add environment > SSH and enter {name}."
    )
