#!/bin/bash
# Build dist/scratch-purge-<version>.tar.gz from the repo. Run from anywhere.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/../.." && pwd)
D="$REPO/deploy/scratch-purge"
# Version = last commit touching the packaged files; "-dirty" only if they have local changes.
FILES=(scripts/scratch_purge.py scripts/scratch_purge_user.py tests/test_scratch_purge.py
       tests/test_scratch_purge_user.py deploy/scratch-purge)
VER=$(git -C "$REPO" log -1 --format=%h -- "${FILES[@]}" 2>/dev/null || true)
[ -n "$VER" ] || VER=$(date +%Y%m%d)
[ -z "$(git -C "$REPO" status --porcelain -- "${FILES[@]}" 2>/dev/null)" ] || VER="$VER-dirty"
NAME="scratch-purge-$VER"
STAGE=$(mktemp -d); trap 'rm -rf "$STAGE"' EXIT
P="$STAGE/$NAME"
mkdir -p "$P/tests"
cp "$REPO/scripts/scratch_purge.py" "$REPO/scripts/scratch_purge_user.py" "$P/"
cp "$REPO/tests/test_scratch_purge.py" "$REPO/tests/test_scratch_purge_user.py" "$P/tests/"
cp "$D"/{install.sh,uninstall.sh,README.md,scratch-purge.ini.example,scratch-purge.service,scratch-purge.timer} "$P/"
chmod 755 "$P"/{install.sh,uninstall.sh,scratch_purge.py,scratch_purge_user.py}
echo "$VER" > "$P/VERSION"
( cd "$P" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests >/dev/null 2>&1 ) || { echo "tests fail" >&2; exit 1; }
mkdir -p "$REPO/dist"
COPYFILE_DISABLE=1 tar -C "$STAGE" -czf "$REPO/dist/$NAME.tar.gz" --owner=0 --group=0 "$NAME" 2>/dev/null \
    || COPYFILE_DISABLE=1 tar -C "$STAGE" -czf "$REPO/dist/$NAME.tar.gz" "$NAME"
echo "$REPO/dist/$NAME.tar.gz"
