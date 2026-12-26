"""Set up a machine-specific SSH alias on the controller."""

import hashlib
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

from . import core, ssh_cert
from .core import Failure


def checked_path(value):
    # Paths appear in both OpenSSH directives and a shell-quoted Match command.
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or re.search(r"""[\x00-\x1f%\\'"\x7f$*?\[\]]""", value)
    ):
        raise Failure("Unsupported SSH file path")
    return value


def paths(name):
    directory = core.HOME / ".ssh"
    alias = directory / "instabox" / f"{name}.conf"
    include = f'Include "{checked_path(str(alias))}"\n'
    return directory / "config", alias, include


def generated(name, body):
    digest = hashlib.sha256(body.encode()).hexdigest()
    return f"# Managed by boxctl for {name} {digest}\n{body}"


def existing(name):
    config, alias, include = paths(name)
    for path in (config.parent, alias.parent, config, alias):
        if path.is_symlink():
            raise Failure(f"SSH symlink left alone at {path}")
    for directory in (config.parent, alias.parent):
        if directory.exists() and not directory.is_dir():
            raise Failure(f"Expected an SSH directory at {directory}")
    for path in (config, alias):
        if path.exists() and not path.is_file():
            raise Failure(f"Expected a regular SSH file at {path}")
    content = config.read_bytes() if config.exists() else b""
    if alias.exists():
        source = alias.read_bytes()
        body = source.partition(b"\n")[2].decode(errors="replace")
        if source != generated(name, body).encode():
            raise Failure(f"Existing or edited SSH configuration left alone at {alias}")
    if include.encode() in content and include.encode() not in content.splitlines(keepends=True):
        raise Failure("Conflicting SSH include")
    return content


def preflight(name):
    if not shutil.which("ssh") or not shutil.which("instabox"):
        raise Failure("The controller needs OpenSSH and the authenticated InstaBox CLI")
    config, alias, include = paths(name)
    content = existing(name)
    if config.exists() and not (
        alias.exists() and include.encode() in content.splitlines(keepends=True)
    ):
        # OpenSSH resolves user includes. Avoid taking over an existing named host.
        result = core.probe("ssh", "-vG", "-F", str(config), name)
        if result is None or result.returncode:
            raise Failure("Cannot read the controller's SSH configuration")
        if re.search(rf"Applying options for {re.escape(name)}$", result.stderr, re.M | re.I):
            raise Failure(f"SSH alias {name} already exists. Choose a different machine name.")
        if f"hostname {name.lower()}" not in result.stdout.lower().splitlines():
            raise Failure(f"SSH already redirects {name}. Choose a different machine name.")


def write_private(path, content, *, validate=None):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content if isinstance(content, bytes) else content.encode())
            stream.close()
            if validate:
                validate(temp)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def settings(machine, data):
    # Reconstruct the small set of required options. Never install arbitrary directives.
    try:
        gateway, port = data["hostName"], data["port"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", gateway):
            raise ValueError
        if type(port) is not int or not 1 <= port <= 65535 or data["user"] != machine:
            raise ValueError
        certificate = checked_path(data["certificateFile"])
        end = ssh_cert.expiry(data, machine, certificate, "certificateExpiresAt")
        if not isinstance(data["config"], str):
            raise ValueError
        options = {}
        for line in data["config"].splitlines():
            parts = line.split(None, 1)
            if parts and parts[0] in ("IdentityFile", "UserKnownHostsFile"):
                if len(parts) != 2 or parts[0] in options:
                    raise ValueError
                options[parts[0]] = checked_path(parts[1].removeprefix('"').removesuffix('"'))
        return gateway, port, options["IdentityFile"], options["UserKnownHostsFile"], certificate, end
    except (KeyError, TypeError, ValueError, OverflowError):
        raise Failure("Invalid InstaBox SSH configuration. Check the CLI version.") from None


def configure(name, machine, data):
    gateway, port, key, known, cert, end = settings(machine, data)
    config, alias, include = paths(name)
    original = existing(name)
    stamp = core.STATE / f"{machine}.expiry"
    helper = core.ROOT / "boxctl/ssh_cert.py"
    cli = shutil.which("instabox")
    if not cli:
        raise Failure("InstaBox CLI missing")
    command = shlex.join(
        [
            checked_path(sys.executable),
            "-I",
            "-B",
            checked_path(str(helper)),
            checked_path(os.path.abspath(cli)),
            machine,
            cert,
            checked_path(str(stamp)),
        ]
    )
    # Match runs before OpenSSH loads its certificate. Abort if renewal fails.
    block = f"""Host {name}
  HostName {gateway}
  Port {port}
  User {machine}
  IdentityFile "{key}"
  CertificateFile "{cert}"
  IdentitiesOnly yes
  UserKnownHostsFile "{known}"
  StrictHostKeyChecking yes
  UpdateHostKeys no
  ForwardAgent no
  ControlPath none
Match originalhost {name} !exec "{command}"
  ProxyCommand /usr/bin/false
"""
    config.parent.mkdir(mode=0o700, exist_ok=True)
    write_private(stamp, str(end))
    # Check the generated file in isolation before making it part of all SSH invocations.
    write_private(
        alias,
        generated(name, block),
        validate=lambda path: check_destination(name, machine, gateway, port, "-F", str(path)),
    )
    if include.encode() not in original.splitlines(keepends=True):
        if existing(name) != original:
            raise Failure("SSH configuration changed during setup. Check the managed include.")
        write_private(config, include.encode() + original)
    verify(name, machine, gateway, port)


def check_destination(name, machine, gateway, port, *options):
    effective = core.output("ssh", "-G", *options, name, timeout=100)
    required = {f"hostname {gateway}", f"user {machine}", f"port {port}", "identitiesonly yes"}
    if (
        not effective
        or not required.issubset(effective.splitlines())
        or "proxycommand /usr/bin/false" in effective.splitlines()
    ):
        raise Failure("The effective SSH alias does not target the new machine")


def verify(name, machine, gateway, port):
    # Inspect the actual alias used by the desktop, then run a non-interactive login shell.
    check_destination(name, machine, gateway, port)
    checks = " && ".join(
        f"command -v {tool} >/dev/null" for tool in ("boxctl", "claude", "codex", "agy", "grok")
    )
    result = core.probe(
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=30",
        name,
        shlex.join(["sh", "-lc", checks]),
        timeout=120,
    )
    if result is None or result.returncode:
        raise Failure(f"Check ssh {name} and the provider commands on its login PATH")
