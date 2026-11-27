#!/usr/bin/env bash
# Turn a fresh Linux install into the TerraCron kiosk: cage (Wayland kiosk compositor) +
# Chromium fullscreen on tty1, restarted by systemd within seconds if the browser dies, a hang
# watchdog, and a one-shot hardware report on boot.
# Works on Arch Linux (x86-64) and on Debian, Ubuntu and Raspberry Pi OS (x86-64 or 64-bit ARM).
# Run as root on the target: bash setup-kiosk.sh [server-url] [display-name]
# Arch only: TERRACRON_ARCHIVE_DATE=YYYY/MM/DD pins every package to that Arch Linux Archive
# date (the appliance image's default); set it empty to leave the mirrors alone. On Debian,
# Ubuntu and Raspberry Pi OS the packages come from the system's own apt sources.
# Optional:
#   TERRACRON_SCREEN_OFF=HH:MM TERRACRON_SCREEN_ON=HH:MM   screen off/on every day (local time);
#                                                          unset = always on (both or neither)
#   TERRACRON_WATCHDOG=0   no hang watchdog (default 1: restart the browser when the screen freezes)
# Update an installed kiosk later with: terracron-kiosk-update (see docs/INSTALL.md).
set -euo pipefail
ARCHIVE_DATE="${TERRACRON_ARCHIVE_DATE-2026/09/22}"
SERVER="${1:-http://localhost}"      # the USB image replaces it from terracron.conf at every boot
SERVER="${SERVER%/}"
NAME="${2:-kiosk}"
SCREEN_OFF="${TERRACRON_SCREEN_OFF:-}" SCREEN_ON="${TERRACRON_SCREEN_ON:-}" WATCHDOG="${TERRACRON_WATCHDOG:-1}"
SELF="$(readlink -f "$0")"
die() { echo "setup-kiosk.sh: $*" >&2; exit 1; }

# ---- kiosk files (functions so deploy/kiosk/test-setup-kiosk.sh can write them under a temp root)
# HH:MM pair, both or neither, and not the same minute
screen_schedule_ok() {
  [ -z "$SCREEN_OFF$SCREEN_ON" ] && return 0
  [[ $SCREEN_OFF =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] && [[ $SCREEN_ON =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] &&
    [ "$SCREEN_OFF" != "$SCREEN_ON" ]
}

# Which package manager family this system is: arch | debian (Debian, Ubuntu, Raspberry Pi OS) |
# unknown. Read from os-release, so a test can hand in a file.
kiosk_os() {   # $1 = os-release file (default /etc/os-release)
  local f="${1:-/etc/os-release}" id="" like=""
  [ -r "$f" ] || { echo unknown; return 0; }
  id="$(sed -n 's/^ID=//p' "$f" | tr -d '"' | head -1)"
  like="$(sed -n 's/^ID_LIKE=//p' "$f" | tr -d '"' | head -1)"
  case " $id $like " in
    *" arch "*|*" archarm "*) echo arch ;;
    *" debian "*|*" ubuntu "*|*" raspbian "*) echo debian ;;
    *) echo unknown ;;
  esac
}
# 64-bit only: Chromium and the map's WebGL2 need it, and 32-bit Raspberry Pi OS is not supported.
kiosk_machine_ok() { case "$1" in x86_64|amd64|aarch64|arm64) return 0 ;; *) return 1 ;; esac; }
# The browser package apt can really install: Debian and Raspberry Pi OS call it "chromium", older
# Raspberry Pi OS and Ubuntu "chromium-browser". A name with no installable version (a virtual or
# removed package: "Candidate: (none)") is skipped. APT_CACHE can point a test at a stub.
apt_browser_package() {
  local c="${APT_CACHE:-apt-cache}" p cand
  for p in chromium chromium-browser; do
    cand="$("$c" policy "$p" 2>/dev/null | sed -n 's/^ *Candidate: *//p' | head -1)"
    [ -n "$cand" ] && [ "$cand" != "(none)" ] && { echo "$p"; return 0; }
  done
  return 1
}
# The browser binary that is installed, under root prefix $1 ("" on the kiosk itself).
find_browser() {
  local b
  for b in /usr/bin/chromium /usr/bin/chromium-browser /snap/bin/chromium; do
    [ -x "$1$b" ] && { echo "$b"; return 0; }
  done
  return 1
}
# Is this browser a snap package? Ubuntu's /usr/bin/chromium-browser is a small script that starts
# the snap; a snap may read files in the user's home folder but not in /usr/share.
browser_is_snap() {   # $1 = browser binary, $2 = root prefix ("" on the kiosk itself)
  case "$1" in /snap/*) return 0 ;; esac
  head -c 4096 "${2:-}$1" 2>/dev/null | grep -aq '/snap/'
}
# Where the start page ("connecting to the map server") lives: /usr/share for a normal browser,
# the kiosk user's home folder for a snap one (the only place it is allowed to read).
kiosk_home() { echo "${KIOSK_HOME:-$(getent passwd kiosk 2>/dev/null | cut -d: -f6)}"; }   # KIOSK_HOME: tests
boot_page() {   # $1 = browser binary, $2 = root prefix
  local h; h="$(kiosk_home)"
  if browser_is_snap "$1" "${2:-}" && [ -n "$h" ]; then echo "$h/terracron/boot.html"; else echo /usr/share/terracron/boot.html; fi
}
# What the browser's own processes have in their command line (for the kill after a stop):
# the directory the real binary lives in.
browser_kill_pattern() {   # $1 = browser binary, $2 = root prefix
  if browser_is_snap "$1" "${2:-}"; then echo "/snap/chromium/"; return 0; fi
  case "$1" in
    */chromium-browser) echo "/usr/lib/chromium-browser/" ;;
    *) echo "/usr/lib/chromium/" ;;
  esac
}

