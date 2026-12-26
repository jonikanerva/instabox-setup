"""Check CLI sessions and start an interactive login only on explicit request."""

import getpass
import json
import subprocess
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor

from . import core, terminal
from .doctor import Check

# Fixed arguments for status and interactive login. Never invoke a shell.
SERVICES = {
    "gh": (
        "auth status --hostname github.com --active",
        "auth login --hostname github.com --git-protocol https --web",
    ),
    "railway": ("whoami", "login --browserless"),
    "neon": ("me --output json --no-analytics", "profile create DEFAULT --api-key -"),
}
AGENTS = {
    "codex": ("login status", "login --device-auth"),
    "claude": ("auth status", "auth login"),
    "grok": ("whoami --format json", "login --device-auth"),
    "agy": ("login --status", "login --no-browser"),
}
PROVIDERS = SERVICES | AGENTS
LOGIN_NAMES = {name: "github" if name == "gh" else name for name in PROVIDERS}


def status(name, result):
    """Return only fixed labels. Provider output can contain identity and token data."""
    if result is None:
        return "UNKNOWN"
    if result.returncode:
        error = (result.stderr + result.stdout).lower()
        if any(
            marker in error
            for marker in (
                "not logged in",
                "not signed in",
                "unauthorized",
                "token is invalid",
                "to re-authenticate, run: gh auth login",
                "cannot run interactive auth in ci",
            )
        ):
            return "SIGNED_OUT"
        if name != "claude":
            return "UNKNOWN"
    if name in ("gh", "railway", "codex", "agy"):
        return "OK"
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return "UNKNOWN"
    if not isinstance(data, dict) or not data:
        return "UNKNOWN"
    if name == "neon":
        # A temporary, unclaimed project is accessible without an account.
        if data.get("auth_method") == "claimable":
            return "SIGNED_OUT"
        return "OK" if data.get("id") or data.get("login") or data.get("account_id") else "UNKNOWN"
    # Grok can exit successfully even when signed out.
    signed_in = data.get("isAuthenticated" if name == "grok" else "loggedIn")
    if signed_in is False:
        return "SIGNED_OUT"
    return "OK" if signed_in is True and not result.returncode else "UNKNOWN"


def session(name, path):
    args, _ = PROVIDERS[name]
    return status(name, core.probe(path, *args.split(), timeout=12))


def save_neon_key(command):
    print("Use an existing API key or create one on your Mac at")
    print(terminal.style("https://console.neon.tech/app/settings/api-keys", "cyan"))
    print(terminal.style("This replaces the DEFAULT credential on this box.", "yellow"), flush=True)
    # Refuse getpass's visible-input fallback if terminal echo cannot be disabled.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            prompt = terminal.style("Neon API key (hidden): ", "bold", stream=sys.stderr)
            key = getpass.getpass(prompt).strip()
        except getpass.GetPassWarning:
            raise core.Failure("Cannot hide input. Use an interactive SSH terminal.") from None
    try:
        if not key:
            raise core.Failure("Empty Neon API key. Nothing was saved.")
        return subprocess.run(
            command,
            cwd=core.HOME,
            input=key + "\n",
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    finally:
        del key


def login(run, provider):
    name = "gh" if provider == "github" else provider
    path = core.binary(name)
    if not path:
        raise core.Failure(f"{name} is missing. Run boxctl update first.")
    if not sys.stdin.isatty():
        raise core.Failure("Run boxctl login in an interactive terminal on the box.")
    label = terminal.LABELS[name]
    run.note(f"Sign in to {label}", color="bold")
    command = [path, *PROVIDERS[name][1].split()]
    try:
        if name == "neon":
            result = save_neon_key(command)
        else:
            # The vendor CLI owns the terminal. Never copy its prompts or codes to the log.
            result = subprocess.run(command, cwd=core.HOME, check=False)
    except (EOFError, KeyboardInterrupt):
        raise core.Failure("Sign-in cancelled.") from None
    if result.returncode:
        raise core.Failure(
            f"{label} sign-in failed (exit {result.returncode}). Retry boxctl login {provider}."
        )
    state = session(name, path)
    run.trace(f"{state} {label} sign-in")
    if state != "OK":
        raise core.Failure(f"Could not verify {label} sign-in. Run boxctl doctor.")
    print(terminal.style(f"Signed in to {label}.", "green"))


def checks(installation):
    paths = {row.name: row.path for row in installation if row.status == "OK"}

    def check(name):
        if path := paths.get(name):
            state = session(name, path)
            detail = {
                "OK": "signed in",
                "SIGNED_OUT": f"boxctl login {LOGIN_NAMES[name]}",
                "UNKNOWN": "could not verify, check connectivity and retry boxctl doctor",
            }[state]
        else:
            state, detail = "UNKNOWN", "fix installation with boxctl update first"
        return Check(f"{name} sign-in", state, detail, required=name in SERVICES)

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(check, PROVIDERS))
    states = {row.status for row in rows if not row.required}
    state = "UNKNOWN" if "UNKNOWN" in states else "SIGNED_OUT"
    if "OK" in states:
        state = "OK"
    rows.append(Check("Agent sign-in", state, "at least one of codex, claude, grok or agy"))
    return rows
