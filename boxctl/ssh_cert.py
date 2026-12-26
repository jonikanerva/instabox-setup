"""Private OpenSSH Match helper. Renew only the selected machine's certificate."""

import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


def expiry(data, machine, certificate, field):
    if data["id"] != machine or data["certificateFile"] != str(certificate):
        raise ValueError("Unexpected SSH certificate destination")
    end = datetime.fromisoformat(data[field])
    if end.tzinfo is None or end.timestamp() <= time.time() + 60:
        raise ValueError("Invalid SSH certificate expiration")
    return end.timestamp()


def renew(cli, machine, certificate, stamp):
    # Several SSH sessions can start at once. Recheck after acquiring the lock.
    with stamp.open("a+", encoding="ascii") as cache:
        fcntl.flock(cache, fcntl.LOCK_EX)
        cache.seek(0)
        try:
            valid_until = float(cache.read())
        except ValueError:
            valid_until = 0
        if certificate.is_file() and valid_until > time.time() + 60:
            return
        env = dict(os.environ, INSTABOX_NO_UPDATE_CHECK="1")
        env["PATH"] = f"{Path(cli).parent}:/opt/homebrew/bin:/usr/local/bin:{os.defpath}"
        result = subprocess.run(
            [cli, "ssh-cert", machine, "--json"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=90,
        )
        end = expiry(json.loads(result.stdout), machine, certificate, "expiresAt")
        if not certificate.is_file():
            raise ValueError("SSH certificate missing")
        cache.seek(0)
        cache.truncate()
        cache.write(str(end))


if __name__ == "__main__":
    try:
        renew(sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
    except (OSError, ValueError, TypeError, KeyError, OverflowError, subprocess.SubprocessError):
        sys.exit("InstaBox certificate refresh failed. Check the CLI login and machine state.")
