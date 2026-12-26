"""The boxctl command line."""

import argparse
import contextlib
import os
import sys

from . import core, doctor, machines, maintenance
from .core import Failure


def parser():
    cli = argparse.ArgumentParser(
        prog="boxctl", description="Set up and maintain InstaBox web machines"
    )
    root = cli.add_subparsers(dest="action", required=True)
    for action, description in (
        ("create", "controller: create a fresh web machine (may incur charges)"),
        ("link-t3", "controller: enable optional T3 Connect from a private terminal"),
        ("update", "box: install missing tools, update the machine and check the result"),
        ("doctor", "box: diagnose local packages, tools, services and links"),
    ):
        sub = root.add_parser(action, help=description, description=description, allow_abbrev=False)
        if action in ("create", "link-t3"):
            sub.add_argument("name", help="InstaBox machine name")
        if action == "doctor":
            sub.add_argument("--json", action="store_true", help="print a machine-readable report")
        else:
            sub.add_argument("--dry-run", action="store_true", help="preview without making changes")
    return cli


def update(run):
    os.environ["PATH"] = f"{core.LOCAL_BIN}:/usr/local/bin:/usr/bin:/bin:{os.environ.get('PATH', '')}"
    profile = core.profile("web")
    maintenance.apply(run, profile)
    if run.dry:
        run.note("Check local health")
    else:
        issues = [row for row in doctor.inspect(profile) if row.status != "OK"]
        for row in issues:
            run.note(f"{row.status} {row.name} ({row.detail})")
        if issues or run.errors:
            run.note("Fix the reported problems and rerun boxctl update")
            return 1
        run.note("Installation checks passed. Sign-ins are separate.")
    return int(bool(run.errors))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = parser().parse_args(argv)
    try:
        if args.action == "doctor":
            profile = core.profile("web")
            return doctor.report(doctor.inspect(profile), profile, args.json)
        if args.action == "update":
            if not core.supported():
                raise Failure("Local changes require Debian 13 amd64")
            if os.getuid() == 0 and not args.dry_run:
                raise Failure("Run boxctl as the development user, not as root")
        else:
            machines.validate(args.name)
            if args.action == "link-t3" and not args.dry_run:
                machines.require_terminal()

        run = maintenance.Run(args.dry_run)
        with contextlib.nullcontext() if run.dry else maintenance.lock(core.STATE):
            if run.dry:
                run.note("Fast-forward a clean instabox-setup checkout from origin/main")
            elif maintenance.update_checkout(run, core.ROOT, core.REPO):
                # exec closes the lock. The updated CLI rechecks main before it acts.
                os.execv(sys.executable, [sys.executable, str(core.ROOT / "bin/boxctl"), *argv])
            if args.action == "update":
                return update(run)
            if args.action == "create":
                machines.create(args.name, run.dry)
                return 0
        # An interactive sign-in can take several minutes.
        machines.link_t3(args.name, run.dry)
    except (OSError, Failure) as exc:
        print(f"boxctl: {exc}", file=sys.stderr)
        return 2
    return 0
