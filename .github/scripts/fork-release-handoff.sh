#!/usr/bin/env bash
# Fork only: release-desktop.yml's macOS build on the release pool keeps the files it just uploaded for
# this Mac's own signature check (fork-release.yml verify_mac_signature, "Take the Mac's own build").
#   bash .github/scripts/fork-release-handoff.sh DIR
# DIR's files go to $FORK_FLEET_SHARED/builds/<run id>-<run attempt> with their SHA-256 sums, written
# whole or not at all. The build never fails on it: with no shared folder, or on any error, nothing is
# kept and the check downloads the build as before. A hand-off no check took is removed after a day.
set -uo pipefail
shopt -s nullglob

src="${1:?usage: fork-release-handoff.sh DIR}"
shared="${FORK_FLEET_SHARED:-}"
if [[ -z "$shared" || ! -d "$shared" ]]; then
  echo "No shared folder on this runner: the signature check downloads the build."
  exit 0
fi
files=("$src"/*)
builds="$shared/builds"
target="$builds/$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
mkdir -p "$builds" && find "$builds" -mindepth 1 -maxdepth 1 -mmin +1440 -exec rm -rf {} +
if ((${#files[@]})) && new="$(mktemp -d "$builds/.new.XXXXXX")"; then
  # A clone where the file system can (APFS): no second copy on disk.
  if { cp -c "${files[@]}" "$new"/ 2> /dev/null || cp "${files[@]}" "$new"/; } &&
    (cd "$new" && shasum -a 256 -- * > SHA256SUMS.handoff) &&
    rm -rf "$target" && mv "$new" "$target"; then
    echo "Kept for this Mac's signature check: ${files[*]##*/}"
    exit 0
  fi
  rm -rf "$new"
fi
echo "::warning::The build was not kept on this Mac: its signature check downloads it."
exit 0
