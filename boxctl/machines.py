"""Explicit cloud operations. Only create a snapshot from a new, disposable builder."""

import json
import os
import re
import secrets
import shlex
import subprocess
from datetime import UTC, datetime

from . import core
from .core import Failure


def valid_name(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}", value):
        raise Failure("Invalid machine or snapshot name")
    return value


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


def provision(name, profile, *, dry, builder=False, snapshot=None):
    mode = "builder" if builder else "machine"
    revision = core.git(core.ROOT, "rev-parse", "HEAD")
    if not dry:
        issue = core.repository_issue(core.ROOT, core.REPO)
        if issue:
            raise Failure(issue)
        remote = core.git(core.ROOT, "ls-remote", "origin", "refs/heads/main")
        if not revision or remote != f"{revision}\trefs/heads/main":
            raise Failure("Update boxctl to the published main revision before provisioning")
    source = ["--snapshot", valid_name(snapshot)] if snapshot else ["--template", "agent-browser"]
    ttl = ["--delete-after", "1h"] if builder else []
    body = (core.ROOT / "bootstrap.sh").read_text()
    first, rest = body.split("\n", 1)
    script = f"{first}\nset -- {shlex.join([mode, profile.name, revision or ''])}\n{rest}"
    print(f"{mode} {valid_name(name)} / {profile.name}", flush=True)
    data = cloud(
        "create",
        "--name",
        name,
        *source,
        "--no-vault",
        "--secrets",
        "none",
        *ttl,
        "--setup-file",
        "-",
        script=script,
        dry=dry,
    )
    if dry:
        return "m_builder"
    machine = data.get("id")
    setup = data.get("setup")
    if not isinstance(machine, str) or not re.fullmatch(r"m_[a-zA-Z0-9_-]+", machine):
        raise Failure("Missing machine ID. Check the named machine.")
    if not isinstance(setup, dict) or setup.get("exitCode") != 0:
        raise Failure("New machine did not confirm a successful setup")
    return machine


def create(args, profile):
    provision(args.name, profile, dry=args.dry_run, snapshot=args.snapshot or profile.snapshot)
    if not args.dry_run:
        print(f"Open instabox ssh {args.name} and run t3 up --connect --no-lan --headless")
        print(f"Then run t3 environment name {args.name} and boxctl verify --profile {profile.name}")


def build(args, profile):
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    snapshot = valid_name(args.name or f"{profile.name}-debian13-{stamp}")
    name = f"boxctl-builder-{secrets.token_hex(5)}"
    machine = provision(name, profile, dry=args.dry_run, builder=True)
    cloud("snapshot", "save", machine, "--name", snapshot, "--root-only", dry=args.dry_run)
    if not args.dry_run:
        print(f"Snapshot candidate {snapshot}. Test two new machines before adopting it.")
    # The builder expires even if create or save failed after allocating a machine.
    cloud("rm", "--yes", machine, dry=args.dry_run)