# Writes every file the kiosk runs on under $1 ("" on the kiosk itself); removes the optional
# ones that are switched off, so a re-run with other choices leaves no stale timer behind.
kiosk_files() {   # $1 = root prefix; uses URL GPUFLAGS SERVER NAME SCREEN_OFF SCREEN_ON WATCHDOG SELF BROWSER
  local R="$1" S="$1/etc/systemd/system" B="${BROWSER:-/usr/bin/chromium}" K P
  K="$(browser_kill_pattern "$B" "$R")"; P="$(boot_page "$B" "$R")"
  mkdir -p "$S" "$R/etc" "$R/usr/local/bin" "$R/usr/local/sbin" "$R/usr/share/terracron" "$R/usr/local/share/terracron"
  printf 'TERRACRON_URL="%s"\nTERRACRON_FLAGS="%s"\nTERRACRON_BROWSER="%s"\n' "$URL" "$GPUFLAGS" "$B" > "$R/etc/terracron-kiosk.env"
  # what this kiosk was set up with: terracron-kiosk-update re-runs setup with the same choices
  printf 'server=%s\ndisplay=%s\nscreen_off=%s\nscreen_on=%s\nwatchdog=%s\n' \
    "$SERVER" "$NAME" "$SCREEN_OFF" "$SCREEN_ON" "$WATCHDOG" > "$R/etc/terracron-kiosk-setup.conf"
  [ "$SELF" = "$(readlink -f "$R/usr/local/share/terracron/setup-kiosk.sh" 2>/dev/null)" ] ||
    install -m 755 "$SELF" "$R/usr/local/share/terracron/setup-kiosk.sh"

  # (the USB image's build-usb-image.sh installs the same page; keep them identical)
  cat > "$R/usr/share/terracron/boot.html" <<'EOF'
<!doctype html>
<meta charset="utf-8">
<title>TerraCron</title>
<style>
  html, body { margin: 0; height: 100%; background: #0b1020; color: #cfd8e3; font: 28px system-ui, sans-serif; }
  body { display: flex; align-items: center; justify-content: center; text-align: center; }
  small { display: block; margin-top: 18px; font-size: 18px; color: #7f8ea3; }
</style>
<div><div id="msg">TerraCron · connecting to the map server…</div><small id="sub"></small></div>
<script>
  // Opened by the kiosk before the network may be up: wait until the server
  // answers, then open the map (a failed first load would leave an error page up).
  const to = location.hash.slice(1);
  const server = to.replace(/\/\?.*$/, "");
  const t0 = Date.now();
  async function poll() {
    if (!/^https?:\/\//.test(to)) { document.getElementById("msg").textContent = "TerraCron · no server set in terracron.conf"; return; }
    try {
      await fetch(server + "/version.txt?" + Date.now(), { mode: "no-cors", cache: "no-store" });
      location.replace(to);
      return;
    } catch (e) { /* not reachable yet */ }
    document.getElementById("sub").textContent = server + " · waiting " + Math.round((Date.now() - t0) / 1000) + " s";
    setTimeout(poll, 3000);
  }
  poll();
</script>
EOF
  chmod 644 "$R/usr/share/terracron/boot.html"
  # a snap browser cannot read /usr/share: it gets the same page in the kiosk user's home folder
  if [ "$P" != /usr/share/terracron/boot.html ]; then
    mkdir -p "$R$(dirname "$P")" && install -m 644 "$R/usr/share/terracron/boot.html" "$R$P"
    chmod 755 "$R$(dirname "$P")"
    # the snap's confinement lets it read only files its own user owns
    [ -n "$R" ] || chown -R kiosk:kiosk "$(dirname "$P")"
  fi

  # Browser flags: kiosk mode, Wayland, no first-run/error dialogs, no crash-restore bubble after a
  # restart, autoplay for the ISS video, no "update Chromium" nag on a pinned image. Nothing that
  # loosens the sandbox or site isolation, and no remote-debugging port.
  cat > "$S/terracron-kiosk.service" <<'EOF'
[Unit]
Description=TerraCron kiosk (cage + Chromium)
After=systemd-user-sessions.service network-online.target
Wants=network-online.target
Conflicts=getty@tty1.service

[Service]
User=kiosk
PAMName=login
TTYPath=/dev/tty1
StandardInput=tty
StandardOutput=journal
StandardError=journal
TTYReset=yes
TTYVHangup=yes
UtmpIdentifier=tty1
UtmpMode=user
EnvironmentFile=/etc/terracron-kiosk.env
# cage exits when Chromium exits; systemd brings both back.
ExecStart=/bin/sh -c 'exec /usr/bin/cage -d -s -- "${TERRACRON_BROWSER:-/usr/bin/chromium}" --kiosk --noerrdialogs --no-first-run --hide-crash-restore-bubble --disable-features=Translate --autoplay-policy=no-user-gesture-required --check-for-update-interval=31536000 --ozone-platform=wayland $TERRACRON_FLAGS "$TERRACRON_URL"'
Restart=always
RestartSec=2
# A hung browser does not answer SIGTERM: 10 s, not systemd's 90, before SIGKILL (the hang watchdog restarts through here).
TimeoutStopSec=10
# PAMName= moves the session into the kiosk user's own scope, so systemd's kill reaches only cage. Browser processes
# that outlive it (a frozen GPU or renderer process cannot notice that cage is gone) are killed here, every stop.
ExecStopPost=+-/usr/bin/pkill -KILL -u kiosk -f @BROWSER_KILL@

[Install]
WantedBy=graphical.target
EOF
  sed -i "s|@BROWSER_KILL@|$K|" "$S/terracron-kiosk.service"

  cat > "$S/terracron-hwinfo.service" <<'EOF'
[Unit]
Description=TerraCron hardware report (CPU model, AVX2, GPU) for the kiosk sizing question
After=local-fs.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c '{ date -Is; grep -m1 "model name" /proc/cpuinfo; grep -q -w avx2 /proc/cpuinfo && echo "avx2: yes" || echo "avx2: no"; nproc; grep MemTotal /proc/meminfo; ls /dev/dri 2>/dev/null; } > /var/log/terracron-hwinfo.txt; cat /var/log/terracron-hwinfo.txt'

[Install]
WantedBy=multi-user.target
EOF

  # ---- screen off/on schedule (optional): the compositor's own output power control
  if [ -n "$SCREEN_OFF" ]; then
    printf 'SCREEN_OFF=%s\nSCREEN_ON=%s\n' "$SCREEN_OFF" "$SCREEN_ON" > "$R/etc/terracron-screen.env"
    install -m 755 /dev/stdin "$R/usr/local/bin/terracron-screen" <<'EOF'
#!/bin/bash
# terracron-screen on|off|auto|in-off-window — the kiosk screen's power, by cage's own
# (wlroots) output power control: wlopm (wlr-output-power-management: the panel sleeps, the
# output and the page stay as they are), or wlr-randr (wlr-output-management) if wlopm is
# missing. auto = what /etc/terracron-screen.env says for now (SCREEN_OFF/SCREEN_ON, HH:MM local).
set -u
CONF="${SCREEN_CONF:-/etc/terracron-screen.env}"
SCREEN_OFF="" SCREEN_ON=""
while IFS='=' read -r k v; do case "$k" in SCREEN_OFF) SCREEN_OFF=$v ;; SCREEN_ON) SCREEN_ON=$v ;; esac; done < "$CONF"
mins() { echo $((10#${1%:*} * 60 + 10#${1#*:})); }
in_off() {   # 0 = now is inside the off window (the window may run past midnight)
  local now off on; now=$(mins "${SCREEN_NOW:-$(date +%H:%M)}"); off=$(mins "$SCREEN_OFF"); on=$(mins "$SCREEN_ON")
  if [ "$off" -lt "$on" ]; then [ "$now" -ge "$off" ] && [ "$now" -lt "$on" ]; else [ "$now" -ge "$off" ] || [ "$now" -lt "$on" ]; fi
}
as_kiosk() { runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$(id -u kiosk)" WAYLAND_DISPLAY=wayland-0 "$@"; }
power() {   # $1 = on|off; only outputs not already in that state are touched (no needless modeset)
  if command -v wlopm >/dev/null; then
    as_kiosk wlopm | while read -r o s; do [ "$s" = "$1" ] || as_kiosk wlopm --"$1" "$o"; done
  else
    local want; [ "$1" = on ] && want=yes || want=no
    as_kiosk wlr-randr | awk '/^[^ ]/{o=$1} /^  Enabled:/{print o, $2}' |
      while read -r o e; do [ "$e" = "$want" ] || as_kiosk wlr-randr --output "$o" --"$1"; done
  fi
}
case "${1:-}" in
  on|off) power "$1" ;;
  auto) if in_off; then power off; else power on; fi ;;
  in-off-window) in_off ;;
  *) echo "usage: terracron-screen on|off|auto|in-off-window"; exit 2 ;;
esac
EOF
    cat > "$S/terracron-screen.service" <<'EOF'
[Unit]
Description=TerraCron: screen on or off by the schedule in /etc/terracron-screen.env
After=terracron-kiosk.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/terracron-screen auto
EOF
    # at both times, and again every 10 min and after boot: a browser restart turns the output back on
    cat > "$S/terracron-screen.timer" <<EOF
[Unit]
Description=TerraCron: screen off at $SCREEN_OFF, on at $SCREEN_ON

[Timer]
OnCalendar=*-*-* $SCREEN_OFF:00
OnCalendar=*-*-* $SCREEN_ON:00
OnBootSec=2min
OnUnitActiveSec=10min
AccuracySec=10s

[Install]
WantedBy=timers.target
EOF
  else
    rm -f "$R/etc/terracron-screen.env" "$R/usr/local/bin/terracron-screen" "$S/terracron-screen.service" "$S/terracron-screen.timer"
  fi

  # ---- hang watchdog. A page that makes progress changes the screen every minute (the clock,
  # the day/night line); a hung renderer, GPU or compositor leaves it frozen. The check is local:
  # grim (already here for check-kiosk.py) grabs cage's screen; nothing goes over the network.
  # (Chromium's remote-debugging port would need a non-default profile — Chromium 136 ignores it
  # on the default one, which holds the page's settings — and a WebSocket client the image lacks.)
  if [ "$WATCHDOG" = 1 ]; then
    install -m 755 /dev/stdin "$R/usr/local/bin/terracron-kiosk-watchdog" <<'EOF'
#!/bin/bash
# TerraCron kiosk hang watchdog (terracron-kiosk-watchdog.timer, every 60 s). MISSES checks in a
# row with an unchanged screen restart terracron-kiosk.service, at most once per MIN_GAP seconds:
# a static error page from a dead server cannot cause a restart storm. Nothing is checked in the
# first SETTLE seconds after the browser starts.
# A screen that is off is not a hang: while the schedule says off, or the compositor reports no
# output that is on (TV switched off and its HDMI hot-plug gone, `terracron-screen off`, DPMS),
# nothing is grabbed and no miss is counted. When the output query fails or its tool is missing
# (a cage without that protocol), the grab alone decides: a repeated frame is a miss; a failed
# grab is not (with no known output there may be nothing to grab: a TV that is off), so nothing
# is counted and the state is left as it is. A failed grab with an output known to be on is a miss.
# A query that runs into its timeout is different: the compositor is not answering at all (a frozen
# cage does exactly this, and the grab times out too), so that check counts as a miss.
# Why an unchanged frame means a hang: the page's clock (HH:MM, or Mechanical mode's odometer)
# changes once a minute and the whole frame is compared (no crop), so wherever the clock sits, and
# under the night dimmer too (at most 90 %), a live page cannot give MISSES+1 identical grabs:
# grabs are >= 55 s apart, so such a run spans more than a minute.
# All times are the monotonic clock (seconds since boot): no local time string is parsed, and a
# wall-clock step cannot arm or disarm the watchdog.
set -uo pipefail
U=terracron-kiosk.service
D="${STATE_DIRECTORY:-/var/lib/terracron-watchdog}"
SCREEN="${WATCHDOG_SCREEN:-/usr/local/bin/terracron-screen}"
read -r up _ < "${WATCHDOG_UPTIME:-/proc/uptime}"; now=${up%.*}
mkdir -p "$D"
# the state is per boot: a frame, a miss count or a restart time from an earlier boot (uptime
# starts again at 0) is dropped, so it can neither count towards a hang nor rate-limit a restart
boot=$(cat "${WATCHDOG_BOOT_ID:-/proc/sys/kernel/random/boot_id}" 2>/dev/null || echo unknown)
if [ "$(cat "$D/boot" 2>/dev/null)" != "$boot" ]; then
  rm -f "$D/last" "$D/misses" "$D/restarted"; echo "$boot" > "$D/boot"
fi
systemctl is-active -q "$U" || { rm -f "$D/last" "$D/misses"; exit 0; }
since_us=$(systemctl show -p ActiveEnterTimestampMonotonic --value "$U" 2>/dev/null)
[[ "$since_us" =~ ^[0-9]+$ ]] || since_us=$((now * 1000000))
[ $((now - since_us / 1000000)) -ge "$SETTLE" ] || exit 0
if [ -x "$SCREEN" ] && "$SCREEN" in-off-window; then
  rm -f "$D/last" "$D/misses"; exit 0
fi
as_kiosk() { runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$(id -u kiosk)" WAYLAND_DISPLAY=wayland-0 "$@"; }
# outputs that are on, as the compositor reports them: wlopm (power) or wlr-randr (enabled);
# unknown when the query fails or there is no tool; hung when the query runs into its timeout
# (rc 124): the compositor itself is not answering, which is a hang and not a TV that is off
qrc=0
if command -v wlopm >/dev/null; then
  list=$(as_kiosk timeout 10 wlopm 2>/dev/null); qrc=$?
  [ "$qrc" = 0 ] && on=$(awk '$2 == "on"' <<< "$list" | wc -l) || on=unknown
elif command -v wlr-randr >/dev/null; then
  list=$(as_kiosk timeout 10 wlr-randr 2>/dev/null); qrc=$?
  [ "$qrc" = 0 ] && on=$(grep -c '^  Enabled: yes' <<< "$list" || true) || on=unknown
else
  on=unknown
fi
[ "$qrc" = 124 ] && on=hung
if [ "$on" = 0 ]; then
  echo "no screen output on (TV off or unplugged, or the screen is switched off): not checked"
  rm -f "$D/last" "$D/misses"; exit 0
fi
frame=$(as_kiosk timeout 20 grim -t ppm - 2>/dev/null | sha256sum | cut -d' ' -f1) && why="same frame" \
  || { frame=none; why="no screen grab"; }
# no known output and no grab: nothing to judge (a TV that is off or unplugged looks exactly
# like this), so no miss; the state is left as it is
if [ "$on" = unknown ] && [ "$frame" = none ]; then
  echo "output unknown and no screen grab (TV off or unplugged?): not counted"; exit 0
fi
[ "$on" = unknown ] && why="$why; output query failed or unavailable"
[ "$on" = hung ] && why="$why; compositor not answering"
last=$(cat "$D/last" 2>/dev/null || true); misses=$(cat "$D/misses" 2>/dev/null || echo 0)
if [ "$frame" = none ] || [ "$frame" = "$last" ]; then misses=$((misses + 1)); else misses=0; fi
echo "$frame" > "$D/last"; echo "$misses" > "$D/misses"
[ "$misses" -ge "$MISSES" ] || exit 0
restarted=$(cat "$D/restarted" 2>/dev/null || echo 0)
if [ "$restarted" -gt 0 ] && [ $((now - restarted)) -lt "$MIN_GAP" ]; then
  echo "screen unchanged for $misses checks; last restart $((now - restarted)) s ago: waiting (rate limit ${MIN_GAP} s)"
  exit 0
fi
echo "screen unchanged for $misses checks ($why): restarting $U"
echo "$now" > "$D/restarted"; rm -f "$D/last" "$D/misses"
systemctl restart terracron-kiosk.service
EOF
    cat > "$S/terracron-kiosk-watchdog.service" <<'EOF'
[Unit]
Description=TerraCron: restart the kiosk browser when its screen stops changing
After=terracron-kiosk.service

[Service]
Type=oneshot
Environment=MISSES=3 MIN_GAP=1800 SETTLE=180
StateDirectory=terracron-watchdog
ExecStart=/usr/local/bin/terracron-kiosk-watchdog
EOF
    cat > "$S/terracron-kiosk-watchdog.timer" <<'EOF'
[Unit]
Description=TerraCron: kiosk hang check every minute

[Timer]
OnBootSec=3min
OnUnitActiveSec=60s
AccuracySec=5s

[Install]
WantedBy=timers.target
EOF
  else
    rm -f "$R/usr/local/bin/terracron-kiosk-watchdog" "$S/terracron-kiosk-watchdog.service" "$S/terracron-kiosk-watchdog.timer"
  fi

  # ---- updater (runs only when someone runs it; there is no timer)
  install -m 755 /dev/stdin "$R/usr/local/sbin/terracron-kiosk-update" <<'EOF'
#!/bin/bash
# Update this TerraCron kiosk: update every package, re-apply the kiosk's own files with the
# choices it was set up with (/etc/terracron-kiosk-setup.conf), then reboot.
# Arch: the package pin moves to a newer Arch Linux Archive date. Debian, Ubuntu and Raspberry Pi
# OS: apt upgrades from the system's own sources (--archive-date is not used there).
#   terracron-kiosk-update [--archive-date YYYY/MM/DD] [--setup /path/to/setup-kiosk.sh] [--no-reboot]
# --archive-date defaults to yesterday (UTC; today's snapshot may still be filling). --setup takes
# a newer setup-kiosk.sh (from a newer release); default: the copy installed with this kiosk.
# Safe unattended (cron/ssh): one run at a time, it stops at the first failing step and then does
# NOT reboot, so the running kiosk stays up; the journal and stdout show every step.
# Rollback: every pin change is logged in /var/lib/terracron-kiosk/pin-history ("old -> new").
#   To go back, run: terracron-kiosk-update --archive-date <the old date>
#   (pacman -Syyuu moves every package back to that date's versions, then the kiosk reboots).
set -euo pipefail
DATE="" SETUP=/usr/local/share/terracron/setup-kiosk.sh REBOOT=1
while [ $# -gt 0 ]; do
  case "$1" in
    --archive-date) DATE="${2:?}"; shift ;;
    --setup) SETUP="${2:?}"; shift ;;
    --no-reboot) REBOOT=0 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown option: $1"; exit 2 ;;
  esac
  shift
done
DATE="${DATE:-$(date -u -d yesterday +%Y/%m/%d)}"
[[ $DATE =~ ^20[0-9]{2}/(0[1-9]|1[0-2])/(0[1-9]|[12][0-9]|3[01])$ ]] || { echo "--archive-date: YYYY/MM/DD"; exit 2; }
[ "$(date -u -d "${DATE//\//-}" +%s)" -le "$(date -u +%s)" ] || { echo "--archive-date $DATE is in the future"; exit 2; }
[ -f "$SETUP" ] || { echo "no setup script at $SETUP"; exit 2; }
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 2; }
exec 9>/run/terracron-kiosk-update.lock
flock -n 9 || { echo "another terracron-kiosk-update is running"; exit 1; }
server=http://localhost display=kiosk screen_off="" screen_on="" watchdog=1
while IFS='=' read -r k v; do
  case "$k" in server) server=$v ;; display) display=$v ;; screen_off) screen_off=$v ;; screen_on) screen_on=$v ;; watchdog) watchdog=$v ;; esac
