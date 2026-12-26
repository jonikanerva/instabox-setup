"""Per-user build defaults and the stock InstaBox swap file."""

import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

from . import core
from .core import Failure

DATA = Path("/data")
NO_SWAP = Path("/etc/instabox/no-swap")
SWAPS = Path("/proc/swaps")
MEMINFO = Path("/proc/meminfo")
GIB = 2**30


def missing_defaults():
    """Never merge into user configuration, including legacy Cargo files."""
    home = core.HOME
    cargo = home / ".cargo"
    pnpm = home / ".config/pnpm"
    if not any(path.is_symlink() for path in (cargo, cargo / "config", cargo / "config.toml")):
        if not (cargo / "config").exists() and not (cargo / "config.toml").exists():
            yield cargo / "config.toml", "[build]\nincremental = false\n"
    if not any(path.is_symlink() for path in (home / ".config", pnpm, pnpm / "config.yaml")):
        if not (pnpm / "config.yaml").exists():
            store = json.dumps(str(home / ".local/share/pnpm/store"))
            yield pnpm / "config.yaml", f"storeDir: {store}\n"


def configure_builds(run):
    if run.dry:
        run.note("Default Cargo incremental builds off and share the pnpm store across projects")
        return
    for path, contents in missing_defaults():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as config:
            config.write(contents)


def swap_used(path):
    for line in SWAPS.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[:2] == [str(path), "file"] and fields[3].isdigit():
            return int(fields[3])
    return None


def stock_swap():
    """Identify only the original, active 4 GiB swap on a universal box."""
    path = DATA / "swapfile"
    marker = DATA / ".instabox-swapfile"
    if NO_SWAP.exists() or NO_SWAP.is_symlink() or DATA.is_symlink():
        return False
    try:
        info = path.lstat()
        tag = marker.lstat()
    except FileNotFoundError:
        return False
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_nlink != 1
        or info.st_size != 4 * GIB
        or stat.S_IMODE(info.st_mode) != 0o600
        or not stat.S_ISREG(tag.st_mode)
        or tag.st_uid != 0
        or tag.st_size > 128
        or marker.read_bytes().strip() != f"{path} {4 * GIB}".encode()
    ):
        return False
    return swap_used(path) is not None


def configure_swap(run):
    if run.dry:
        run.note("Replace only active, stock 4 GiB InstaBox swap with 1 GiB")
        return
    if not stock_swap():
        return
    if shutil.disk_usage(DATA).free < GIB * 1.5:
        raise Failure("Need 1.5 GiB free to stage swap. Run boxctl clean --dry-run.")
    # Stage a fully allocated swap first. Keep the original until swapon succeeds.
    path = DATA / "swapfile"
    directory = Path(tempfile.mkdtemp(prefix=".boxctl-swap-", dir=DATA))
    new, backup = directory / "new", directory / "original"
    sudo = ("sudo", "-n")
    try:
        run.command("/usr/sbin/mkswap", "--file", "--size", "1G", new)
        run.command(*sudo, "/usr/bin/chown", "-h", "0:0", new)
        available = next(
            (int(s.split()[1]) for s in MEMINFO.read_text().splitlines() if s.startswith("MemAvailable:")),
            0,
        )
        used = swap_used(path)
        if used is None or used >= GIB // 1024 or available < used + 512 * 1024 or not stock_swap():
            raise Failure("Swap changed or memory is busy. Retry during downtime.")
        run.command(*sudo, "/usr/sbin/swapoff", path)
        try:
            path.rename(backup)
            new.rename(path)
            run.command(*sudo, "/usr/sbin/swapon", path)
        except (OSError, Failure):
            if backup.exists():
                backup.replace(path)
            run.command(*sudo, "/usr/sbin/swapon", path)
            raise
        backup.unlink()
    finally:
        new.unlink(missing_ok=True)
        if not backup.exists():
            directory.rmdir()
