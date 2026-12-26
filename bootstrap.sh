#!/usr/bin/env bash
# Runs inside a NEW box. Never put credentials here or in the setup output.
set -euo pipefail
revision="${1:-}"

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

check_fresh
cd "$HOME"
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
export GIT_TERMINAL_PROMPT=0
git clone --branch main --single-branch https://github.com/jonikanerva/instabox-setup.git
cd instabox-setup
if [[ -n "$revision" && "$(git rev-parse HEAD)" != "$revision" ]]; then
  echo "Controller revision differs from origin/main. Update the controller and retry." >&2
  exit 1
fi

bin/boxctl update

# T3 Desktop starts its providers from a non-interactive login shell.
if ! PATH=/usr/local/bin:/usr/bin:/bin /bin/sh -lc 'command -v boxctl' >/dev/null 2>&1; then
  if [[ -L "$HOME/.profile" || ( -e "$HOME/.profile" && ! -f "$HOME/.profile" ) ]]; then
    echo "Cannot safely add the user bin directory to the login PATH." >&2
    exit 1
  fi
  printf '\n%s\n' 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.profile"
fi
check_fresh
