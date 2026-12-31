"""Find build outputs, stale temporary files, tool caches and merged branches without running project code."""

import os
import shutil
import stat
import sys
import time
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
# Download and extraction caches that their tools rebuild on demand. Stores
# that projects link into, toolchains and browser builds are not listed.
TOOL_CACHES = (
    ".npm/_cacache",
    ".cache/pnpm",
    ".cache/mise",
    ".cache/pip",
    ".cache/uv",
    ".cargo/registry/src",
)
TMP = Path("/tmp")
PROC = Path("/proc")
TMP_DAYS = 3
TMP_MIB = 1
REPORT_MIB = 100


def projects():
    # T3 worktrees are full checkouts. Other hidden trees stay private.
    for root in (core.HOME, storage.DATA / "workspace", core.HOME / ".t3/worktrees"):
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


def usage(path):
    """Allocated size of one file system, with the newest change time in it."""
    root = path.lstat()
    seen = {root.st_ino}
    size, newest, plain = root.st_blocks * 512, max(root.st_mtime, root.st_ctime), True
    for directory, dirs, files in os.walk(path, onerror=lambda error: None):
        for name in dirs + files:
            try:
                info = (Path(directory) / name).lstat()
            except OSError:
                continue
            if info.st_dev != root.st_dev:
                if name in dirs:
                    dirs.remove(name)
                plain = False
                continue
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                plain = False
            newest = max(newest, info.st_mtime, info.st_ctime)
            if info.st_ino not in seen:
                size += info.st_blocks * 512
                seen.add(info.st_ino)
    return size, newest, plain


def busy():
    """Paths that running processes hold open, map, run from or name in arguments."""
    paths = set()
    for process in PROC.iterdir():
        if not process.name.isdigit():
            continue
        links = [process / "cwd", process / "exe"]
        try:
            links += (process / "fd").iterdir()
        except OSError:
            pass
        for link in links:
            try:
                paths.add(os.readlink(link))
            except OSError:
                pass
        try:
            for line in (process / "maps").read_text(errors="replace").splitlines():
                fields = line.split(None, 5)
                if len(fields) == 6:
                    paths.add(fields[5])
            for word in (process / "cmdline").read_bytes().split(b"\0"):
                paths.update(part for part in os.fsdecode(word).split("=") if part.startswith("/"))
        except OSError:
            pass
    return paths


def stale(path, used):
    """Size of an owned temporary file or tree that is old, idle and plain.

    Small items stay: they free no memory and are often lock or PID files.
    """
    try:
        info = path.lstat()
    except OSError:
        return None
    if (
        path.name.startswith(".")
        or info.st_uid != os.geteuid()
        or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
        or path.is_mount()
        or any(item == str(path) or item.startswith(f"{path}/") for item in used)
    ):
        return None
    # Sockets and pipes mark a live service. Changes inside count as activity.
    size, newest, plain = usage(path)
    if not plain or size < TMP_MIB * 2**20 or newest > time.time() - TMP_DAYS * 86400:
        return None
    return size


def temporary():
    # Without a process table nothing shows which files are in use.
    if TMP.is_symlink() or not TMP.is_dir() or not PROC.is_dir():
        return
    used = busy()
    for path in sorted(TMP.iterdir()):
        size = stale(path, used)
        if size is not None:
            yield path, path.lstat(), size


def tool_caches():
    for name in TOOL_CACHES:
        path = core.HOME / name
        if path.is_symlink() or not path.is_dir() or path.resolve() != path or path.is_mount():
            continue
        info = path.lstat()
        if info.st_uid == os.geteuid():
            yield path, info, usage(path)[0]


def hidden():
    """Large private tool state to review by hand. Never removed here."""
    rows = []
    for path in core.HOME.iterdir():
        if path.name.startswith(".") and path.is_dir() and not path.is_symlink() and not path.is_mount():
            size = usage(path)[0]
            if size >= REPORT_MIB * 2**20:
                rows.append((size, path))
    return sorted(rows, reverse=True)


def repositories():
    """Original checkouts one level below the project roots, with their merge target."""
    for root in (core.HOME, storage.DATA / "workspace"):
        if root.is_symlink() or not root.is_dir():
            continue
        for path in sorted(root.iterdir()):
            if path.name.startswith(".") or path.is_symlink() or not (path / ".git").is_dir():
                continue
            base = core.git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD") or "origin/main"
            if base.startswith("origin/") and core.git(path, "rev-parse", "-q", "--verify", f"{base}^{{commit}}"):
                yield path, base


def merged(repo, commit, base):
    """Only history that the fetched default branch contains counts as merged."""
    return core.git(repo, "merge-base", "--is-ancestor", commit, base) == ""


def worktrees(repo):
    listing = core.git(repo, "worktree", "list", "--porcelain", "-z") or ""
    trees = []
    for block in listing.split("\0\0"):
        fields = dict(line.partition(" ")[::2] for line in block.split("\0") if line)
        if "worktree" in fields and "HEAD" in fields:
            trees.append(fields)
    return trees


def idle(tree, used):
    """A linked worktree without local changes, recent Git activity or a process inside."""
    path = Path(tree["worktree"])
    if "locked" in tree or "prunable" in tree or path.is_symlink() or not (path / ".git").is_file():
        return False
    if any(item == str(path) or item.startswith(f"{path}/") for item in used):
        return False
    args = ("-c", "core.fsmonitor=false")
    if core.git(path, *args, "status", "--porcelain", "--untracked-files=all") != "":
        return False
    admin = core.git(path, "rev-parse", "--absolute-git-dir")
    if not admin:
        return False
    try:
        items = [path, Path(admin) / "logs/HEAD", *Path(admin).iterdir()]
        newest = max(item.lstat().st_mtime for item in items if os.path.lexists(item))
    except OSError:
        return False
    return newest <= time.time() - TMP_DAYS * 86400


