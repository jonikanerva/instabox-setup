# instabox-setup

Use `boxctl` to create and maintain Debian 13 amd64 web development machines.
Each new box starts from a fresh `universal` template. T3 Code for Mac connects
over SSH and manages the remote runtime. Every machine gets its own T3 home.

| Where | Command | Result |
| --- | --- | --- |
| Mac | `boxctl create box-2` | Create or repair the box and verify its SSH alias |
| Linux box | `boxctl update` | Install missing tools, update the system and check local health |
| Linux box | `boxctl doctor` | Diagnose local problems without installing or upgrading anything |

Use `--dry-run` with `create` or `update` for a preview without changing
files or contacting InstaBox. Use `boxctl doctor --json` for agents.

## Set up the Mac once

Use Python 3.11+, Git, OpenSSH and an authenticated [InstaBox CLI](https://instabox.sh/docs/reference/cli).
Clone this repository into `~/Sites/instabox-setup` if needed. For an
existing clone, start with the `cd` command. After the first release, use
a clean checkout of `main`.

```sh
git clone https://github.com/jonikanerva/instabox-setup.git "$HOME/Sites/instabox-setup"
cd "$HOME/Sites/instabox-setup"
git fetch origin
git switch main
git pull --ff-only origin main
export PATH="$HOME/Sites/instabox-setup/bin:$PATH"
```

Put the export in `~/.zshrc` to keep it across sessions, or use
`bin/boxctl` from the checkout. The Mac only needs this repository.
Before each real `create` or `update`, boxctl fetches `origin/main`,
fast-forwards its own checkout and restarts if the code changed.
Local edits, unexpected origins and divergent histories stop the operation.

## Create a box and open it in T3 Code

Use a paid InstaBox plan that supports the `universal` template, 2 vCPUs,
4 GiB of memory and a 10-minute idle timeout. Creation can incur charges.
The box uses the standard persistent disk. Boxctl does not fall back to
a different size or template.

```sh
boxctl create box-2 --dry-run
boxctl create box-2
```

The terminal shows the current step as setup runs. Boxctl streams the
bootstrap script through `instabox exec` on the selected machine. Keep the
terminal open until the SSH check finishes.

Once the SSH check passes, open **Settings → Environments → Add environment
→ SSH** in T3 Code for Mac and enter `box-2`. T3 downloads its runtime to
the box, starts or reuses the server and forwards ports. The same alias
works in a terminal with `ssh box-2`. No T3 Connect subscription, public
T3 port or Tailscale setup is required. Leave the separate InstaBox T3
integration off to avoid a second environment on the same machine.

### What creation changes

- **On the box** — [bootstrap.sh](bootstrap.sh) checks for inherited T3
  state and common sign-in files. It clones the published setup revision,
  runs `boxctl update` and checks for inherited state again. It adds
  `~/.local/bin` to the login PATH in `~/.profile` if needed. Creation
  disables Vault and secret delivery. Sign in to providers separately.
- **On the Mac** — boxctl gets the SSH settings for the returned machine
  ID from `instabox ssh-config`. It writes `~/.ssh/instabox/box-2.conf` and
  prepends one Include line to `~/.ssh/config`. Existing named aliases,
  edited generated files and symlinks at the managed paths block setup.
  Recreating a deleted machine under the same name replaces its unchanged
  managed alias with the new machine ID.
- **Before reporting success** — boxctl checks the destination, connects
  with OpenSSH in batch mode and confirms that a non-interactive login
  shell finds `boxctl`, `claude`, `codex`, `agy` and `grok`.

### Certificate renewal and idle time

The SSH alias uses the CLI's identity, short-lived certificate and trusted
host file. Strict host checking stays on. An OpenSSH Match rule runs the
[renewal helper](boxctl/ssh_cert.py) for that alias. It calls
`instabox ssh-cert` only if the certificate is missing or close to expiry,
or the cached expiration is missing. Parallel sessions share a lock.
A failed renewal blocks the connection. Keep the controller checkout,
Python interpreter and InstaBox CLI in place and stay signed in on the Mac.

There is no scheduled refresh. Resolving a named alias, even with `ssh -G`,
can renew a certificate. Renewal and SSH connections can wake an automatically
paused box. Disconnect unused environments in T3 to avoid repeated wakeups.
Use `instabox resume box-2` after a manual pause or `instabox start box-2`
after a stop.

### Retry an interrupted installation

Run `boxctl create box-2` again on the Mac. Only a confirmed missing name
starts a new billable machine. A lookup error stops the command. The
controller checks the template and the boxctl metadata tag before it uses
the existing machine ID. It refuses unrelated machines and setups in progress.
The first release did not set a tag. For those machines, a failed boxctl
update in the setup log and a clean setup checkout are both required.

On a retry, boxctl fast-forwards the clean checkout, checks local health,
repairs missing or broken components, then verifies SSH again. It preserves
sign-ins and T3 state after initial setup. On boxes from the first release, the original InstaBox
`setupStatus` describes the first script and can still say `failed` after a
successful repair. Check for `box-2 is ready` and run `boxctl doctor` on the
box. Use `boxctl update` for a full upgrade.

InstaBox limits each setup attempt to ten minutes. A failed attempt can
leave a billable machine. Use `instabox get box-2` to inspect it and
`instabox ssh box-2` for direct access if alias setup failed. Deleting a
box also deletes its local T3 history and files. Save work first.

### Failure logs

Each real command opens one private log in the system temporary directory.
On failure it prints a `cat` command on stderr. The Mac's `create` log
includes the Linux steps as InstaBox streams them. Logs show
steps, package names, exit codes and recognised errors. They exclude raw
tool output and credentials. A successful run removes its own log.
Earlier failure logs remain until you or the system remove them. Dry runs
do not write logs.

See [T3 desktop-managed SSH](https://t3.codes/docs/remote-access),
[InstaBox SSH](https://instabox.sh/docs/access/ssh) and
[automatic pause and wake](https://instabox.sh/docs/machines/auto-pause).

## Maintain a Linux box

Use the normal development user. New machines already have both checkouts.
To adopt an existing machine, clone this repository into `~/instabox-setup`
first and run `~/instabox-setup/bin/boxctl update`. Keep `~/.local/bin` in
the login PATH. The template must supply Bash, Node.js, npm, the InstaBox
CLI, the GitHub CLI and Docker APT sources, and passwordless sudo.

```sh
boxctl update
boxctl doctor --json
```

- `update` refreshes APT, installs missing packages and runs an upgrade
  without removals. Debian can restart services. A pending Docker upgrade
  is deferred when containers are running.
- It links `boxctl` and clones or fast-forwards
  [agent-setup](https://github.com/jonikanerva/agent-setup) in `~/agent-setup`.
  It links Claude and Codex roles and skills. Conflicting files and
  unrelated links are preserved.
- The [base tools](profiles/base.toml) include GitHub CLI, mise, rustup,
  Claude Code, Codex, Antigravity (`agy`), and Grok Build (`grok`).
  The [web tools](profiles/web.toml) add Docker, PostgreSQL clients,
  browser libraries, Railway and Neon. Existing npm tools keep
  their known prefix. New ones use a user-owned prefix. Vendor installers
  run as the user. The unified Grok installer upgrades stock Grok 1.x.
  Later updates use `grok update`. Sign in to services on each machine as needed.
- T3 Desktop manages the T3 runtime. Projects own their runtime pins and
  headless browser installations. Boxctl leaves existing T3 services,
  desktop environments and browsers alone. InstaBox owns the kernel and
  system Node/npm.
- `update` runs the same checks as `doctor` after maintenance. Independent
  steps can finish after an error. Fix the reported problem and rerun
  `update`. The per-user lock is in `~/.local/state/boxctl`.
  Schedule updates yourself. There is no automatic rollback.

`doctor` checks local packages, CLI versions, disk space, Docker, competing T3
services, Git checkouts and links. It uses the last fetched Git refs.
It does not query release feeds, refresh APT, test remote access or check
account sign-ins. Exit 0 means success, 1 means a check or
maintenance step needs attention, and 2 indicates a usage or operational error.

## Development

```sh
bash -n bootstrap.sh
python3 -B -m unittest discover -s tests -v
bin/boxctl --help
bin/boxctl create example --dry-run
```

Tests use temporary homes, Git repositories, OpenSSH configuration parsing
and simulated external operations. In an authorized live trial, create two
boxes from a Mac and check that their T3 environment IDs differ and survive
maintenance, idle pause and restart. Test renewal after certificate expiry,
idle billing with T3 connected and disconnected, a representative build,
and headless browser tests within 4 GiB. Remove trial boxes when finished.
