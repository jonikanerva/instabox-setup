"""Human-readable output. Keep styling out of reports, logs and provisioning."""

import os
import sys

COLORS = {"bold": "1", "dim": "2", "green": "1;32", "yellow": "1;33", "red": "1;31", "cyan": "36"}
LABELS = {
    "gh": "GitHub",
    "railway": "Railway",
    "neon": "Neon",
    "codex": "Codex",
    "claude": "Claude Code",
    "grok": "Grok Build",
    "agy": "Antigravity",
}


def style(text, color, *, stream=None):
    if (
        not (stream or sys.stdout).isatty()
        or "NO_COLOR" in os.environ
        or os.environ.get("TERM") == "dumb"
    ):
        return text
    return f"\033[{COLORS[color]}m{text}\033[0m"


def summary(installation, sign_ins, ready, profile):
    problems = {row.name: row for row in installation if row.required and row.status != "OK"}
    signed_in, unknown = [], []
    services, choices, optional = [], [], []
    if sign_ins:
        # The final check combines the individual agent results into one requirement.
        *providers, agents = sign_ins
        for row in providers:
            name = row.name.removesuffix(" sign-in")
            label = LABELS.get(name, name)
            if row.status == "OK":
                signed_in.append(label)
            elif name in problems:
                continue
            elif not row.required and agents.status == "OK":
                if row.status == "SIGNED_OUT":
                    optional.append(row.detail)
            elif row.status == "UNKNOWN":
                unknown.append(label)
            elif row.required:
                services.append((label, row.detail))
            else:
                choices.append((label, row.detail))

    state = style("Ready", "green") if ready else style("Not ready", "yellow")
    installation_status = "Installation needs attention" if problems else "Installation OK"
    print(f"{state}  {style('|', 'dim')}  {installation_status}")
    if signed_in:
        print(style("Signed in", "green") + "  " + ", ".join(signed_in))
    for row in installation:
        if row.status == "WARN":
            print(f"{style('WARN', 'yellow')}  {row.name}  {row.detail}")

    steps = 0

    def step(title):
        nonlocal steps
        steps += 1
        print()
        print(style(f"{steps}. {title}", "bold"))

    if problems:
        step("Fix installation problems")
        for row in problems.values():
            print(f"   {style(row.status, 'red')}  {row.name}  {row.detail}")
        if any(name in profile.packages or name in profile.tools for name in problems):
            print("   Run boxctl update to fix installation issues.")
    if unknown:
        step("Check connectivity and CLI status")
        print(f"   {style('UNKNOWN', 'yellow')}  Could not verify {', '.join(unknown)}")
    for title, commands in (
        ("Sign in to each listed service on this box", services),
        ("Choose ONE agent and sign in on this box", choices),
    ):
        if commands:
            step(title)
            for label, command in commands:
                print(f"   {label:12} {style(command, 'cyan')}")
    if not ready:
        step("Run boxctl doctor again")
    if optional:
        print()
        print(style("Optional agent sign-ins", "bold"))
        for command in optional:
            print(style(command, "cyan"))
