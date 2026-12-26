"""The boxctl command line."""

import argparse
import contextlib
import os
import sys

from . import core, doctor, machines, maintenance
from .core import Failure


def parser():
    cli = argparse.ArgumentParser(prog="boxctl", description="Maintain an InstaBox development machine")
    root = cli.add_subparsers(dest="action", required=True)

    def command(name, help_text, *, read=False, parent=root):
        sub = parent.add_parser(name, help=help_text)
        if name != "self-update":
            sub.add_argument("--profile", choices=("base", "web"), default="web")
        if read:
            sub.add_argument("--json", action="store_true", help="print a machine-readable report")
            sub.add_argument("--auth", action="store_true", help="ask service CLIs to check sign-ins")
        else:
            sub.add_argument(
                "--dry-run", action="store_true", help="show actions without applying them"
            )
        return sub

    check = command("doctor", "inspect local health, versions and package indexes", read=True)
    check.add_argument("--online", action="store_true", help="check public CLI releases")
    verify = command("verify", "check installed prerequisites and services", read=True)
    verify.add_argument("--system-only", action="store_true", help="check only the system image")
    command("install", "install missing packages, CLIs and links")
    command("self-update", "fast-forward a clean boxctl checkout")
    update = command("update", "update everything or one scope")
    flags = update.add_mutually_exclusive_group()
    for scope, desc in (
        ("os", "Debian packages"),
        ("agents", "agent CLIs, roles and skills"),
        ("tools", "other development CLIs"),
    ):
        flags.add_argument("--" + scope, action="store_const", const=scope, dest="scope", help=desc)
    flags.add_argument("--no-self", action="store_true", help="run all scopes without pulling boxctl")
    create = command("create", "provision a new cloud machine (may incur charges)")
    create.add_argument("name")
    create.add_argument("--snapshot", help="explicit trusted snapshot name or ID")
    snapshots = root.add_parser("snapshot", help="manage base images").add_subparsers(
        dest="operation", required=True
    )
    image = command(
        "build",
        "create a clean builder and save a root-only snapshot (may incur charges)",
        parent=snapshots,
    )
    image.add_argument("--name", help="default uses profile and UTC time")
    return cli


def maintain(args, profile):
    run = maintenance.Run(args.dry_run)
    update = args.action == "update"
    scope = getattr(args, "scope", None)
    # New user-level executables must be visible during the first install.
    os.environ["PATH"] = f"{core.LOCAL_BIN}:/usr/local/bin:/usr/bin:/bin:{os.environ.get('PATH', '')}"
    state = doctor.APT_STAMP.parent
    guard = contextlib.nullcontext() if run.dry else maintenance.lock(state)
    with guard:
        if args.action == "self-update" or (update and not scope and not args.no_self):
            if run.dry:
                run.note("Check the local boxctl branch and fast-forward from origin/main")
                issue = core.repository_issue(core.ROOT, core.REPO)
                if issue:
                    run.note(f"Real self-update would stop ({issue})")
            else:
                changed = maintenance.update_checkout(run, core.ROOT, core.REPO)
                if changed and update:
                    # The lock closes on exec. The new process acquires it before any writes.
                    os.execv(
                        sys.executable,
                        [
                            sys.executable,
                            str(core.ROOT / "bin/boxctl"),
                            "update",
                            "--no-self",
                            "--profile",
                            profile.name,
                        ],
                    )
            if args.action == "self-update":
                return 0
        maintenance.apply(run, profile, update=update, scope=scope)
        if run.dry:
            return int(bool(run.errors))
        if run.errors:
            run.note("Failed steps: " + ", ".join(run.errors))
            return 1
        if scope == "os":
            rows = list(doctor.packages(profile, verify=True))
        elif scope:
            rows = [
                doctor.tool_check(name, method, False)
                for name, method in profile.tools.items()
                if (name in maintenance.AGENT_TOOLS) == (scope == "agents")
            ]
        else:
            rows = doctor.inspect(profile, verify=True)
        failures = [
            row.name for row in rows if row.status in ("MISSING", "BROKEN", "UNKNOWN", "OUTDATED")
        ]
        if failures:
            run.note("Check failed: " + ", ".join(failures))
            return 1
        run.note("Installation checks passed. Sign-ins are separate.")
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        profile = core.profile(getattr(args, "profile", "base"))
        if args.action in ("doctor", "verify"):
            verify = args.action == "verify"
            if verify and args.system_only and core.supported():
                rows = list(doctor.packages(profile, verify=True))
            else:
                rows = doctor.inspect(
                    profile, verify=verify, online=getattr(args, "online", False), auth=args.auth
                )
            return doctor.report(rows, profile, args.json)
        if args.action == "create":
            machines.create(args, profile)
        elif args.action == "snapshot":
            machines.build(args, profile)
        else:
            if not core.supported():
                raise Failure("Local changes require Debian 13 amd64")
            if os.getuid() == 0 and not args.dry_run:
                raise Failure("Run boxctl as the development user, not as root")
            return maintain(args, profile)
    except (OSError, Failure) as exc:
        print(f"boxctl: {exc}", file=sys.stderr)
        return 2
    return 0
