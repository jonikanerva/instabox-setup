"""Check the development user's CLI sessions without starting sign-in flows."""

import json
from concurrent.futures import ThreadPoolExecutor

from . import core
from .doctor import Check

# Status arguments and instructions for a person in an SSH session.
SERVICES = {
    "gh": (
        "auth status --hostname github.com --active",
        "gh auth login --hostname github.com --git-protocol https --web",
    ),
    "railway": ("whoami", "railway login --browserless"),
    "neon": (
        "me --output json --no-analytics",
        "neon login  # SSH steps in ~/instabox-setup/README.md",
    ),
}
AGENTS = {
    "codex": ("login status", "codex login --device-auth"),
    "claude": ("auth status", "claude auth login"),
    "grok": ("whoami --format json", "grok login --device-auth"),
    "agy": ("login --status", "agy login --no-browser"),
}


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


def checks(installation):
    paths = {row.name: row.path for row in installation if row.status == "OK"}

    def check(item):
        name, (args, login) = item
        if path := paths.get(name):
            state = status(name, core.probe(path, *args.split(), timeout=12))
            detail = {
                "OK": "signed in",
                "SIGNED_OUT": login,
                "UNKNOWN": "could not verify, check connectivity and retry boxctl doctor",
            }[state]
        else:
            state, detail = "UNKNOWN", "fix installation with boxctl update first"
        return Check(f"{name} sign-in", state, detail, required=name in SERVICES)

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(check, (SERVICES | AGENTS).items()))
    states = {row.status for row in rows if not row.required}
    state = "UNKNOWN" if "UNKNOWN" in states else "SIGNED_OUT"
    if "OK" in states:
        state = "OK"
    rows.append(Check("Agent sign-in", state, "at least one of codex, claude, grok or agy"))
    return rows