done < <(cat /etc/terracron-kiosk-setup.conf 2>/dev/null)
install -d -m 755 /var/lib/terracron-kiosk
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
cp "$SETUP" "$TMP/setup-kiosk.sh"
if ! command -v pacman >/dev/null; then
  echo "$(date -Is) apt upgrade" >> /var/lib/terracron-kiosk/pin-history
  echo "terracron-kiosk-update: apt upgrade, kiosk files from $SETUP"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get -y -q -o Dpkg::Options::=--force-confold dist-upgrade
  DATE=""
else
old="$(sed -n 's|^Server = https://archive.archlinux.org/repos/\([0-9/]*\)/.*|\1|p' /etc/pacman.d/mirrorlist | head -1)"
echo "$(date -Is) ${old:-unpinned} -> $DATE" >> /var/lib/terracron-kiosk/pin-history
echo "terracron-kiosk-update: packages ${old:-unpinned} -> $DATE, kiosk files from $SETUP"
fi
TERRACRON_ARCHIVE_DATE="$DATE" TERRACRON_SCREEN_OFF="$screen_off" TERRACRON_SCREEN_ON="$screen_on" TERRACRON_WATCHDOG="$watchdog" \
  bash "$TMP/setup-kiosk.sh" "$server" "$display"
install -m 755 "$TMP/setup-kiosk.sh" /usr/local/share/terracron/setup-kiosk.sh
echo "terracron-kiosk-update: done$([ "$REBOOT" = 1 ] && echo ', rebooting')"
[ "$REBOOT" = 0 ] || systemctl reboot
EOF
}
# ---- end kiosk files

