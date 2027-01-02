#!/bin/bash
# usage: run.sh <part> [args]. Puts the lab where no person's home folder is needed to reach it, then runs one part.
here=$(cd "$(dirname "$0")" && pwd); . "$here/guard.sh"; set -uo pipefail
sudo mkdir -p /opt/lab; sudo cp -R "$here/." /opt/lab/; sudo chmod +x /opt/lab/*.sh; cd /opt/lab || exit 1
part=$1; shift
case "$part" in *.sh|explore) exec bash "/opt/lab/${part%.sh}.sh" "$@";; esac
sudo cp "$(node -p process.execPath)" /opt/lab/node
sudo clang -Wno-everything -o /opt/lab/native /opt/lab/native.c || exit 1
sudo chown -R root:wheel /opt/lab; sudo chmod -R go-w /opt/lab
exec /opt/lab/node "/opt/lab/$part.mjs" "$@"
