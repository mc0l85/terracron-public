#!/usr/bin/env bash
# Dry-run check for build-usb-image.sh (no root, no pacman, nothing under /etc is touched):
#   * the script never writes the build machine's /etc/pacman.d/mirrorlist
#   * make_pacman_conf points a COPY of pacman.conf at a temporary mirrorlist
#   * pacstrap is given that copy (-C)
# Usage: bash deploy/kiosk/test-build-usb-image.sh [script]   (default: the script next to this one)
set -u
SCRIPT="${1:-$(dirname "$0")/build-usb-image.sh}"
fail=0
check() { if "$@"; then echo "ok    $CHECK"; else echo "FAIL  $CHECK"; fail=1; fi; }
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT

CHECK="script parses (bash -n)";                 check bash -n "$SCRIPT"
CHECK="no write to /etc/pacman.d/mirrorlist";    check bash -c '! grep -Eq ">+[[:space:]]*/etc/pacman\.d/mirrorlist" "$1"' _ "$SCRIPT"
CHECK="pacstrap uses -C <temporary conf>";       check grep -Eq 'pacstrap[[:space:]]+-C[[:space:]]+"\$TMPCONF/pacman\.conf"' "$SCRIPT"

# pull make_pacman_conf out of the script and run it on a fake pacman.conf
FN="$(sed -n '/^make_pacman_conf() {/,/^}/p' "$SCRIPT")"
if [ -n "$FN" ]; then
  eval "$FN"
  cat > "$T/pacman.conf" <<'CONF'
[options]
HoldPkg = pacman glibc
DownloadUser = alpm
[core]
Include = /etc/pacman.d/mirrorlist
[extra]
Include = /etc/pacman.d/mirrorlist
[custom]
Server = file:///srv/custom
CONF
  cp "$T/pacman.conf" "$T/pacman.conf.orig"
  make_pacman_conf "$T/pacman.conf" "$T/out.conf" "$T/mirrorlist" "2026/09/22"
  CHECK="source pacman.conf untouched";           check cmp -s "$T/pacman.conf" "$T/pacman.conf.orig"
  CHECK="both repos include the temp mirrorlist"; check test "$(grep -c "^Include = $T/mirrorlist\$" "$T/out.conf")" = 2
  CHECK="no repo still includes the host mirrorlist"; check bash -c '! grep -q "/etc/pacman.d/mirrorlist" "$1"' _ "$T/out.conf"
  CHECK="other settings and repos kept";          check bash -c 'grep -q "^DownloadUser = alpm" "$1" && grep -q "^Server = file:///srv/custom" "$1"' _ "$T/out.conf"
  CHECK="temp mirrorlist pins the archive date";  check grep -Fxq 'Server = https://archive.archlinux.org/repos/2026/09/22/$repo/os/$arch' "$T/mirrorlist"
else
  CHECK="make_pacman_conf exists";                check false
fi
[ "$fail" = 0 ] && echo "TEST_OK" || { echo "TEST_FAILED"; exit 1; }