def merged_refs():
    """Worktrees and branches whose commits the default branch already contains."""
    used = busy() if PROC.is_dir() else None
    for repo, base in repositories():
        default = base.removeprefix("origin/")
        keep = {default}
        for index, tree in enumerate(worktrees(repo)):
            if index and used is not None and merged(repo, tree["HEAD"], base) and idle(tree, used):
                yield repo, base, "worktree", tree["worktree"], tree["HEAD"]
            elif "branch" in tree:
                keep.add(tree["branch"].removeprefix("refs/heads/"))
        heads = core.git(repo, "for-each-ref", "--format=%(objectname) %(refname:strip=2)", "refs/heads") or ""
        for line in heads.splitlines():
            commit, _, name = line.partition(" ")
            if name not in keep and merged(repo, commit, base):
                yield repo, base, "branch", name, commit
        # Ask the server, since remote-tracking refs can be stale.
        for line in (core.git(repo, "ls-remote", "--heads", "origin") or "").splitlines():
            commit, _, ref = line.partition("\t")
            name = ref.removeprefix("refs/heads/")
            if ref.startswith("refs/heads/") and name not in keep and merged(repo, commit, base):
                yield repo, base, "origin branch", name, commit


def drop(repo, base, kind, name, commit):
    """Check again, then let Git refuse anything that changed. False keeps the item."""
    if not merged(repo, commit, base):
        return False
    if kind == "worktree":
        tree = next((item for item in worktrees(repo)[1:] if item["worktree"] == name), None)
        if not tree or tree["HEAD"] != commit or not PROC.is_dir() or not idle(tree, busy()):
            return False
        return core.git(repo, "worktree", "remove", "--", name) is not None
    if kind == "branch":
        if core.git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{name}") != commit:
            return False
        return core.git(repo, "branch", "-D", "--", name) is not None
    ref = f"refs/heads/{name}"
    return core.git(repo, "push", f"--force-with-lease={ref}:{commit}", "origin", f":{ref}") is not None


def remove(path, info, what):
    # A concurrent installer could replace node_modules between projects.
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not os.path.samestat(info, current) or current.st_mtime_ns != info.st_mtime_ns:
            raise Failure(f"{what} replaced. Review boxctl clean --dry-run again.")
        if stat.S_ISDIR(current.st_mode):
            shutil.rmtree(path.name, dir_fd=parent)
        else:
            os.unlink(path.name, dir_fd=parent)
    finally:
        os.close(parent)


def show(title, rows):
    if rows:
        print(f"{title}:")
    for path, size in rows:
        print(f"  {size / 2**20:8.1f} MiB  {ascii(str(path))}")


def clean(run, yes):
    builds = []
    for project in projects():
        for path in candidates(project):
            if not ignored(project, path):
                continue
            info = path.stat()
            size = measure(path)
            if size is not None:
                builds.append((project, path, info, size))
    show("Build outputs", [(path, size) for _, path, _, size in builds])
    temp = list(temporary())
    show(f"Temporary files unchanged for {TMP_DAYS} days", [(path, size) for path, _, size in temp])
    caches = list(tool_caches())
    show("Tool caches", [(path, size) for path, _, size in caches])
    refs = list(merged_refs())
    if refs:
        print("Merged into the default branch:")
    for repo, _, kind, name, _ in refs:
        print(f"  {kind:>13}  {ascii(name)} in {ascii(str(repo))}")
    show("Hidden directories to review by hand, never removed", [(path, size) for size, path in hidden()])
    count = len(builds) + len(temp) + len(caches) + len(refs)
    if not count:
        run.note("No build outputs, temporary files, tool caches or merged branches to clean")
        return
    total = sum(size for *_, size in builds + temp + caches)
    run.note(
        f"{len(builds)} build directories, {len(temp)} temporary items, {len(caches)} tool caches "
        f"and {len(refs)} merged branches or worktrees, about {total / 2**20:.1f} MiB"
    )
    if run.dry:
        return
    if not yes:
        if not sys.stdin.isatty():
            raise Failure("Review boxctl clean --dry-run, then use --yes to remove the listed items")
        answer = input("Stop builds, installs and agents first. Remove the listed items? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            run.note("Nothing removed")
            return
    for project, path, info, size in builds:
        if (
            path not in candidates(project)
            or not ignored(project, path)
            or not os.path.samestat(info, path.stat())
            or info.st_mtime_ns != path.stat().st_mtime_ns
            or measure(path) != size
        ):
            raise Failure("Build directories changed. Review boxctl clean --dry-run again.")
    for _, path, info, _ in builds:
        remove(path, info, "Build directory")
    # Skip temporary files that a process picked up while the list was on screen.
    used = busy()
    removed = len(builds)
    for path, info, _ in temp:
        if stale(path, used) is not None:
            remove(path, info, "Temporary item")
            removed += 1
    for path, info, _ in caches:
        remove(path, info, "Tool cache")
    # Worktrees go first, so that their branches are free to delete.
    removed += len(caches) + sum(drop(*ref) for ref in refs)
    run.note(f"Removed {removed} of {count} items")
    if removed < count:
        run.note("Kept items that changed, are in use or that Git or the server refused to remove")
