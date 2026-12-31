"""The boxctl command line."""

import argparse
import contextlib
import os
import sys

from . import auth, clean, core, doctor, machines, maintenance, terminal
from .core import Failure


def parser():
    cli = argparse.ArgumentParser(
        prog="boxctl", description="Set up and maintain InstaBox web machines"
    )
    root = cli.add_subparsers(dest="action", required=True)
    for action, description in (
        ("create", "controller: create, manage or repair a web machine and set up SSH (may incur charges)"),
        ("update", "box: install missing tools, update the machine and check the result"),
        ("clean", "box: review and remove build outputs, stale files, caches and merged branches"),
        ("doctor", "box: check installation and sign-ins for services and agents"),
        ("login", "box: sign in to one service or agent in this terminal"),
    ):
        sub = root.add_parser(action, help=description, description=description, allow_abbrev=False)
        if action == "create":
            sub.add_argument("name", help="InstaBox machine name")
        if action == "login":
            sub.add_argument("provider", choices=auth.LOGIN_NAMES.values())
        elif action == "clean":
            group = sub.add_mutually_exclusive_group()
            group.add_argument("--dry-run", action="store_true", help="list items without changing files")
            group.add_argument("--yes", action="store_true", help="remove listed items without prompting")
        elif action == "doctor":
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
            run.note(f"{row.status} {row.name} ({row.detail})", color="red" if row.required else "yellow")
        if any(row.required for row in issues) or run.errors:
            run.note("Fix the reported problems and rerun boxctl update", color="yellow")
            return 1
        run.note("Update complete. Run boxctl doctor to check sign-ins.", color="green")
    return int(bool(run.errors))


def execute(args, argv, run):
    if args.action == "doctor":
        profile = core.profile("web")
        if not args.json:
            run.note("Checking installation and sign-ins...", color="dim")
        rows = doctor.inspect(profile)
        sign_ins = auth.checks(rows) if core.supported() else []
        for row in rows + sign_ins:
            run.trace(f"{row.status} {row.name} ({row.detail})")
        return doctor.report(rows, sign_ins, profile, args.json)
    if args.action in ("update", "login", "clean"):
        if not core.supported():
            raise Failure("Local changes require Debian 13 amd64")
        if os.getuid() == 0 and not run.dry:
            raise Failure("Run boxctl as the development user, not as root")
        if args.action == "login":
            auth.login(run, args.provider)
            return 0
    else:
        machines.validate(args.name)

    with contextlib.nullcontext() if run.dry else maintenance.lock(core.STATE):
        if args.action == "clean":
            clean.clean(run, args.yes)
            return 0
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
        message = f"boxctl: {exc}"
        if not run.remote and not getattr(args, "json", False):
            message = terminal.style(message, "red", stream=sys.stderr)
        print(message, file=sys.stderr)
    finally:
        run.finish(status == 0)
    return status
