#!/bin/bash
# usage: build.sh <output> [swiftc options]. The program is for Apple chips and macOS 15 and later.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); out=$1; shift
xcrun swiftc -O -swift-version 5 -target arm64-apple-macos15.0 -import-objc-header "$here/Bridge.h" "$@" "$here"/*.swift -o "$out"