[[ $SERVER =~ ^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$ ]] || { echo "server must be http(s)://host[:port] with no path, for example http://192.0.2.10 : got '$SERVER'"; exit 1; }
[[ $NAME =~ ^[a-z0-9-]{1,32}$ ]] || { echo "display name: 1-32 of a-z 0-9 -: $NAME"; exit 1; }
screen_schedule_ok || { echo "TERRACRON_SCREEN_OFF / TERRACRON_SCREEN_ON: both HH:MM (24 h, different), or neither"; exit 1; }
[[ $WATCHDOG =~ ^[01]$ ]] || { echo "TERRACRON_WATCHDOG: 0 or 1"; exit 1; }

# ---- checks before touching anything: each failure says what to do about it
[ "$(id -u)" = 0 ] || die "run as root (sudo bash $0 ...)"
[ -d /run/systemd/system ] || die "this system does not run systemd; the kiosk needs it (it is a boot-time service on tty1)"
MACHINE="$(uname -m)"
kiosk_machine_ok "$MACHINE" || die "this is a $MACHINE system; the kiosk needs 64-bit (x86-64 or ARM64). On a Raspberry Pi, flash 'Raspberry Pi OS Lite (64-bit)' (Pi 3, 4, 5 or Zero 2 W)."
OSFAM="$(kiosk_os)"
[ "$OSFAM" != unknown ] || die "unsupported Linux distribution (needs Arch Linux, Debian, Ubuntu or Raspberry Pi OS; see /etc/os-release)"
if [ "$OSFAM" = arch ]; then command -v pacman >/dev/null || die "Arch Linux without pacman?"
else command -v apt-get >/dev/null || die "apt-get not found on a Debian-family system"; fi
FREE_MB="$(df -Pm / | awk 'NR==2 {print $4}')"
[ "${FREE_MB:-0}" -ge 1500 ] || die "only ${FREE_MB:-?} MB free on /: the browser and its libraries need about 1.5 GB. Free some space (or use a larger SD card) and run again."

