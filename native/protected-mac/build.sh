#!/bin/bash
# usage: build.sh <output> [swiftc options]. For macOS 15 and later. The Intel half only says why it refuses.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); out=$1; shift
for arch in arm64 x86_64; do
  xcrun swiftc -O -swift-version 5 -target "$arch-apple-macos15.0" -import-objc-header "$here/Bridge.h" "$@" "$here"/*.swift -o "$out.$arch" &
  built="${built:-} $!"
done
for one in $built; do wait "$one"; done
lipo -create "$out.arm64" "$out.x86_64" -output "$out"; rm "$out.arm64" "$out.x86_64"
