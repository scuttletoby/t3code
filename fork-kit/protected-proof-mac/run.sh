#!/bin/bash
# usage: run.sh <part> [args]. Puts the lab where no person's home folder is needed to reach it, then runs one part.
here=$(cd "$(dirname "$0")" && pwd); . "$here/guard.sh"; set -uo pipefail
sudo mkdir -p /opt/lab/bin; sudo cp -R "$here/." /opt/lab/; sudo chmod +x /opt/lab/*.sh; cd /opt/lab || exit 1
part=$1; shift
[ "$part" = explore ] && exec bash /opt/lab/explore.sh
# The images' own Node lives in folders of the signed-in person; this one belongs to the system.
arch=$(uname -m); [ "$arch" = x86_64 ] && arch=x64
curl -fsSL --retry 3 "https://nodejs.org/dist/v24.11.1/node-v24.11.1-darwin-$arch.tar.gz" | sudo tar -xz -C /opt/lab --strip-components 1 || exit 1
sudo cp /opt/lab/bin/node /opt/lab/node; export PATH="/opt/lab/bin:$PATH"
sudo clang -Wno-everything -o /opt/lab/native /opt/lab/native.c || exit 1
case "$part $*" in
  "work agents"|"work signin") sudo env PATH="$PATH" npm install --prefix /opt/lab --no-audit --no-fund --save-exact @openai/codex@0.180.0 @anthropic-ai/claude-code@2.1.358 2>&1 | tail -2;;
  "work t3") curl -fsSLo /tmp/t3.zip --retry 3 https://github.com/scuttletoby/t3code/releases/download/v0.1.18-nightly.20261222.6600.fork.131/T3-Code-0.1.18-nightly.20261222.6600.fork.131-arm64.zip && ditto -xk /tmp/t3.zip /Applications;;
esac
sudo chown -R root:wheel /opt/lab; sudo chmod -R go-w /opt/lab
exec /opt/lab/node "/opt/lab/$part.mjs" "$@"