if [ "$OSFAM" = arch ]; then
  pacman-key --init >/dev/null 2>&1 || true
  pacman-key --populate archlinux >/dev/null
  if [ -n "$ARCHIVE_DATE" ]; then
    echo "Server = https://archive.archlinux.org/repos/${ARCHIVE_DATE}/\$repo/os/\$arch" > /etc/pacman.d/mirrorlist
    pacman -Syyuu --noconfirm
  fi
  pacman -Syu --noconfirm --needed cage chromium mesa noto-fonts ttf-dejavu vulkan-intel intel-media-driver curl grim wlr-randr
  # grim and wlr-randr: the hang watchdog grabs the screen and asks cage which outputs are on.
  # The screen schedule prefers wlopm (output power: the panel sleeps) where the archive has it.
  if [ -n "$SCREEN_OFF" ]; then
    pacman -S --noconfirm --needed wlopm 2>/dev/null || echo "wlopm not in this archive: the screen schedule uses wlr-randr"
  fi
else
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q || die "apt-get update failed: check this machine's internet connection and its apt sources, then run again"
  BROWSER_PKG="$(apt_browser_package)" || die "apt has neither 'chromium' nor 'chromium-browser' to install. On Ubuntu enable the 'universe' component (sudo add-apt-repository universe); on Debian check /etc/apt/sources.list has the main archive."
  echo "browser package: $BROWSER_PKG"
  # the browser with its recommended packages (its sandbox helper); the rest without extras
  apt-get install -y -q "$BROWSER_PKG" || die "could not install $BROWSER_PKG (see the apt messages above)"
  apt-get install -y -q --no-install-recommends cage grim wlr-randr fonts-noto-core fonts-dejavu-core libgl1-mesa-dri curl \
    || die "could not install the kiosk packages (cage, grim, wlr-randr, fonts): on Ubuntu they are in 'universe'; Debian 12 or newer and Raspberry Pi OS (Bookworm or newer) have them"
  if [ -n "$SCREEN_OFF" ]; then
    apt-get install -y -q --no-install-recommends wlopm 2>/dev/null || echo "wlopm not available here: the screen schedule uses wlr-randr"
  fi
