#!/bin/bash
# usage: run.sh "<part> [args]; <part> [args]; ...". Parts of the lab one after another, on a disposable hosted Mac and
# nowhere else: they make accounts, change rights and remove restore points. Each ends with an undo.
[ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ] && [ "$(uname)" = Darwin ] || { echo "hosted macOS runners only" >&2; exit 64; }
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
IFS=';' read -ra parts <<<"$1"
# Outside every person's home folder, so that the second account reaches the lab's own programs.
sudo mkdir -p /opt/lab; sudo cp -R "$here/." /opt/lab/
"$here/../build.sh" /tmp/t3-protected -D LAB & build=$!
if [ "$(uname -m)" != arm64 ]; then
  wait $build; sudo cp /tmp/t3-protected /opt/lab/t3-protected; exec node "$here/${parts[0]}.mjs"
fi
curl -fsSL --retry 3 https://nodejs.org/dist/v24.11.1/node-v24.11.1-darwin-arm64.tar.gz | sudo tar -xz -C /opt/lab --strip-components 1
sudo clang -Wno-everything -o /opt/lab/native /opt/lab/native.c
[[ "$1" != *signin* ]] || sudo env PATH="/opt/lab/bin:$PATH" npm install --prefix /opt/lab --no-audit --no-fund --save-exact @anthropic-ai/claude-code@2.1.358 | tail -1
wait $build; sudo cp /tmp/t3-protected /opt/lab/t3-protected
sudo chown -R root:wheel /opt/lab; sudo chmod -R go-w /opt/lab
export PATH="/opt/lab/bin:$PATH"
[ "$1" != pipes ] || exec node "$here/pipes.mjs"
cd /opt/lab; failed=0
for part in "${parts[@]}"; do
  read -r name args <<<"$part"
  echo "== $name $args"; began=$SECONDS
  # shellcheck disable=SC2086
  node "/opt/lab/$name.mjs" $args || failed=1
  echo "== $name $args took $((SECONDS - began)) s"
done
exit $failed
