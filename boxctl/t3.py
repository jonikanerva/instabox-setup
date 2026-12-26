"""Local T3 checks and the interactive entry point used over SSH."""

import json
import os
import subprocess
import sys
from pathlib import Path

from . import core
from .core import Failure


def unit(user, action):
    args = ("--user", "t3code.service") if user else ("t3-instabox.service",)
    result = core.probe("systemctl", *args[:-1], action, args[-1])
    return result.stdout.strip() if result is not None else ""


def services():
    return unit(True, "is-active"), unit(False, "is-active")


def connect_state(*, check_lan=False):
    # Even a status probe can initialize the T3 home. Only inspect an existing service.
    try:
        data = json.loads(core.output("t3", "status", "--json") or "{}")
        service, connect = data["service"], data["connect"]
        if service["installed"] is not True or service["otherBaseDir"] is not None:
            return None
        if check_lan and data["lan"]["enabled"] is not False:
            return None
        if not isinstance(connect["revoked"], bool) or not isinstance(connect["enabled"], bool):
            return None
        if connect["revoked"]:
            return "revoked"
        return "enabled" if connect["enabled"] else "disabled"
    except (KeyError, TypeError, ValueError):
        return None


def health():
    user, integration = services()
    if user == integration == "active":
        return "BROKEN", "two active T3 services, review manually"
    if "failed" in (user, integration):
        return "BROKEN", "a T3 service failed, review manually"
    if user not in ("active", "inactive") or integration not in ("active", "inactive"):
        return "UNKNOWN", "service status unavailable"
    if integration == "active":
        return "OK", "separate InstaBox integration active"
    if user == "inactive":
        return "OK", "no active systemd service, T3 Connect is optional"
    state = connect_state()
    if state is None:
        return "UNKNOWN", "could not confirm the default T3 service configuration"
    if state == "revoked":
        return "AUTH_REQUIRED", "T3 Connect access was revoked"
    return "OK", f"user service active, T3 Connect {state}"


def link(name):
    if not core.binary("t3"):
        raise Failure("T3 CLI missing. Run boxctl update on the box.")
    home = core.HOME / ".t3"
    if Path(os.environ.get("T3CODE_HOME") or home) != home:
        raise Failure("Custom T3 home, review manually")
    user, integration = services()
    if integration != "inactive" or unit(False, "is-enabled") not in (
        "disabled",
        "not-found",
        "masked",
    ):
        raise Failure("Check the separate InstaBox T3 service before enabling Connect")
    if user == "active" and connect_state() == "enabled":
        print("T3 Connect is already enabled. Kept the existing environment and name.")
        return
    if user != "inactive" or unit(True, "is-enabled") != "not-found":
        raise Failure("Existing or unavailable T3 service. Review manually before linking.")
    for path in (home / "userdata", core.HOME / ".t3-instabox"):
        if path.exists() or path.is_symlink():
            raise Failure("Existing T3 data. Review the environment before changing access.")
    # Only this command may display the sign-in link. Inherit the private terminal.
    if subprocess.run(["t3", "up", "--connect", "--no-lan", "--headless"]).returncode:
        raise Failure("Connect setup failed. Check t3 status before retrying.")
    if services() != ("active", "inactive") or connect_state(check_lan=True) != "enabled":
        raise Failure("Could not confirm the new T3 Connect service. Check t3 status.")
    if core.output("t3", "environment", "name", name, timeout=30) is None:
        raise Failure(
            f"Connect enabled. Finish naming the environment with t3 environment name {name}."
        )
    print(f"T3 Connect enabled for {name}. Check the connection in T3 Code.")


if __name__ == "__main__":
    from . import machines, maintenance

    try:
        machines.require_terminal()
        if len(sys.argv) != 2 or not core.supported() or os.getuid() == 0:
            raise Failure("Run boxctl link-t3 NAME from the controller for a provisioned Linux box")
        machines.validate(sys.argv[1])
        os.environ["PATH"] = f"{core.LOCAL_BIN}:{os.environ.get('PATH', '')}"
        with maintenance.lock(core.STATE):
            link(sys.argv[1])
    except (OSError, Failure) as exc:
        sys.exit(f"boxctl: {exc}")
