# instabox-setup

Use `boxctl` to create and maintain Debian 13 amd64 web development machines.
Each new box starts from a fresh `universal` template. T3 Code for Mac connects
over SSH and manages the remote runtime. Every machine gets its own T3 home.

| Where | Command | Result |
| --- | --- | --- |
| Mac | `boxctl create box-2` | Create a box or configure an existing one and verify SSH |
| Linux box | `boxctl update` | Install missing tools, update the system and check local health |
| Linux box | `boxctl clean` | Review and remove build outputs, stale files, caches and merged branches |
| Linux box | `boxctl doctor` | Check installation and sign-ins, then show how to finish setup |
| Linux box | `boxctl login <name>` | Sign in to one service or agent and verify the session |

Use `--dry-run` with `create`, `update` or `clean` for a preview without changing
files or contacting InstaBox. On the box, `update` shows progress and
`doctor` lists the steps left to take. Use `boxctl doctor --json` for all
checks, versions and paths. Set `NO_COLOR=1` to turn off terminal colors.
Pipes, logs and JSON output always use plain text.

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

Use a paid InstaBox plan that supports the `universal` template, 4 vCPUs,
8 GiB of memory, a 50 GiB data disk and a 10-minute idle timeout.
Creation and disk growth can incur [charges](https://instabox.sh/docs/account/pricing#disk).
Check the workspace's allocated space with `instabox usage` on the Mac.

```sh
boxctl create box-2 --dry-run
boxctl create box-2
```

The terminal shows the current step as setup runs. Boxctl streams the
bootstrap script through `instabox exec` on the selected machine. Keep the
terminal open until the SSH check finishes.

InstaBox allocates the template disk first. The controller grows a smaller
`/data` disk to **50 GiB** by machine ID and verifies the result. Run
`boxctl create box-2` again on the Mac to apply this minimum to a managed
box. Larger disks stay unchanged. For paused, manual or legacy boxes, setup runs
before the resize so the machine is awake and its checkout has been checked.
Boxctl never requests a restart or shrink. If online growth fails, check
the machine and quota before retrying. `boxctl update` on Linux cannot
change the cloud allocation.

Once the SSH check passes, open **Settings → Environments → Add environment
→ SSH** in T3 Code for Mac and enter `box-2`. T3 downloads its runtime to
the box, starts or reuses the server and forwards ports. The same alias
works in a terminal with `ssh box-2`. No T3 Connect subscription, public
T3 port or Tailscale setup is required. Leave the separate InstaBox T3
integration off to avoid a second environment on the same machine.

### Use a box you set up by hand

Keep the original machine and run the same command on the Mac. For a box
named `box-1`, run

```sh
boxctl create box-1 --dry-run
boxctl create box-1
ssh box-1
```

The preview is offline. The real command looks up the name. Check it
carefully because a missing name creates a new billable machine.
For an untagged `agent-browser` or `universal` box, review the machine ID
and any disk growth, then type `yes` in the terminal. Declining, pressing
Enter or running without a terminal stops before remote setup.

Boxctl checks for Debian 13 amd64, Python 3.11+, Git and passwordless sudo.
It clones `~/instabox-setup` if absent or fast-forwards a clean `main`
checkout. It checks the template tools, repairs missing or broken components
and sets up the same SSH alias and certificate renewal as on a new box.
Repairs can upgrade Debian packages and apply the [storage defaults](#storage-defaults).
Projects, T3 history, sign-ins, CPU and memory stay in place. If the Mac
already has a hand-written `Host box-1` entry, move it to a different alias
before setup. Boxctl leaves it alone.

After Linux setup succeeds, the Mac remembers the machine ID, name and
template under `~/.local/state/boxctl`. Rerun `boxctl create box-1` to
finish an interrupted resize or SSH setup, or to repair the box later.
A different Mac or a replacement machine needs its own confirmation.

### Finish setup on the box

SSH verifies access to the machine. Each box still needs its own CLI
sign-ins. From the Mac, run `ssh box-2` or open a terminal in that T3
environment. Run `boxctl doctor` there as the development user.

Sign in to **all three services** and **at least one agent**. Run the
commands that `doctor` shows, one at a time in the box terminal.
Open any sign-in links on your Mac. Keep login URLs, codes and tokens
out of chat and logs.

| Service | Run on the box |
| --- | --- |
| [GitHub](https://cli.github.com/manual/gh_auth_login) | `boxctl login github` |
| [Railway](https://docs.railway.com/cli/login) | `boxctl login railway` |
| [Neon](#save-a-neon-api-key) | `boxctl login neon` |

| Agent | Run on the box |
| --- | --- |
| [Codex](https://learn.chatgpt.com/docs/auth?surface=cli) | `boxctl login codex` |
| [Claude Code](https://code.claude.com/docs/en/cli-reference) | `boxctl login claude` |
| Grok Build | `boxctl login grok` |
| [Antigravity](https://antigravity.google/docs/install/?tab=cli) | `boxctl login agy` |

Run `boxctl doctor` again. **Ready** means the installation and required
sign-ins passed. Once you sign in to one agent, `doctor` lists the remaining
signed-out agents under **Optional agent sign-ins**. Each login command
appears on its own line so you can copy it directly.

If a check says `UNKNOWN`, follow its hint and retry. Recreating the box
is unnecessary. The InstaBox account stays on the Mac.

#### Save a Neon API key

Use a key you already have or [create a key in the Neon Console](https://console.neon.tech/app/settings/api-keys)
on your Mac. One key can work on multiple boxes. A separate key per box
lets you revoke access to one machine independently.

Run this in an interactive terminal **on the box**. Paste the key only
at the hidden prompt and press Enter.

```sh
boxctl login neon
```

Boxctl sends the key to `neon profile create DEFAULT --api-key -` through
standard input. The key stays out of command arguments, shell history,
environment variables and boxctl logs. The Neon CLI saves the key in the
user's `DEFAULT` profile and replaces any previous credential there.

If the environment already supplies `NEON_API_KEY` as a secret, skip the
profile command. [The Neon CLI](https://neon.com/docs/cli/login) uses the
environment variable first. Boxctl never distributes keys to new machines.

### What creation changes

- **On a new box** — [bootstrap.sh](bootstrap.sh) checks for inherited T3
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
controller checks the template and boxctl metadata before using an existing
machine ID. It refuses unknown boxctl tags, unsupported templates and
setups in progress. An untagged box with a failed setup must have both the
first release's boxctl failure message and a clean setup checkout. Other
untagged boxes follow the [manual setup flow](#use-a-box-you-set-up-by-hand).

On a retry, boxctl fast-forwards the clean checkout, checks local health,
repairs missing or broken components, then verifies SSH again. It preserves
sign-ins and T3 state after initial setup. On boxes from the first release, the original InstaBox
`setupStatus` describes the first script and can still say `failed` after a
successful repair. Check for `Installation and SSH checks passed` and run `boxctl doctor` on the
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
For Linux-only maintenance on a manual box, clone this repository into
`~/instabox-setup` first and run `~/instabox-setup/bin/boxctl update`.
Only `create` on the Mac configures SSH. Keep `~/.local/bin` in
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
- `update` checks the installation after maintenance. It does not require
  sign-ins, so it also works during provisioning. Independent steps
  can finish after an error. Fix the reported problem and rerun
  `update`. The per-user lock is in `~/.local/state/boxctl`.
  Schedule updates yourself. There is no automatic rollback.

### Shell prompt

Setup and update add one line to `~/.bashrc`. The line loads
[shell/prompt.bash](shell/prompt.bash) in interactive Bash sessions. The
login shell does not change. A linked `~/.bashrc` is left alone. Open a new
shell to see the prompt:

```text
joni on box-2 in ~/app at main ✱ ✭ 1↑2↓
$
```

| Symbol | Meaning |
| --- | --- |
| `✱` | Untracked files |
| `✈` | Added files |
| `✭` | Modified files |
| `➦` | Renamed files |
| `✗` | Deleted files |
| `✂` | Merge conflicts |
| `1↑2↓` | One commit to push and two commits to pull |

The prompt uses the last fetched Git refs. The prompt never contacts a
remote. To use your own prompt, set `PS1` after the boxctl line in
`~/.bashrc`. Keep the boxctl line, because `update` adds a missing line again.

### Storage defaults

- On a stock box, setup and update replace the active 4 GiB InstaBox
  swap file with **1 GiB** at the same path. The existing boot entry stays
  in place. The original file stays available for recovery until the
  replacement is active. If activation fails, boxctl restores and reactivates
  the original. Allow 1.5 GiB free for staging. If memory is busy, stop
  builds and retry. Disabled, unrecognized and custom-sized swap are left
  alone. See [InstaBox swap](https://instabox.sh/docs/account/limits#out-of-memory-and-swap)
  to choose another size manually.
- New user configurations disable incremental compilation in
  `~/.cargo/config.toml` and use one pnpm store at
  `~/.local/share/pnpm/store` via `~/.config/pnpm/config.yaml`. Existing
  configuration files and links take precedence, including `~/.cargo/config`.
  Projects still choose their tool versions. Set `CARGO_INCREMENTAL=1`
  for a build that needs incremental compilation.
- `boxctl doctor` warns below 8 GiB free on `/data` or 2 GiB on `/`, and
  when `/tmp` is 80% full. A `WARN` is advisory in text and JSON. Below
  1 GiB free on either disk the check fails. The controller and `update`
  never clean projects automatically.

### Clean build outputs, temporary files and caches

Stop builds, installs, development servers and agents before cleanup.
Preview the paths and estimated sizes, then confirm removal in the terminal.

```sh
boxctl clean --dry-run
boxctl clean
```

For unattended cleanup use `boxctl clean --yes`. The command lists five
groups and removes the first four. Removal is permanent.

- **Build outputs.** This scans Git projects under your home,
  `/data/workspace` and the T3 worktrees in `~/.t3/worktrees`, including
  nested packages. Only Git-ignored directories without tracked files
  qualify. Cargo projects need a cache tag in `target` and only
  `target/debug` and `target/release` are removed. Web projects can clear
  `.next/cache`, `.turbo/cache`, `.parcel-cache`, and the `.cache`, `.vite`
  and `.vitest-cache` directories inside `node_modules`. The command skips
  linked output directories, other hidden project trees and nested checkouts
  inside outputs. Rebuild or run the project's tests to regenerate outputs.
- **Temporary files.** `/tmp` is kept in memory and only empties on a
  restart, which a suspended box rarely gets. The command removes your own
  files and directories at the top of `/tmp` of 1 MiB or more when nothing
  inside changed for 3 days. It keeps hidden entries, links, trees with
  sockets or pipes, and anything a running process has open, runs from or
  names in its arguments.
- **Tool caches.** The npm, pnpm metadata, mise, pip and uv download caches
  and Cargo's extracted registry sources. The tools fetch or unpack them
  again on demand. Installed dependencies, the shared pnpm store, toolchains
  and Playwright browsers stay in place.
- **Merged branches and worktrees.** This checks the Git repositories
  directly under your home and `/data/workspace` that have an `origin`.
  A branch counts as merged when the fetched default branch, such as
  `origin/main`, contains its last commit. Squashed or rebased merges do
  not count, and work that is not merged is never removed. The command
  deletes merged local branches and merged branches on `origin`, which it
  reads with `git ls-remote` during the preview too. It removes a linked
  worktree, including T3 worktrees, when its commit is merged, it has no
  changed or untracked files, Git recorded no activity in it for 3 days
  and no running process uses it. The default branch and branches checked
  out in a remaining worktree stay. Git and the server can still refuse a
  removal, such as a protected or moved branch, and the item then stays.
- **Hidden directories.** Directories in your home that start with a dot
  and hold 100 MiB or more are listed for review by hand and never removed.
  They hold sign-ins, agent history and installed tools.

### Health and sign-ins

`doctor` checks local packages, CLI versions, disk space, Docker, competing T3
services, Git checkouts and links. It uses the last fetched Git refs.
It also runs bounded, non-interactive CLI status checks. These can contact
providers. Only `boxctl login` starts a sign-in. The provider CLI can show
private prompts in your terminal. Boxctl does not log them. The checks
never submit an agent prompt. A CLI can report a local session without checking
its expiry online. Project permissions, quotas and access to individual
models are outside the check.

In `doctor --json`, use the top-level `ok` for readiness. Individual agent
sign-ins have `required: false`. The required `Agent sign-in` check passes
when at least one succeeds. Exit 0 means success, 1 means a required check or
maintenance step needs attention, and 2 indicates a usage or operational error.

## Development

```sh
bash -n bootstrap.sh
bash -n shell/prompt.bash
python3 -B -m unittest discover -s tests -v
bin/boxctl --help
bin/boxctl create example --dry-run
```

Tests use temporary homes, Git repositories, OpenSSH configuration parsing
and simulated external operations. In an authorized live trial, create two
boxes from a Mac and check that their T3 environment IDs differ and survive
maintenance, idle pause and restart. Test renewal after certificate expiry,
idle billing with T3 connected and disconnected, a representative build,
and headless browser tests within 8 GiB. Remove trial boxes when finished.
