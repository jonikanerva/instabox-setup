"""Find disposable build outputs in Git projects without running project code."""

import os
import shutil
import stat
import sys
from pathlib import Path

from . import core, storage
from .core import Failure

WEB_CACHES = (
    ".next/cache",
    ".turbo/cache",
    ".parcel-cache",
    "node_modules/.cache",
    "node_modules/.vite",
    "node_modules/.vitest-cache",
)
CACHE_TAG = b"Signature: 8a477f597d28d172789f06886806bc55"


def projects():
    for root in (core.HOME, storage.DATA / "workspace"):
        if root.is_symlink() or not root.is_dir():
            continue
        for directory, dirs, files in os.walk(root):
            base = Path(directory)
            # Do not descend into dependencies, outputs or private tool state.
            dirs[:] = sorted(
                d for d in dirs
                if not d.startswith(".") and d not in ("node_modules", "target")
                and not (base / d).is_symlink() and not (base / d).is_mount()
            )
            if "Cargo.toml" in files or "package.json" in files:
                yield base


def candidates(project):
    if (project / "Cargo.toml").is_file():
        tag = project / "target/CACHEDIR.TAG"
        if not tag.parent.is_symlink() and not tag.is_symlink() and tag.is_file():
            with tag.open("rb") as source:
                if source.read(len(CACHE_TAG)) == CACHE_TAG:
                    for profile in ("debug", "release"):
                        yield project / "target" / profile
    if (project / "package.json").is_file():
        for cache in WEB_CACHES:
            yield project / cache


def ignored(project, path):
    if not path.is_dir() or path.resolve() != path or path.is_mount():
        return False
    if path.parent != project and (path.parent.is_mount() or (path.parent / ".git").exists()):
        return False
    # An ignored directory can still contain files added to Git with --force.
    args = ("-c", "core.fsmonitor=false")
    relative = str(path.relative_to(project))
    return (
        core.git(project, *args, "check-ignore", "-q", "--", relative) == ""
        and core.git(project, *args, "ls-files", "--", relative) == ""
    )


def measure(path):
    """Refuse nested checkouts and mounts. Count allocated blocks once per file."""
    seen = set()
    size = 0

    def fail(error):
        raise error

    for directory, dirs, files in os.walk(path, onerror=fail):
        if ".git" in dirs or ".git" in files:
            return None
        for name in dirs + files:
            item = Path(directory) / name
            info = item.lstat()
            if stat.S_ISDIR(info.st_mode) and item.is_mount():
                return None
            if info.st_ino not in seen:
                size += info.st_blocks * 512
                seen.add(info.st_ino)
    return size


def clean(run, yes):
    selected = []
    total = 0
    for project in projects():
        for path in candidates(project):
            if not ignored(project, path):
                continue
            info = path.stat()
            size = measure(path)
            if size is None:
                continue
            total += size
            selected.append((project, path, info, size))
            print(f"  {size / 2**20:8.1f} MiB  {ascii(str(path))}")
    if not selected:
        run.note("No ignored build outputs to clean")
        return
    run.note(f"{len(selected)} build directories, about {total / 2**20:.1f} MiB")
    if run.dry:
        return
    if not yes:
        if not sys.stdin.isatty():
            raise Failure("Review boxctl clean --dry-run, then use --yes to remove the listed outputs")
        answer = input("Stop builds first. Remove these directories? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            run.note("Nothing removed")
            return
    for project, path, info, size in selected:
        if (
            path not in candidates(project)
            or not ignored(project, path)
            or not os.path.samestat(info, path.stat())
            or info.st_mtime_ns != path.stat().st_mtime_ns
            or measure(path) != size
        ):
            raise Failure("Build directories changed. Review boxctl clean --dry-run again.")
    for _, path, info, _ in selected:
        # A concurrent installer could replace node_modules between projects.
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if not os.path.samestat(info, current) or current.st_mtime_ns != info.st_mtime_ns:
                raise Failure("Build directory replaced. Review boxctl clean --dry-run again.")
            shutil.rmtree(path.name, dir_fd=parent)
        finally:
            os.close(parent)
    run.note(f"Removed {len(selected)} build directories")
