#!/usr/bin/env bash
# Dry-run check of setup-kiosk.sh (no root, no pacman, nothing outside a temp directory): pulls
# the file writers out of the script, writes the kiosk's files under a temp root and checks them,
# then runs the generated watchdog and screen scripts against stub grim/systemctl/runuser.
# Usage: bash deploy/kiosk/test-setup-kiosk.sh [setup-kiosk.sh]   (default: the one next to this file)
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="${1:-$HERE/setup-kiosk.sh}"
fail=0
check() { if "$@"; then echo "ok    $CHECK"; else echo "FAIL  $CHECK"; fail=1; fi; }
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
has() { grep -Fq -- "$1" "$2"; }
lacks() { ! grep -Fq -- "$1" "$2"; }

CHECK="setup-kiosk.sh parses (bash -n)"; check bash -n "$SCRIPT"
FN="$(sed -n '/^# ---- kiosk files/,/^# ---- end kiosk files/p' "$SCRIPT")"
if [ -z "$FN" ]; then
  CHECK="kiosk file writers exist in setup-kiosk.sh"; check false
  echo "TEST_FAILED"; exit 1
fi
eval "$FN"
SERVER="http://192.0.2.7" NAME="hall" URL="file:///usr/share/terracron/boot.html#http://192.0.2.7/?kiosk&display=hall"
GPUFLAGS="--ignore-gpu-blocklist" SELF="$SCRIPT"

# ---- defaults: watchdog on, no screen schedule
R="$T/default"; SCREEN_OFF="" SCREEN_ON="" WATCHDOG=1
kiosk_files "$R"
U="$R/etc/systemd/system"
CHECK="kiosk unit written";                                   check test -f "$U/terracron-kiosk.service"
EXEC="$(grep '^ExecStart=' "$U/terracron-kiosk.service" 2>/dev/null)"
for f in --kiosk --ozone-platform=wayland --noerrdialogs --no-first-run --autoplay-policy=no-user-gesture-required --hide-crash-restore-bubble --check-for-update-interval=31536000; do
  CHECK="browser keeps/gets $f";                              check grep -Fq -- "$f" <<< "$EXEC"
done
for f in --disable-infobars --disable-session-crashed-bubble --no-sandbox --disable-web-security --disable-site-isolation-trials \
         --remote-debugging-port --remote-debugging-address --allow-file-access-from-files --disable-gpu-sandbox --user-data-dir; do
  CHECK="browser has no $f";                                  check bash -c '! grep -Fq -- "$1" <<< "$2"' _ "$f" "$EXEC"
