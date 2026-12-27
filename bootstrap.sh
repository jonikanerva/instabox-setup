#!/usr/bin/env bash
# Run on a new, recognised or explicitly confirmed box. Never print credentials.
set -euo pipefail
revision="${1:-}"
mode="${2:-new}"
repo=https://github.com/jonikanerva/instabox-setup.git
done_file="$HOME/.local/state/boxctl/provisioned"

check_fresh() {
  local item
  for item in "$HOME/.t3/userdata" "$HOME/.t3-instabox" \
      "$HOME/.config/systemd/user/t3code.service" /etc/systemd/system/t3-instabox.service \
      "$HOME/.config/gh/hosts.yml" "$HOME/.config/neon/credentials.json" \
      "$HOME/.railway/config.json" "$HOME/.claude/.credentials.json" "$HOME/.codex/auth.json"; do
    if [[ -e "$item" || -L "$item" ]]; then
      echo "Expected a clean machine with no saved service identity or sign-in." >&2
      exit 1
    fi
  done
}

check_manual() {
  # Refuse an incompatible guest before cloning or changing an existing checkout.
  python3 -I -c '
import os, platform, sys
release = platform.freedesktop_os_release()
sys.exit(not (
    sys.version_info >= (3, 11) and os.getuid() != 0
    and (release.get("ID"), release.get("VERSION_ID"), platform.machine()) == ("debian", "13", "x86_64")
))
' && command -v git >/dev/null && sudo -n true
}

cd "$HOME"
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
export GIT_TERMINAL_PROMPT=0
echo "Check machine identity"
fresh=true
if [[ "$mode" == manual ]]; then
  if ! check_manual; then
    echo "FAILED Guest prerequisites" >&2
    exit 1
  fi
  fresh=false
elif [[ "$mode" != new && -f "$done_file" ]]; then
  fresh=false
fi
if "$fresh"; then check_fresh; fi

if [[ "$mode" == new || ( ( "$mode" == retry || "$mode" == manual ) &&
      ! -e instabox-setup && ! -L instabox-setup ) ]]; then
  echo "Clone instabox-setup"
  git clone --branch main --single-branch "$repo"
  cd instabox-setup
else
  echo "Check existing checkout"
  # Do not run code from a different, edited or divergent checkout on a retry.
  if [[ -L instabox-setup || ! -d instabox-setup/.git ]]; then exit 1; fi
  cd instabox-setup
  # Bash 3.2 can continue past a false [[ ... ]] even with set -e.
  origin=$(git remote get-url origin)
  case "${origin%.git}" in
    "${repo%.git}"|git@github.com:jonikanerva/instabox-setup|ssh://git@github.com/jonikanerva/instabox-setup) ;;
    *) exit 1 ;;
  esac
  [[ "$(git branch --show-current)" == main ]] || exit 1
  changes=$(git status --porcelain --untracked-files=normal)
  [[ -z "$changes" ]] || exit 1
  git fetch --no-tags origin refs/heads/main:refs/remotes/origin/main
  [[ "$(git rev-parse origin/main)" == "$revision" ]] || exit 1
  git merge-base --is-ancestor HEAD origin/main
  git merge --ff-only origin/main
fi
if [[ -n "$revision" && "$(git rev-parse HEAD)" != "$revision" ]]; then
  echo "Controller revision differs from origin/main. Update the controller and retry." >&2
  exit 1
fi

BOXCTL_PROVISION="$mode" bin/boxctl update

# T3 Desktop starts its providers from a non-interactive login shell.
echo "Check login PATH"
if ! PATH=/usr/local/bin:/usr/bin:/bin /bin/sh -lc 'command -v boxctl' >/dev/null 2>&1; then
  if [[ -L "$HOME/.profile" || ( -e "$HOME/.profile" && ! -f "$HOME/.profile" ) ]]; then
    echo "Cannot safely add the user bin directory to the login PATH." >&2
    exit 1
  fi
  line='export PATH="$HOME/.local/bin:$PATH"'
  if ! grep -Fqx "$line" "$HOME/.profile" 2>/dev/null; then
    printf '\n%s\n' "$line" >> "$HOME/.profile"
  fi
fi
if "$fresh"; then
  check_fresh
  mkdir -p "$HOME/.local/state/boxctl"
  touch "$done_file"
fi
echo "Box setup complete"