fi
BROWSER="$(find_browser "")" || die "the browser was installed but no chromium binary was found in /usr/bin or /snap/bin"
browser_is_snap "$BROWSER" "" && echo "note: this Chromium is a snap package (Ubuntu): its start page goes in the kiosk user's home folder, the only place a snap may read."
[ -x /usr/bin/cage ] || die "cage was installed but /usr/bin/cage is missing"
# the boot page shows "connecting…" until the server answers, then opens the map
URL="file://$(boot_page "$BROWSER" "")#${SERVER}/?kiosk&display=${NAME}"
# no graphics device at all: the kiosk cannot draw (cloud and server kernels often lack the drivers)
if ! ls /dev/dri/card* >/dev/null 2>&1; then
  echo "WARNING: this machine has no graphics device (/dev/dri is empty), so the kiosk screen will stay black."
  echo "         On a virtual machine or cloud image, install the full kernel (Debian: apt-get install linux-image-amd64;"
  echo "         Ubuntu: apt-get install linux-generic) and reboot. On a Raspberry Pi, check that dtoverlay=vc4-kms-v3d is in the boot config.txt."
fi

if ! id kiosk >/dev/null 2>&1; then
  useradd -m -s /bin/bash kiosk
fi
for g in video render input; do getent group "$g" >/dev/null && usermod -aG "$g" kiosk; done