done
CHECK="a hung browser gets 10 s to stop, not systemd's 90";   check grep -Fxq 'TimeoutStopSec=10' "$U/terracron-kiosk.service"
CHECK="browser processes that outlive cage are killed";      check grep -Fxq 'ExecStopPost=+-/usr/bin/pkill -KILL -u kiosk -f /usr/lib/chromium/' "$U/terracron-kiosk.service"
CHECK="env file: hardware GPU flags only";                    check grep -Fxq 'TERRACRON_FLAGS="--ignore-gpu-blocklist"' "$R/etc/terracron-kiosk.env"
CHECK="setup choices recorded for the updater";               check bash -c 'grep -qx "server=http://192.0.2.7" "$1" && grep -qx "display=hall" "$1" && grep -qx "watchdog=1" "$1"' _ "$R/etc/terracron-kiosk-setup.conf"
CHECK="setup-kiosk.sh keeps a copy of itself for the updater"; check cmp -s "$SCRIPT" "$R/usr/local/share/terracron/setup-kiosk.sh"
# watchdog units
CHECK="watchdog timer written";                               check test -f "$U/terracron-kiosk-watchdog.timer"
CHECK="  checks every 60 s";                                  check has 'OnUnitActiveSec=60s' "$U/terracron-kiosk-watchdog.timer"
CHECK="  first check 3 min after boot";                       check has 'OnBootSec=3min' "$U/terracron-kiosk-watchdog.timer"
CHECK="  enabled by timers.target";                           check has 'WantedBy=timers.target' "$U/terracron-kiosk-watchdog.timer"
CHECK="watchdog service: 3 misses, one restart per 30 min";   check bash -c 'grep -q "^Environment=MISSES=3 MIN_GAP=1800 SETTLE=180$" "$1"' _ "$U/terracron-kiosk-watchdog.service"
CHECK="watchdog script executable and parses";                check bash -c 'test -x "$1" && bash -n "$1"' _ "$R/usr/local/bin/terracron-kiosk-watchdog"
CHECK="watchdog restarts the browser unit";                   check has 'systemctl restart terracron-kiosk.service' "$R/usr/local/bin/terracron-kiosk-watchdog"
CHECK="watchdog makes no network call";                       check bash -c '! grep -Eq "curl|wget|http://|https://|/dev/tcp" "$1"' _ "$R/usr/local/bin/terracron-kiosk-watchdog"
CHECK="kiosk installs grim and wlr-randr (the watchdog's grab and output query)"
check bash -c 'grep -q "^ *pacman -Syu .* grim wlr-randr$" "$1"' _ "$SCRIPT"
# the setup script's systemctl calls cannot run here (dry run): this only proves the call is in it,
# next to the enable calls, for all four sleep targets (a suspend would skip the watchdog's SETTLE)
CHECK="setup masks sleep, suspend, hibernate and hybrid-sleep (never suspends)"
check bash -c 'sed -n "/^systemctl daemon-reload$/,\$p" "$1" | grep -qx "systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target"' _ "$SCRIPT"
CHECK="no screen schedule: no screen timer";                  check test ! -e "$U/terracron-screen.timer"
CHECK="no screen schedule: no screen service or settings";    check bash -c '! ls "$1"/etc/systemd/system/terracron-screen* "$1"/etc/terracron-screen.env "$1"/usr/local/bin/terracron-screen 2>/dev/null | grep -q .' _ "$R"
CHECK="updater executable and parses";                        check bash -c 'test -x "$1" && bash -n "$1"' _ "$R/usr/local/sbin/terracron-kiosk-update"
CHECK="updater: one run at a time (flock)";                   check has 'flock -n' "$R/usr/local/sbin/terracron-kiosk-update"
CHECK="updater: rollback note";                               check grep -q '^# Rollback:' "$R/usr/local/sbin/terracron-kiosk-update"
CHECK="updater: no update timer (runs only when asked)";      check test ! -e "$U/terracron-kiosk-update.timer"

# ---- the watchdog itself, with stub grim / systemctl / runuser / id / wlopm. Time is the stub
# uptime (WATCHDOG_UPTIME, /proc/uptime format); systemctl reports the browser's start both as
# ActiveEnterTimestampMonotonic (µs since boot) and as the localised ActiveEnterTimestamp string,
# printed in whatever TZ the run has, exactly as a real kiosk in that zone would print it.
B="$T/bin"; mkdir -p "$B"
WD="$R/usr/local/bin/terracron-kiosk-watchdog"
BOOT_WALL=1767571200                      # wall clock at boot: 2026-01-05 00:00 UTC
cat > "$B/grim" <<EOF
#!/bin/sh
echo grab >> "$T/grims"
[ -f "$T/grim.fail" ] && exit 1
cat "$T/frame"
EOF
cat > "$B/systemctl" <<EOF
#!/bin/sh
case "\$1" in
  is-active) exit 0 ;;
  show) case "\$*" in
          *ActiveEnterTimestampMonotonic*) cat "$T/start_us" ;;
          *ActiveEnterTimestamp*) \${STUB_TZ:+env TZ=\$STUB_TZ} date -d @\$(( $BOOT_WALL + \$(cat "$T/start_us") / 1000000 )) '+%a %Y-%m-%d %H:%M:%S %Z' ;;
        esac ;;
  restart) echo "\$2" >> "$T/restarts"; echo "\$(cut -d. -f1 "$T/uptime")000000" > "$T/start_us" ;;
