"""Load the shared Bash prompt from the user's ~/.bashrc."""

import shlex

from . import core

SOURCE = core.ROOT / "shell/prompt.bash"


def line():
    path = shlex.quote(str(SOURCE))
    return f"[ ! -r {path} ] || . {path}"


def missing():
    """Leave a linked ~/.bashrc alone. Its owner decides whether to load the prompt."""
    path = core.HOME / ".bashrc"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        return False
    return not path.exists() or line().encode() not in path.read_bytes().splitlines()


def configure(run):
    if run.dry:
        run.note("Load the color Bash prompt from ~/.bashrc")
        return
    if missing():
        with (core.HOME / ".bashrc").open("a") as config:
            config.write(f"\n# Color prompt from boxctl.\n{line()}\n")
