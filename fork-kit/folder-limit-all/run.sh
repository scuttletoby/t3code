#!/usr/bin/env bash
# Disposable hosted runner only: installs one provider, then runs the lab in each mode.
set -euo pipefail
[ -n "${GITHUB_ACTIONS:-}" ] || { echo "hosted runner only"; exit 1; }
case "$(uname -s)" in
  Linux) tools=/opt/lab-tools; sudo install -d -o "$USER" "$tools"
    sudo apt-get -qq install -y bubblewrap socat acl >/dev/null
    # Ubuntu blocks the providers' own sandbox until an administrator allows it.
    [ -n "${KEEP_USERNS:-}" ] || sudo sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=0 ;;
  Darwin) tools=/opt/lab-tools; sudo install -d -o "$USER" "$tools" ;;
  *) tools=/c/lab-tools; mkdir -p "$tools" ;;
esac
cp -r fork-kit/folder-limit-all "$tools/lab"
node_root="$(node -p 'const p=require("path");process.platform==="win32"?p.dirname(process.execPath):p.dirname(p.dirname(process.execPath))')"
cp -r "$node_root" "$tools/node"
cd "$tools"
npm init -y >/dev/null
add() { npm install --no-audit --no-fund --save-exact --loglevel=error "$@"; }
case "$PROVIDER" in
  claude) add @anthropic-ai/claude-code@2.1.358 ;;
  codex) add @openai/codex@0.180.0 ;;
  pi) add --ignore-scripts @earendil-works/pi-coding-agent@1.10.0 ;;
  opencode2) add @opencode/cli@2.7.0 ;;
  others) export HOME_REAL="$HOME"; add @cursor/sdk@1.5.5; mkdir -p others
    (curl -fsSL https://cli.kiro.dev/install | bash) >kiro.log 2>&1 || tail -5 kiro.log
    (curl -fsSL https://dev.meta.ai/install.sh | bash) >muse.log 2>&1 || tail -5 muse.log
    (curl -fsSL https://antigravity.google/cli/install.sh | bash) >agy.log 2>&1 || tail -5 agy.log
    for p in kiro-cli muse agy; do f="$(find "$HOME/.local" "$HOME/.muse" /Applications -name "$p" 2>/dev/null | head -1 || true)"; [ -n "$f" ] && cp -L "$f" others/ || echo "no $p"; done ;;
  opencode) add opencode-ai ;;
  fx) os=linux; [ "$(uname -s)" = Darwin ] && os=macos; arch=$(uname -m | sed 's/arm64/aarch64/')
    curl -fsSL "https://releases.fx.sh/v0.0.21/fx-$os-$arch.tar.gz" | tar -xzf -
    [ -f fx ] || mv "$(find . -name fx -type f | head -1)" fx; chmod +x fx ;;
esac
if [ "$(uname -s)" = Linux ] || [ "$(uname -s)" = Darwin ]; then node="$tools/node/bin/node"; export PATH="$tools/node/bin:$PATH" LAB_TOOLS="$tools"
else node="$tools/node/node.exe"; export PATH="$tools/node:$PATH" LAB_TOOLS='C:\lab-tools'; fi
[ "$PROVIDER" != others ] || { "$node" lab/others.mjs; exit; }
for mode in $MODES; do echo "##[group]$PROVIDER $mode"; "$node" lab/lab.mjs "$PROVIDER" "$mode" || echo "lab failed"; echo "##[endgroup]"; done
