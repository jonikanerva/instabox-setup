"""The boxctl command line."""

import argparse
import contextlib
import os
import sys

from . import auth, core, doctor, machines, maintenance
from .core import Failure


def parser():
    cli = argparse.ArgumentParser(
        prog="boxctl", description="Set up and maintain InstaBox web machines"
    )
    root = cli.add_subparsers(dest="action", required=True)
    for action, description in (
        ("create", "controller: create or repair a web machine and set up SSH (may incur charges)"),
        ("update", "box: install missing tools, update the machine and check the result"),
        ("doctor", "box: check installation and sign-ins for services and agents"),
    ):
        sub = root.add_parser(action, help=description, description=description, allow_abbrev=False)
        if action == "create":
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
        run.note("Checking installation")
        issues = [row for row in doctor.inspect(profile) if row.status != "OK"]
        for row in issues:
            run.note(f"{row.status} {row.name} ({row.detail})")
        if issues or run.errors:
            run.note("Fix the reported problems and rerun boxctl update")
            return 1
        run.note("Installation checks passed. Run boxctl doctor on the box to check sign-ins.")
    return int(bool(run.errors))


def execute(args, argv, run):
    if args.action == "doctor":
        profile = core.profile("web")
        if not args.json:
            run.note("Checking installation")
        rows = doctor.inspect(profile)
        if core.supported():
            if not args.json:
                run.note("Checking GitHub, Railway, Neon and agent sign-ins")
            rows.extend(auth.checks(rows))
        for row in rows:
            run.trace(f"{row.status} {row.name} ({row.detail})")
        return doctor.report(rows, profile, args.json)
    if args.action == "update":
        if not core.supported():
            raise Failure("Local changes require Debian 13 amd64")
        if os.getuid() == 0 and not args.dry_run:
            raise Failure("Run boxctl as the development user, not as root")
    else:
        machines.validate(args.name)

    with contextlib.nullcontext() if run.dry else maintenance.lock(core.STATE):
        run.note("Checking for boxctl updates")
        if run.dry:
            run.note("Fast-forward a clean instabox-setup checkout from origin/main")
        elif maintenance.update_checkout(run, core.ROOT, core.REPO):
            # The new process starts its own log and rechecks main under the lock.
            run.finish(True)
            os.execv(sys.executable, [sys.executable, str(core.ROOT / "bin/boxctl"), *argv])
        if args.action == "update":
            return update(run)
        machines.create(args.name, run)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = parser().parse_args(argv)
    run = maintenance.Run(getattr(args, "dry_run", False))
    status = 2
    try:
        run.start(args.action)
        status = execute(args, argv, run)
    except (OSError, Failure) as exc:
        run.trace(f"FAILED {exc}" if isinstance(exc, Failure) else type(exc).__name__)
        print(f"boxctl: {exc}", file=sys.stderr)
    finally:
        run.finish(status == 0)
    return status