esac
EOF
cat > "$B/wlopm" <<EOF
#!/bin/sh
[ -f "$T/wl.hang" ] && exit 124          # what `timeout` returns when the compositor never answers
[ -f "$T/wl.fail" ] && exit 1
[ \$# -eq 0 ] && cat "$T/outputs"
exit 0
EOF
printf '#!/bin/sh\nshift 3\nexec "$@"\n' > "$B/runuser"      # runuser -u kiosk -- CMD...
printf '#!/bin/sh\necho 1000\n' > "$B/id"
chmod +x "$B"/*
# frames: a 32x18 binary PPM (what grim -t ppm writes); one pixel at a clock position set to VAL
mkppm() { python3 - "$@" <<'PY'
import sys
out, pos, val = sys.argv[1], sys.argv[2], int(sys.argv[3])
W, H = 32, 18
px = bytearray(((x * 7 + y * 3) % 50) for y in range(H) for x in range(W) for _ in range(3))   # the (unchanging) map
at = {"none": None, "bottom-left": (1, 16), "top-left": (1, 2), "middle-left": (1, 9), "bottom-right": (30, 16), "mech-odometer": (16, 16)}[pos]
if at:
    i = (at[1] * W + at[0]) * 3
    px[i:i + 3] = bytes([val] * 3)
open(out, "wb").write(b"P6\n%d %d\n255\n" % (W, H) + bytes(px))
PY
}
up=0 STEP=0                               # STEP: how far the wall clock was stepped after boot (NTP)
wd() { up=$((up + 60)); echo "$up.42 1.00" > "$T/uptime"
       PATH="$B:$PATH" STATE_DIRECTORY="$ST" WATCHDOG_UPTIME="$T/uptime" WATCHDOG_BOOT_ID="$T/boot_id" WATCHDOG_NOW=$((BOOT_WALL + up + STEP)) WATCHDOG_SCREEN="${WSCREEN:-$T/no-screen-script}" \
       MISSES=3 MIN_GAP=1800 SETTLE=180 bash "$WD" >> "$T/wd.log" 2>&1; }
restarts() { [ -f "$T/restarts" ] && wc -l < "$T/restarts" || echo 0; }
grabs() { [ -f "$T/grims" ] && wc -l < "$T/grims" || echo 0; }
misses() { cat "$ST/misses" 2>/dev/null || echo 0; }
fresh() { ST="$T/state-$1"; echo boot-A > "$T/boot_id"; rm -rf "$ST" "$T/restarts" "$T/grims" "$T/grim.fail" "$T/wl.fail" "$T/wl.hang"; mkdir -p "$ST"; : > "$T/wd.log"
          up=1000; echo 1000000000 > "$T/start_us"         # the browser started 1000 s after boot
          echo "HDMI-A-1 on" > "$T/outputs"; mkppm "$T/frame" none 0; }

# (c) identical frames, output on: in every time zone, nothing before SETTLE, a restart on the 3rd miss
for zone in Australia/Sydney Asia/Shanghai UTC; do
  export TZ="$zone"; fresh "${zone//\//-}"
  wd; wd                                   # 60 s and 120 s after the browser started
  CHECK="[$zone] within SETTLE (180 s) of the browser start: no grab, no miss"; check test "$(grabs)" = 0 -a "$(misses)" = 0
  wd                                       # 180 s: first grab (nothing to compare yet)
  CHECK="[$zone] checked from SETTLE on";                    check test "$(grabs)" = 1
  wd; wd
  CHECK="[$zone] two misses: no restart yet";                check test "$(restarts)" = 0 -a "$(misses)" = 2
  wd
  CHECK="[$zone] third miss restarts terracron-kiosk.service"; check bash -c 'test "$(cat "$1" 2>/dev/null)" = terracron-kiosk.service' _ "$T/restarts"
done
export TZ=UTC
# rate limit and settle after the restart (still frozen), all on the monotonic clock
wd; wd
CHECK="the restart starts a new SETTLE: no grab in its first 180 s"; check test "$(grabs)" = 4
for i in 1 2 3 4 5 6 7 8; do wd; done
CHECK="still frozen within 30 min: rate limit, no second restart"; check test "$(restarts)" = 1
CHECK="  and the log says it is waiting";                    check grep -q 'rate limit' "$T/wd.log"
up=$((up + 1800)); wd; wd; wd; wd
CHECK="after 30 min the next misses restart again";          check test "$(restarts)" = 2
# a reboot: the last restart's uptime is from the previous boot (larger than now): no rate limit
fresh reboot; echo 999999 > "$ST/restarted"; for i in 1 2 3 4 5 6; do wd; done
CHECK="a restart remembered from before a reboot does not block the next one"; check test "$(restarts)" = 1
# N2: the previous boot restarted the browser at a SMALLER uptime than the hang on this boot
fresh reboot2; for i in 1 2 3 4 5 6; do wd; done          # boot A: restart at uptime 1360
CHECK="(setup) boot A restarted the browser once";           check test "$(restarts)" = 1
echo boot-B > "$T/boot_id"; up=1400; echo 1400000000 > "$T/start_us"   # reboot; browser up at 1400 s
for i in 1 2 3 4 5 6; do wd; done                         # frozen from the start; 400 s after A's restart
CHECK="state from the previous boot (smaller uptime) does not rate-limit this boot"; check test "$(restarts)" = 2
# systemctl's local time string in a zone GNU date cannot read here (AEDT read in UTC): no effect
fresh zonestring; export STUB_TZ=Australia/Sydney; for i in 1 2 3 4 5 6; do wd; done; unset STUB_TZ
CHECK="an unreadable local time string (AEDT) does not disarm the watchdog"; check test "$(restarts)" = 1
# the wall clock is stepped back an hour (NTP) after the browser started: no effect on the watchdog
fresh clockstep; STEP=-3600; for i in 1 2 3 4 5 6; do wd; done; STEP=0
CHECK="wall clock stepped back 1 h: still restarts on the 3rd miss"; check test "$(restarts)" = 1
# output unknown (query fails) AND no grab: nothing to judge (a TV that is off looks the same), so no
# miss, the state is left as it is, and the log says why; a known output that is on with no grab is a miss
fresh noanswer; touch "$T/wl.fail" "$T/grim.fail"; echo boot-A > "$ST/boot"; echo 2 > "$ST/misses"; echo prevframe > "$ST/last"
for i in $(seq 1 40); do wd; done
CHECK="output query failing, grab failing: never a restart (40 min)"; check test "$(restarts)" = 0
CHECK="  state left as it is (misses 2, last frame kept)";  check test "$(misses)" = 2 -a "$(cat "$ST/last")" = prevframe
CHECK="  and the log says why";                              check grep -q 'output unknown and no screen grab' "$T/wd.log"
# the query TIMES OUT and there is no grab: the compositor itself is not answering (seen on a real cage frozen
# with SIGSTOP: wlr-randr and grim both ran into their timeouts). That is a hang, not a TV that is off.
fresh hungcompositor; touch "$T/wl.hang" "$T/grim.fail"; for i in 1 2 3 4 5 6; do wd; done; rm -f "$T/wl.hang"
CHECK="compositor not answering (query times out, no grab): restart on the 3rd miss"; check test "$(restarts)" = 1
CHECK="  and the log says why";                              check grep -q 'compositor not answering' "$T/wd.log"
fresh grabfail-on; touch "$T/grim.fail"; for i in 1 2 3 4 5 6; do wd; done
CHECK="output on, grab failing: restart on the 3rd miss";    check test "$(restarts)" = 1
# N3: the output query fails (cage without the protocol): fall back to the grab
fresh queryfail; touch "$T/wl.fail"; n=0
for i in $(seq 1 40); do n=$((1 - n)); mkppm "$T/frame" bottom-left $((255 * n)); wd; done
CHECK="output query failing, page changing: never a miss or restart (40 min)"; check test "$(misses)" = 0 -a "$(restarts)" = 0
mkppm "$T/frame" none 0; for i in 1 2 3 4; do wd; done
CHECK="output query failing, frame frozen: restart on the 3rd miss"; check test "$(restarts)" = 1
# no output tool installed at all: the grab decides
B3="$T/bin3"; cp -r "$B" "$B3"; rm "$B3/wlopm"
fresh notool; n=0
for i in $(seq 1 20); do n=$((1 - n)); mkppm "$T/frame" bottom-left $((255 * n)); B_SAVE="$B"; B="$B3"; wd; B="$B_SAVE"; done
CHECK="no output tool, page changing: never a miss";          check test "$(misses)" = 0 -a "$(restarts)" = 0
mkppm "$T/frame" none 0; for i in 1 2 3 4; do B_SAVE="$B"; B="$B3"; wd; B="$B_SAVE"; done
CHECK="no output tool, grab repeats the last frame: restart on the 3rd miss"; check test "$(restarts)" = 1
fresh notool-nograb; touch "$T/grim.fail"; for i in $(seq 1 40); do B_SAVE="$B"; B="$B3"; wd; B="$B_SAVE"; done
CHECK="no output tool, grab failing: never a miss or restart (40 min)"; check test "$(misses)" = 0 -a "$(restarts)" = 0
CHECK="  and the log says why";                              check grep -q 'output unknown and no screen grab' "$T/wd.log"
# (a) no output at all (TV off and its hot-plug gone): no grab, no miss, never a restart
fresh nooutput; : > "$T/outputs"; touch "$T/grim.fail"; for i in $(seq 1 40); do wd; done
CHECK="no output: never a miss";                             check test "$(misses)" = 0
CHECK="no output: never a restart (40 min)";                 check test "$(restarts)" = 0
CHECK="  and the log says why";                              check grep -q 'no screen output' "$T/wd.log"
fresh outputoff; echo "HDMI-A-1 off" > "$T/outputs"; mkppm "$T/frame" none 0; for i in $(seq 1 40); do wd; done
CHECK="output powered off (terracron-screen off / DPMS): never a miss or restart"; check test "$(misses)" = 0 -a "$(restarts)" = 0
# wlr-randr (no wlopm on the kiosk): an output that is disabled or absent is not checked either
B2="$T/bin2"; cp -r "$B" "$B2"; rm "$B2/wlopm"
printf '#!/bin/sh\ncat "%s"\n' "$T/randr" > "$B2/wlr-randr"; chmod +x "$B2/wlr-randr"
printf 'HDMI-A-1 "Some TV (HDMI-A-1)"\n  Enabled: no\n' > "$T/randr"
fresh randroff; touch "$T/grim.fail"
for i in $(seq 1 10); do B_SAVE="$B"; B="$B2"; wd; B="$B_SAVE"; done
CHECK="wlr-randr: disabled output: never a miss or restart";  check test "$(misses)" = 0 -a "$(restarts)" = 0
printf 'HDMI-A-1 "Some TV (HDMI-A-1)"\n  Enabled: yes\n' > "$T/randr"; rm -f "$T/grim.fail"
for i in $(seq 1 4); do B_SAVE="$B"; B="$B2"; wd; B="$B_SAVE"; done
CHECK="wlr-randr: enabled output with a frozen frame: restart"; check test "$(restarts)" = 1

# (d) a quiet but healthy page: only the clock changes (once a minute: HH:MM), wherever the
# clock is (bottom, top, middle, the UTC clock, Mechanical mode's odometer), and with the night
# dimmer at its maximum (90 %: a white digit pixel is 25 instead of 255): never a miss
for pos in bottom-left top-left middle-left bottom-right mech-odometer; do
  for val in 255 25; do
    fresh "clock-$pos-$val"; n=0
    for i in $(seq 1 20); do n=$((1 - n)); mkppm "$T/frame" "$pos" $((val * n)); wd; done
    CHECK="only the clock changes ($pos, digit pixel $val): never a miss in 20 min"; check test "$(misses)" = 0 -a "$(restarts)" = 0
  done
done
# the numbers behind it: grabs are >= 55 s apart (OnUnitActiveSec=60s, AccuracySec=5s); MISSES
# misses need MISSES+1 identical grabs, >= MISSES*55 s apart end to end, which must exceed 60 s,
# so a clock that changes every minute always breaks the run
CHECK="MISSES x 55 s > 60 s (a minute clock always changes within a run of misses)"; check test $((3 * 55)) -gt 60
CHECK="night dimmer cannot black out the screen (web/schema.js: nightStrength max 90)"
check grep -q 'key: "nightStrength", min: 0, max: 90,' "$HERE/../../web/schema.js"

# ---- screen schedule set
R="$T/sched"; SCREEN_OFF="23:00" SCREEN_ON="07:00" WATCHDOG=0
CHECK="23:00/07:00 is a valid schedule";                      check screen_schedule_ok
kiosk_files "$R"
U="$R/etc/systemd/system"
CHECK="screen timer written";                                 check test -f "$U/terracron-screen.timer"
CHECK="  fires at the off time";                              check has 'OnCalendar=*-*-* 23:00:00' "$U/terracron-screen.timer"
CHECK="  fires at the on time";                               check has 'OnCalendar=*-*-* 07:00:00' "$U/terracron-screen.timer"
CHECK="  re-applies after a reboot or browser restart";       check bash -c 'grep -q "^OnBootSec=" "$1" && grep -q "^OnUnitActiveSec=10min" "$1"' _ "$U/terracron-screen.timer"
CHECK="screen service runs 'terracron-screen auto'";          check has 'ExecStart=/usr/local/bin/terracron-screen auto' "$U/terracron-screen.service"
CHECK="screen script executable and parses";                  check bash -c 'test -x "$1" && bash -n "$1"' _ "$R/usr/local/bin/terracron-screen"
CHECK="screen script uses the compositor's power command";    check bash -c 'grep -q "wlopm" "$1" && grep -q "wlr-randr" "$1"' _ "$R/usr/local/bin/terracron-screen"
CHECK="WATCHDOG=0: no watchdog timer";                        check test ! -e "$U/terracron-kiosk-watchdog.timer"
win() { SCREEN_CONF="$R/etc/terracron-screen.env" SCREEN_NOW="$1" bash "$R/usr/local/bin/terracron-screen" in-off-window; }
for t in 23:00 23:30 00:00 06:59; do CHECK="  $t is in the 23:00-07:00 off window"; check win "$t"; done
for t in 07:00 12:00 22:59; do CHECK="  $t is outside it"; check eval "! win $t"; done
printf 'SCREEN_OFF=01:00\nSCREEN_ON=05:00\n' > "$T/day.env"
CHECK="  01:00-05:00 (no wrap): 03:00 off, 05:30 on"
check bash -c 'SCREEN_CONF="$1" SCREEN_NOW=03:00 bash "$2" in-off-window && ! SCREEN_CONF="$1" SCREEN_NOW=05:30 bash "$2" in-off-window' _ "$T/day.env" "$R/usr/local/bin/terracron-screen"
# (b) the watchdog leaves a scheduled-off screen alone: no grab, no miss, no restart
fresh sched; printf 'SCREEN_OFF=23:00\nSCREEN_ON=07:00\n' > "$T/sched.env"
for i in $(seq 1 10); do SCREEN_CONF="$T/sched.env" SCREEN_NOW=23:30 WSCREEN="$R/usr/local/bin/terracron-screen" wd; done
CHECK="watchdog skips while the screen is scheduled off";     check test "$(grabs)" = 0 -a "$(misses)" = 0 -a "$(restarts)" = 0
for i in $(seq 1 4); do SCREEN_CONF="$T/sched.env" SCREEN_NOW=12:00 WSCREEN="$R/usr/local/bin/terracron-screen" wd; done
CHECK="  and checks again outside the off window";            check test "$(restarts)" = 1

# ---- schedule validation
for bad in "25:00 07:00" "23:00 " " 07:00" "7:00 23:00" "23:00 23:00"; do
  SCREEN_OFF="${bad% *}" SCREEN_ON="${bad#* }"
  CHECK="schedule '$bad' refused";                             check eval '! screen_schedule_ok'
done
SCREEN_OFF="" SCREEN_ON=""
CHECK="both unset = always on (valid)";                       check screen_schedule_ok
# a re-run without the schedule removes the screen files again
SCREEN_OFF="" SCREEN_ON="" WATCHDOG=1; kiosk_files "$R"
CHECK="re-run without a schedule removes the screen timer";   check test ! -e "$R/etc/systemd/system/terracron-screen.timer"

# ---- updater refuses a bad date before touching anything
CHECK="updater refuses a malformed --archive-date"
check bash -c '! bash "$1" --archive-date 2026/13/40 --no-reboot >/dev/null 2>&1' _ "$T/default/usr/local/sbin/terracron-kiosk-update"
# ---- other distributions: Debian, Ubuntu, Raspberry Pi OS
mk_os() { printf '%s\n' "$@" > "$T/os-release"; echo "$T/os-release"; }
CHECK="os: Arch Linux is arch";                               check test "$(kiosk_os "$(mk_os 'ID=arch')")" = arch
CHECK="os: Debian is debian";                                 check test "$(kiosk_os "$(mk_os 'ID=debian')")" = debian
CHECK="os: Ubuntu (ID_LIKE=debian) is debian";                check test "$(kiosk_os "$(mk_os 'ID=ubuntu' 'ID_LIKE=debian')")" = debian
CHECK="os: Raspberry Pi OS 32-bit (raspbian) is debian";      check test "$(kiosk_os "$(mk_os 'ID=raspbian' 'ID_LIKE=debian')")" = debian
CHECK="os: quoted values are read";                           check test "$(kiosk_os "$(mk_os 'ID="ubuntu"' 'ID_LIKE="debian"')")" = debian
CHECK="os: Fedora is unknown";                                check test "$(kiosk_os "$(mk_os 'ID=fedora' 'ID_LIKE="rhel centos"')")" = unknown
CHECK="os: a missing os-release is unknown";                  check test "$(kiosk_os "$T/nope")" = unknown
CHECK="machine: x86_64 and aarch64 are accepted";             check bash -c "$FN"'; kiosk_machine_ok x86_64 && kiosk_machine_ok aarch64'
CHECK="machine: 32-bit ARM is refused";                       check bash -c "$FN"'; ! kiosk_machine_ok armv7l && ! kiosk_machine_ok armv6l && ! kiosk_machine_ok i686'
# apt-cache stub: $STUB_HAVE lists the packages with an installable version
printf '#!/bin/sh\n[ "$1" = policy ] || exit 1\ncase " $STUB_HAVE " in *" $2 "*) printf "%%s:\\n  Installed: (none)\\n  Candidate: 1.2-3\\n" "$2" ;; *" $2:none "*) printf "%%s:\\n  Installed: (none)\\n  Candidate: (none)\\n" "$2" ;; esac\n' > "$T/apt-cache"; chmod +x "$T/apt-cache"
pick() { STUB_HAVE="$1" APT_CACHE="$T/apt-cache" apt_browser_package; }
CHECK="browser package: Debian and Raspberry Pi OS have chromium";     check test "$(pick 'chromium')" = chromium
CHECK="browser package: chromium wins when both exist";               check test "$(pick 'chromium chromium-browser')" = chromium
CHECK="browser package: only chromium-browser (Ubuntu, older Pi OS)"; check test "$(pick 'chromium-browser')" = chromium-browser
CHECK="browser package: a name with no candidate is skipped";         check test "$(pick 'chromium:none chromium-browser')" = chromium-browser
none() { ! pick ''; }
CHECK="browser package: none at all is an error";                     check none
mkdir -p "$T/b1/usr/bin" "$T/b2/usr/bin" "$T/b3/snap/bin" "$T/b4"
: > "$T/b1/usr/bin/chromium"; : > "$T/b2/usr/bin/chromium-browser"; : > "$T/b3/snap/bin/chromium"; chmod +x "$T"/b1/usr/bin/* "$T"/b2/usr/bin/* "$T"/b3/snap/bin/*
CHECK="browser binary: /usr/bin/chromium";                    check test "$(find_browser "$T/b1")" = /usr/bin/chromium
CHECK="browser binary: /usr/bin/chromium-browser";            check test "$(find_browser "$T/b2")" = /usr/bin/chromium-browser
CHECK="browser binary: the snap";                             check test "$(find_browser "$T/b3")" = /snap/bin/chromium
nob() { ! find_browser "$T/b4" >/dev/null; }
CHECK="browser binary: none found is an error";               check nob
R="$T/cb"; SCREEN_OFF="" SCREEN_ON="" WATCHDOG=1 BROWSER=/usr/bin/chromium-browser
kiosk_files "$R"
CHECK="chromium-browser: the unit starts the browser named in the env file"; check has '"${TERRACRON_BROWSER:-/usr/bin/chromium}" --kiosk' "$R/etc/systemd/system/terracron-kiosk.service"
CHECK="  env file names it";                                  check grep -Fxq 'TERRACRON_BROWSER="/usr/bin/chromium-browser"' "$R/etc/terracron-kiosk.env"
CHECK="  leftover browser processes are killed by its own path"; check grep -Fxq 'ExecStopPost=+-/usr/bin/pkill -KILL -u kiosk -f /usr/lib/chromium-browser/' "$R/etc/systemd/system/terracron-kiosk.service"
CHECK="  no placeholder left in the unit";                    check lacks '@BROWSER_KILL@' "$R/etc/systemd/system/terracron-kiosk.service"
export KIOSK_HOME=/kioskhome     # where the kiosk user's home would be (looked up with getent on a real kiosk)
BROWSER=/snap/bin/chromium; kiosk_files "$T/sn"
CHECK="snap browser: its start page is in the kiosk user's home";  check cmp -s "$T/sn/usr/share/terracron/boot.html" "$T/sn/kioskhome/terracron/boot.html"
CHECK="  the page's address follows";                          check test "$(boot_page /snap/bin/chromium "$T/sn")" = /kioskhome/terracron/boot.html
# Ubuntu: /usr/bin/chromium-browser is a script that starts the snap
mkdir -p "$T/ub/usr/bin"; printf '#!/bin/sh\nexec /snap/bin/chromium "$@"\n' > "$T/ub/usr/bin/chromium-browser"; chmod +x "$T/ub/usr/bin/chromium-browser"
BROWSER=/usr/bin/chromium-browser; kiosk_files "$T/ub"
CHECK="Ubuntu's chromium-browser script is recognised as a snap"; check browser_is_snap /usr/bin/chromium-browser "$T/ub"
CHECK="  its start page is in the kiosk user's home";         check test -f "$T/ub/kioskhome/terracron/boot.html"
CHECK="  its leftover processes are killed by the snap path"; check grep -Fxq 'ExecStopPost=+-/usr/bin/pkill -KILL -u kiosk -f /snap/chromium/' "$T/ub/etc/systemd/system/terracron-kiosk.service"
notsnap() { ! browser_is_snap /usr/bin/chromium "$T/b1"; }
CHECK="a normal chromium is not a snap";                      check notsnap
CHECK="  its start page stays in /usr/share";                 check test "$(boot_page /usr/bin/chromium "$T/b1")" = /usr/share/terracron/boot.html
CHECK="  and no copy is made in a home folder";               check test ! -e "$T/cb/kioskhome"
CHECK="the snap's start page is handed to the kiosk user (a snap reads only its own user's files)"; check has 'chown -R kiosk:kiosk "$(dirname "$P")"' "$SCRIPT"
CHECK="a machine with no graphics device is told so";         check has 'has no graphics device (/dev/dri is empty)' "$SCRIPT"
CHECK="snap browser: killed by the snap path";                check grep -Fxq 'ExecStopPost=+-/usr/bin/pkill -KILL -u kiosk -f /snap/chromium/' "$T/sn/etc/systemd/system/terracron-kiosk.service"
unset BROWSER
CHECK="apt systems install from apt, never pacman";           check bash -c 'grep -q "apt-get install -y -q --no-install-recommends cage grim wlr-randr" "$1"' _ "$SCRIPT"
onlyarch() { local a b c; a="$(grep -n '^if \[ "\$OSFAM" = arch \]; then$' "$SCRIPT" | tail -1 | cut -d: -f1)"; b="$(grep -n '^  pacman -Syu ' "$SCRIPT" | head -1 | cut -d: -f1)"; c="$(grep -n '^  export DEBIAN_FRONTEND=noninteractive$' "$SCRIPT" | tail -1 | cut -d: -f1)"; [ -n "$a" ] && [ -n "$b" ] && [ -n "$c" ] && [ "$a" -lt "$b" ] && [ "$b" -lt "$c" ]; }
CHECK="pacman runs only in the Arch branch, apt in the other"; check onlyarch
CHECK="checks come before the first package command";         check bash -c '[ "$(grep -n "kiosk_machine_ok \"\$MACHINE\"" "$1" | head -1 | cut -d: -f1)" -lt "$(grep -n "^  pacman-key --init" "$1" | head -1 | cut -d: -f1)" ]' _ "$SCRIPT"
CHECK="the updater upgrades with apt where there is no pacman"; check has 'apt-get -y -q -o Dpkg::Options::=--force-confold dist-upgrade' "$T/default/usr/local/sbin/terracron-kiosk-update"
CHECK="  and still parses";                                   check bash -n "$T/default/usr/local/sbin/terracron-kiosk-update"

[ "$fail" = 0 ] && echo "TEST_OK" || { echo "TEST_FAILED"; exit 1; }
