#!/usr/bin/env bash
# Run after pushing the tag v<pkgver> to GitHub. Downloads the release
# tarball, checks that it holds exactly the tagged tree, writes its sha256
# into PKGBUILD and regenerates .SRCINFO. Then copy PKGBUILD and .SRCINFO into
# the AUR repository and push.
#
# TARBALL=/path/to/file.tar.gz uses a local file instead of downloading
# (for testing this script).
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
ver=$(sed -n 's/^pkgver=//p' "$here/PKGBUILD")
url="https://github.com/Zlee12/m913ctl/archive/refs/tags/v$ver.tar.gz"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

if [[ -n "${TARBALL:-}" ]]; then
  cp -- "$TARBALL" "$tmp/src.tar.gz"
else
  curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp/src.tar.gz" "$url"
fi

mkdir "$tmp/release" "$tmp/tag"
tar -xzf "$tmp/src.tar.gz" -C "$tmp/release"
git -C "$repo" archive --format=tar --prefix="m913ctl-$ver/" "v$ver" | tar -x -C "$tmp/tag"
if ! diff -r "$tmp/release" "$tmp/tag" >/dev/null; then
  echo "update.sh: the tarball is not the tree of tag v$ver; not using it" >&2
  exit 1
fi

sum=$(sha256sum "$tmp/src.tar.gz" | cut -d' ' -f1)
sed -i "s/^sha256sums=.*/sha256sums=('$sum')/" "$here/PKGBUILD"
(cd "$here" && makepkg --printsrcinfo > .SRCINFO)
echo "v$ver: sha256 $sum written to PKGBUILD; .SRCINFO regenerated"