# Browser flags live in an env file so a VM (no GPU: SwiftShader) and real
# hardware (Intel iGPU: default GPU path) differ only there.
if systemd-detect-virt -q; then GPUFLAGS="--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader --ignore-gpu-blocklist"; else GPUFLAGS="--ignore-gpu-blocklist"; fi

# switched-off optional timers are disabled before their files go (no dangling links)
[ "$WATCHDOG" = 1 ] || systemctl disable --now terracron-kiosk-watchdog.timer >/dev/null 2>&1 || true
[ -n "$SCREEN_OFF" ] || systemctl disable --now terracron-screen.timer >/dev/null 2>&1 || true
kiosk_files ""

# A VM's virtual GPU defaults to 1280x800: ask for 1080p like a TV.
if systemd-detect-virt -q && [ -f /etc/default/grub ] && ! grep -q 'video=Virtual-1' /etc/default/grub; then
  sed -i -E 's/^GRUB_CMDLINE_LINUX_DEFAULT="([^"]*)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 video=Virtual-1:1920x1080"/' /etc/default/grub
  if command -v grub-mkconfig >/dev/null && [ -d /boot/grub ]; then grub-mkconfig -o /boot/grub/grub.cfg >/dev/null; fi
fi

systemctl daemon-reload
systemctl set-default graphical.target
systemctl disable getty@tty1.service >/dev/null 2>&1 || true
systemctl enable terracron-kiosk.service terracron-hwinfo.service
# A wall display never sleeps. The hang watchdog's SETTLE compares /proc/uptime (counts time
# suspended) with systemd's start time (does not), so after a suspend a freshly started browser
# would be checked from its first minute. Masking is idempotent: a re-run changes nothing.
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
[ "$WATCHDOG" = 0 ] || systemctl enable terracron-kiosk-watchdog.timer
[ -z "$SCREEN_OFF" ] || systemctl enable terracron-screen.timer
echo "KIOSK_SETUP_DONE $(date -Is) url=${URL}"
