#!/usr/bin/env bash
# Build a TerraCron release: one folder and tarball with the built map app
# (open-data base maps only: private art packs are never
# included, and tools/check_release.py refuses the release if any slips in), the
# engine, and the installer.
#   Output: build/release/terracron-<version>.tar.gz (+ .sha256)
#   Install: tar xzf terracron-<version>.tar.gz && sudo terracron-<version>/deploy/install.sh --all
# Reproducible: two runs from one commit give the same bytes (sorted entries, every mtime =
# the commit time via SOURCE_DATE_EPOCH, owner 0/0, no gzip timestamp, modes u=rwX,go=rX).
# Gated: tools/check_public.py scans the staged tree and any finding stops the release
# before the archive is written (the art images in www/assets are vetted by check_release.py).
set -euo pipefail
cd "$(dirname "$0")/.."
umask 022
VER="$(git rev-parse --short HEAD 2>/dev/null || echo dev)"
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git log -1 --format=%ct HEAD 2>/dev/null || echo 0)}"
[ -f tools/check_public.py ] || { echo "RELEASE BLOCKED: tools/check_public.py is missing (releases are built from the full repo)"; exit 1; }
git diff --quiet HEAD -- web engine deploy tools 2>/dev/null || VER="$VER-dirty"
NAME="terracron-$VER"
OUT=build/release
D="$OUT/$NAME"
rm -rf "$D" "$OUT/$NAME.tar.gz"
mkdir -p "$D/www" "$D/deploy/kiosk" "$D/deploy/stream" "$D/deploy/isscam"

# the map app, built without any art pack (TERRACRON_ADDONS points at an empty folder)
EMPTY="$(mktemp -d)"
trap 'rmdir "$EMPTY"' EXIT
TERRACRON_ADDONS="$EMPTY" TERRACRON_ASSETS_OUT="$PWD/$D/www/assets" python3 tools/build_assets.py
rsync -a web/ "$D/www/"
echo "$VER" > "$D/www/version.txt"
python3 tools/stamp_pages.py "$D/www"
python3 tools/check_release.py "$D/www"

rsync -a --exclude __pycache__ --exclude '*.pyc' --exclude /tests/ --exclude /VERSION engine/ "$D/engine/"
echo "$VER" > "$D/engine/VERSION"
cp deploy/install.sh deploy/terracron-engine.service "$D/deploy/"
cp deploy/kiosk/setup-kiosk.sh "$D/deploy/kiosk/"
cp deploy/stream/terracron-stream deploy/stream/terracron-stream.service deploy/stream/seed-settings.sh "$D/deploy/stream/"
cp deploy/isscam/install-isscam.sh deploy/isscam/terracron-isscam deploy/isscam/terracron-isscam.service "$D/deploy/isscam/"
# Docker: the image is built from this same folder (docs/INSTALL.md)
mkdir -p "$D/deploy/docker"
cp deploy/nginx.conf "$D/deploy/"
cp deploy/docker/entrypoint.sh "$D/deploy/docker/"
cp Dockerfile docker-compose.yml .dockerignore "$D/"
mkdir -p "$D/docs"
cp docs/INSTALL.md docs/USB-KIOSK.md docs/LIVE-API.md docs/LAYER-API.md "$D/docs/"
mkdir -p "$D/docs/img" && cp docs/img/terracron.png docs/img/terracron-ham.png docs/img/terracron-mechanical.png docs/img/terracron-settings.png "$D/docs/img/"
cp LICENSE NOTICE.md README.md SECURITY.md "$D/"

# nothing world-writable, whatever umask the copies ran under
chmod -R u=rwX,go=rX "$D"

# the public-copy guard on exactly what ships. The scan view is a hard-linked copy without
# the binary art under www/assets (check_release.py allow-lists those paths above); every
# text file there is scanned.
SCAN="$OUT/.public-scan"
rm -rf "$SCAN"; mkdir -p "$SCAN"
cp -al "$D" "$SCAN/$NAME"
find "$SCAN/$NAME/www/assets" -type f ! -exec grep -qI '' {} \; -delete 2>/dev/null || true
if ! python3 tools/check_public.py "$SCAN/$NAME"; then
  rm -rf "$SCAN"
  echo "RELEASE BLOCKED: tools/check_public.py found the lines above in $D (no archive written)"
  exit 1
fi
rm -rf "$SCAN"

tar -C "$OUT" --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 --numeric-owner \
  --mode=u=rwX,go=rX --format=gnu -cf - "$NAME" | gzip -9n > "$OUT/$NAME.tar.gz.tmp"
mv "$OUT/$NAME.tar.gz.tmp" "$OUT/$NAME.tar.gz"
(cd "$OUT" && sha256sum "$NAME.tar.gz" > "$NAME.tar.gz.sha256")
echo "RELEASE_DONE $OUT/$NAME.tar.gz ($(du -h "$OUT/$NAME.tar.gz" | cut -f1))"
