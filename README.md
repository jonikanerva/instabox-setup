# instabox-setup

Use `boxctl` to create and maintain Debian 13 amd64 web development machines.
Each box starts from the InstaBox `agent-browser` template with its own home.
Each box can become a separate T3 Code environment.

| Where | Command | Result |
| --- | --- | --- |
| Mac | `boxctl create box-2` | Create a machine, install the web tools and check the installation |
| Mac | `boxctl link-t3 box-2` | Optionally sign this box in to T3 Connect |
| Linux box | `boxctl update` | Install missing tools, update the system and check local health |
| Linux box | `boxctl doctor` | Diagnose local problems without installing or upgrading anything |

Use `--dry-run` with the first three commands to preview the work. Use
`boxctl doctor --json` for agents. A dry run does not fetch updates, contact
InstaBox, start a service or authorize a device.

## Set up the Mac once

Use Python 3.11+, Git and an authenticated [InstaBox CLI](https://instabox.sh/docs/reference/cli).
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
Before each real `create`, `link-t3` or `update`, boxctl fetches `origin/main`,
fast-forwards its own checkout and restarts if the code changed.
Local edits, unexpected origins and divergent histories stop the operation.

## Create a box

```sh
boxctl create box-2 --dry-run
boxctl create box-2
```

Creation can incur charges. The controller disables Vault and secret delivery.
[bootstrap.sh](bootstrap.sh) checks for existing T3 state and common sign-in
files, clones this repository in the new home, checks the controller revision,
runs `boxctl update` and repeats the identity checks. It never signs in.
InstaBox limits setup to ten minutes. If setup fails, inspect
`instabox get box-2` and the existing machine before retrying. A failed
setup can leave a billable machine.

## Choose how to reach T3 Code

Both options run agents on the box. The T3 data directory holds the
environment identity and history. Keep it local to that machine. Never
copy it from another box. Use one server for that home.

### T3 Connect

Run this once from a private terminal on the Mac after creation.

```sh
boxctl link-t3 box-2
```

Boxctl resolves the name to a machine ID and opens an interactive SSH
session for setup. It runs `t3 up --connect --no-lan --headless` on the box.
Complete the sign-in on your device. Keep the link and code private.
Boxctl does not capture the sign-in output in setup metadata or maintenance
logs. It checks the user service and Connect settings, then names the new
environment `box-2`. Confirm the connection in T3 Code on your device.

The background service lets devices signed in to your T3 account find the
box. An already connected machine keeps its existing name and identity.
If an earlier sign-in was interrupted, review `t3 status` before proceeding.
Boxctl will not switch an existing T3 home, restart a service or disable the
separate [InstaBox T3 integration](https://instabox.sh/docs/use-cases/ade/t3-code).
That integration can use a second server and a different home.

### SSH in T3 Code for Mac

Skip `link-t3`. Run `instabox ssh-config box-2` on the Mac and add the
printed Host block to `~/.ssh/config` once. Use the alias in T3 Code under
Settings → Environments → Add environment → SSH. T3 Code installs its
runtime, starts or reuses a server and manages the tunnel. Check that
the provider commands are on the remote login PATH.

```sh
ssh box-2 'sh -lc "command -v claude codex"'
```

Use the alias from the Host block if it differs. Refresh an expired
certificate with `instabox ssh-cert box-2`. An ordinary SSH connection can
wake an automatically paused box. For Connect, use `instabox wake box-2`
if the box is offline after an idle pause. A manually stopped or suspended
machine requires `instabox start` or `instabox resume`.

See [T3 remote access](https://t3.codes/docs/remote-access),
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
  Claude Code, Codex, Antigravity (`agy`), Grok Build (`grok`) and T3.
  The [web tools](profiles/web.toml) add Docker, PostgreSQL clients,
  Chromium, browser libraries, Railway and Neon. Existing npm tools keep
  their known prefix. New ones use a user-owned prefix. Vendor installers
  run as the user. Sign in to your services on each machine as needed.
- Use `t3 update` separately during downtime for an existing T3 CLI.
  Updating it can restart the server and interrupt active work. InstaBox
  owns the kernel and system Node/npm. Each project owns its runtime pins.
- `update` runs the same checks as `doctor` after maintenance. Independent
  steps can finish after an error. Fix the reported problem and rerun
  `update`. The per-user lock and summary log are in `~/.local/state/boxctl`.
  Schedule updates yourself. There is no automatic rollback.

`doctor` checks local packages, CLI versions, disk space, Docker, T3 service
configuration, Git checkouts and links. It uses the last fetched Git refs.
It does not query release feeds, refresh APT, test remote access or check
account sign-ins. A box without a Connect service can pass. Two active
T3 services need manual review. Exit 0 means success, 1 means a check or
maintenance step needs attention, and 2 indicates a usage or operational error.

## Development

```sh
bash -n bootstrap.sh
python3 -B -m unittest discover -s tests -v
bin/boxctl --help
bin/boxctl create example --dry-run
bin/boxctl link-t3 example --dry-run
```

Tests isolate homes, use temporary Git repositories and simulate external
operations. In an authorized live trial, create two boxes, check the login
PATH and connect each one separately. Confirm distinct T3 environment IDs.
Verify that each ID survives update, pause/resume and stop/start. Test a
representative project and remove trial machines when finished.
