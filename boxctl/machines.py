"""Controller operations. Only interactive SSH can carry a T3 sign-in."""

import json
import os
import re
import shlex
import subprocess
import sys

from . import core
from .core import Failure


def validate(name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}", name):
        raise Failure("Invalid machine name")


def require_terminal():
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise Failure("Run link-t3 in a private interactive terminal without redirection")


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
        "agent-browser",
        "--no-vault",
        "--secrets",
        "none",
        "--setup-file",
        "-",
        script=script,
        dry=dry,
    )
    if not dry:
        machine_id(data)
        setup = data.get("setup")
        if not isinstance(setup, dict) or setup.get("exitCode") != 0:
            raise Failure("New machine did not confirm a successful setup")
        print(f"{name} is ready. For T3 Connect, run boxctl link-t3 {name} on this controller.")


def link_t3(name, dry):
    data = cloud("get", name, dry=dry)
    if dry:
        print(f"Open interactive SSH to {name} and check for existing T3 services and state")
        print(f"On a fresh machine, sign in to T3 Connect with LAN disabled and name it {name}")
        return
    machine = machine_id(data)
    if data.get("name") != name:
        raise Failure("The returned machine name did not match")
    if data.get("state") != "running" and not (
        data.get("state") == "suspended" and data.get("autoSuspendedAt")
    ):
        raise Failure("Start or resume the machine before linking T3")
    metadata = data.get("metadata") or {}
    if not isinstance(metadata, dict) or metadata.get("setupStatus") not in (None, "succeeded"):
        raise Failure("Check the machine setup before linking T3")
    # The setup log and exec history must never contain the device sign-in.
    remote = 'cd "$HOME/instabox-setup" && exec python3 -B -m boxctl.t3 ' + shlex.quote(name)
    result = subprocess.run(["instabox", "ssh", machine, "--no-paste", "--", "-t", remote])
    if result.returncode:
        raise Failure(
            "T3 setup did not complete. Check the SSH session and run boxctl doctor on the box."
        )
