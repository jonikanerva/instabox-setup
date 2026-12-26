# instabox-setup

`boxctl` provisions and checks Debian 13 amd64 web development machines on
InstaBox. Use the `agent-browser` template. The controller needs Python 3.11+
and Git. Local maintenance also needs Bash, the template's Node.js and npm,
the GitHub CLI and Docker APT sources, and passwordless sudo for system changes.

## Inspect an existing machine

```sh
git clone https://github.com/jonikanerva/instabox-setup.git "$HOME/instabox-setup"
cd "$HOME/instabox-setup"
bin/boxctl doctor
bin/boxctl doctor --json
bin/boxctl install --dry-run
```

The default profile is [web](profiles/web.toml). It extends [base](profiles/base.toml)
with Docker, PostgreSQL clients, Chromium, common browser libraries, Railway and
Neon. Base includes GitHub CLI, mise, rustup, Claude Code, Codex, Antigravity,
Grok Build and the T3 CLI. Project repositories own the versions of Node,
pnpm, Rust and Playwright they use. Run the project's documented setup in a
trusted checkout.

| Command | What it checks |
| --- | --- |
| `boxctl doctor` | OS, disk space, local APT indexes, CLI versions, Docker, T3 services, Git checkouts and links |
| `boxctl doctor --online` | Also query public release feeds for managed CLIs |
| `boxctl doctor --auth` | Also ask gh, Railway and Neon to check their sign-ins without printing account details |
| `boxctl verify` | Installed requirements and services, without checking for upgrades |
| `boxctl verify --system-only` | Debian packages and their expected commands before a snapshot |

Use `--profile base` for the smaller profile. Use `--json` with either
diagnostic command. Each check has a name, status, detail and optional path,
version and latest version. Status is one of `OK`, `MISSING`, `BROKEN`,
`OUTDATED`, `AUTH_REQUIRED` and `UNKNOWN`. Exit 0 means that all selected
checks passed. Exit 1 means that a check or maintenance step needs attention.
Exit 2 indicates invalid arguments, a failed precondition or an operational error.

Doctor never installs software, fetches a Git branch or refreshes APT.
It checks the last fetched `origin/main`. It reports unknown APT freshness
without a recent successful update stamp. Version probes use temporary homes.
Only request `--auth` when you want the service clients to use their credentials.
They can contact the services and refresh sessions. T3 status checks the local
configuration, not reachability from another device.

## Install and update

Run as the normal box user. Review the plan first. Include `~/.local/bin` in
your login PATH. The template normally does this on the next login.

```sh
bin/boxctl install
export PATH="$HOME/.local/bin:$PATH"
boxctl update --dry-run
boxctl update
boxctl verify
```

- `install` adds missing tools, links `boxctl` and clones
  [agent-setup](https://github.com/jonikanerva/agent-setup) under your home.
  It links the Claude and Codex roles and skills. Existing real files and
  unrelated links block conflicting links. Legacy Grok builds need the unified channel.
- `self-update` fast-forwards this checkout. A full `update` does this first,
  then launches the new code, updates Debian, refreshes agent-setup and installs
  or updates managed CLIs. It requires clean `main` checkouts with the expected
  GitHub origins. Diverged or locally advanced histories require manual resolution.
- `update --os` refreshes APT, installs missing packages and runs an upgrade
  without removals. Schedule downtime. Debian packages can restart services.
  A pending Docker upgrade is deferred when containers are running.
- `update --agents` handles the links, agent-setup and agent CLIs.
  `update --tools` selects the other CLIs. `update --no-self` runs all
  scopes without pulling this checkout. Add `--dry-run` to preview any operation.
- T3 installation and pairing are separate. Update an existing T3 server with
  `t3 update` during downtime. Review duplicate services manually. Boxctl
  never stops, restarts, pairs or removes T3 services.
- InstaBox owns the guest kernel and the system Node/npm runtime. Refresh
  those through the base image. The system runtime runs the global npm CLIs.
  Existing template packages keep their npm prefix. New npm tools get a
  user-owned prefix. Vendor installers run as the user and may set up shell integration.

Maintenance holds a per-user lock. Its summary log lives under
`~/.local/state/boxctl/maintenance.log`. A failed step is reported by name.
Independent steps can still finish. Rerun after fixing the cause. There is
no automatic rollback, background schedule or fleet-wide update.

## Create a box

Run the following on a controller with an authenticated InstaBox CLI.
The controller must be on the published `main` revision to create resources.
Cloud commands can incur charges. Preview them first.

```sh
bin/boxctl create web-2 --dry-run
bin/boxctl create web-2
instabox ssh web-2
```

The command uses the selected profile's approved snapshot when configured.
Otherwise it starts from `agent-browser`. An explicit `--snapshot NAME`
overrides the profile. Only use images you trust. A disk image can carry
credentials even when new Vault and Secret delivery is disabled.

[bootstrap.sh](bootstrap.sh) runs inside the new machine. It checks for
existing T3 state and common sign-in files, clones the repositories,
installs user tools and checks the result. If InstaBox reports a timeout
or a setup error, inspect the machine and its setup status before retrying.
The setup script has a ten-minute limit. Never include credentials in it.

On each new box, connect T3 once and complete the sign-in on your device.

```sh
t3 up --connect --no-lan --headless
t3 environment name web-2
boxctl verify
```

Use only that user service. Enabling the separate dashboard integration
can start a second server. Sign in to the other services as needed on
each box. Never copy an existing T3 home or a pairing URL into the image.

## Build and qualify a snapshot

```sh
bin/boxctl snapshot build --profile web --name web-debian13-trial --dry-run
bin/boxctl snapshot build --profile web --name web-debian13-trial
bin/boxctl create trial-a --snapshot web-debian13-trial
bin/boxctl create trial-b --snapshot web-debian13-trial
```

The builder always starts from a new `agent-browser` machine without Vault
or selected Secrets. It installs and verifies the system packages only.
A [root-only snapshot](https://instabox.sh/docs/machines/snapshots) excludes
the home and workspace. The builder is removed by its returned ID after
a successful save. A one-hour deletion deadline covers interrupted builds.
The trial machines remain until you remove them.

Before setting the top-level `snapshot` key in the profile, verify both machines.

1. Check the absence of inherited logins and sessions before pairing.
2. Connect each machine separately. Confirm distinct T3 environment IDs
   and exactly one active service per machine.
3. Run `boxctl verify`, `boxctl update` and a representative project setup.
4. Test pause/resume and stop/start. Confirm each machine keeps its original
   environment ID and can reconnect.
5. Remove the trial machines when finished. Keep the previous qualified
   snapshot until the new one passes.

## Development

```sh
bash -n bootstrap.sh
python3 -B -m unittest discover -s tests -v
bin/boxctl --help
```

The suite uses temporary Git repositories, isolated homes and test doubles
for cloud and package operations. A passing suite does not qualify a live
InstaBox image. The first live build and two-machine trial are still required.
