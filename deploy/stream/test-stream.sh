#!/usr/bin/env bash
# Checks of the stream role (deploy/stream/, and install.sh's stream parts). Needs no root and touches nothing
# outside a temp directory. What it covers:
#   - settings: resolution, bitrate, encoder choice (with stub ffmpeg), the command lines, the unit file
#   - the stream key: never in a log line, in the plan, or in the installer's files; the key file's mode;
#     whether ffmpeg can take the key from a file (reported, never assumed)
#   - the installer's helpers: stream.env created once with an empty key, mode 0600, never overwritten
#   - the safe first settings: valid for the real engine, applied once, never over an existing document
#   - a real run (needs Xvfb, ffmpeg with x11grab + libx264, python3): Xvfb + a stand-in browser +
#     ffmpeg recording to a file at 1080 and 4k, a keyframe every 2 s, silent AAC; stop on SIGTERM;
#     browser death takes everything down; RTMP push to a local listener with the key never logged
# What it cannot cover (UNVERIFIED.md): the real Chromium rendering the page, h264_nvenc, YouTube.
# Usage: bash deploy/stream/test-stream.sh        (TERRACRON_STREAM_FFMPEG=/path/ffmpeg to pick a build)
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
STREAM="$HERE/terracron-stream"
INSTALL="$ROOT/deploy/install.sh"
FF="${TERRACRON_STREAM_FFMPEG:-}"
if [ -z "$FF" ]; then   # a stripped ffmpeg earlier in PATH (no lavfi, no x11grab) is not a usable build
  for c in "$(command -v ffmpeg)" /usr/bin/ffmpeg /usr/local/bin/ffmpeg; do
    [ -x "$c" ] && "$c" -hide_banner -devices 2>&1 | grep -q x11grab && "$c" -hide_banner -filters 2>&1 | grep -q anullsrc && { FF="$c"; break; }
  done
fi
fail=0
check_all() { local f="$1" a; shift; for a in "$@"; do "$f" "$a" || return 1; done; }
check() { if "$@"; then echo "ok    $CHECK"; else echo "FAIL  $CHECK"; fail=1; fi; }
skip() { echo "skip  $1"; }
tbase="${TMPDIR:-/tempfs}"; [ -d "$tbase" ] || tbase=/tmp
T="$(mktemp -d "$tbase/terracron-stream-test.XXXXXX")"
EPID=""
cleanup() {
  [ -z "$EPID" ] || kill "$EPID" 2>/dev/null
  pkill -f "$T/" 2>/dev/null
  rm -rf "$T"
}
trap cleanup EXIT
has() { grep -Fq -- "$1" "$2"; }
lacks() { ! grep -Fq -- "$1" "$2"; }
KEY="TESTKEY-4f9a-91c2-77ab-0d3e"

# true when no process has a command line containing $1. The bracket trick keeps pgrep from matching
# its own command line (and any bash -c that carries the pattern as an argument).
gone() { ! pgrep -f "[${1:0:1}]${1:1}" >/dev/null; }

# ---- files parse
CHECK="terracron-stream parses (bash -n)";   check bash -n "$STREAM"
CHECK="seed-settings.sh parses (bash -n)";   check bash -n "$HERE/seed-settings.sh"
CHECK="install.sh parses (bash -n)";         check bash -n "$INSTALL"
CHECK="python helper parses";                check python3 -I -m py_compile "$HERE/test-engine.py"
rm -rf "$HERE/__pycache__"

# ---- unit file
U="$HERE/terracron-stream.service"
CHECK="unit runs as a dedicated user, not root";   check bash -c 'grep -Fxq User=terracron-stream "$1" && ! grep -Eq "^User=root" "$1"' _ "$U"
CHECK="unit restarts always, every 10 s";          check bash -c 'grep -Fxq Restart=always "$1" && grep -Fxq RestartSec=10 "$1"' _ "$U"
CHECK="no restart loop while there is no key (78)"; check has 'RestartPreventExitStatus=78' "$U"
CHECK="unit never gives up retrying";              check has 'StartLimitIntervalSec=0' "$U"
CHECK="CPUQuota default 600% (documented)";        check has 'CPUQuota=600%' "$U"
CHECK="key file is systemd's EnvironmentFile";     check has 'EnvironmentFile=-/etc/terracron/stream.env' "$U"
CHECK="unit never names a key value";              check bash -c '! grep -Eq "^Environment=.*STREAM_KEY" "$1"' _ "$U"
CHECK="stop reaches ffmpeg, Chromium and Xvfb together"; check bash -c 'grep -Fxq KillMode=mixed "$1" && grep -Eq "^TimeoutStopSec=" "$1"' _ "$U"
CHECK="unit can coexist with the engine (no shared port, no shared user, own state dir)"; check bash -c '! grep -q terracron-engine "$1" && grep -Fxq StateDirectory=terracron-stream "$1" && ! grep -Eq "^User=terracron$" "$1"' _ "$U"
CHECK="unit is sandboxed (no new privileges, strict file system)"; check bash -c 'grep -Fxq NoNewPrivileges=yes "$1" && grep -Fxq ProtectSystem=strict "$1"' _ "$U"
if command -v systemd-analyze >/dev/null 2>&1; then
  CHECK="systemd-analyze verify finds no problem in the unit"
  cp "$U" "$T/terracron-stream.service"; chmod 644 "$T/terracron-stream.service"; sed -i "s|^ExecStart=.*|ExecStart=/bin/true|" "$T/terracron-stream.service"
  check bash -c '! systemd-analyze verify "$1" 2>&1 | grep -v -E "terracron-stream\.service: (Command .*is not executable|Failed to create)" | grep -q "terracron-stream.service"' _ "$T/terracron-stream.service"
else skip "systemd-analyze not installed"; fi

# ---- the capture script's helpers
. "$STREAM"
CHECK="1080 is 1920x1080 at 6000 kbit/s";   check bash -c '. "$1"; st_resolution 1080 && [ "$W $H $DEFBR" = "1920 1080 6000" ]' _ "$STREAM"
CHECK="4k is 3840x2160 at 20000 kbit/s";    check bash -c '. "$1"; st_resolution 4k && [ "$W $H $DEFBR" = "3840 2160 20000" ]' _ "$STREAM"
CHECK="an unknown resolution is refused";   check bash -c '. "$1"; ! st_resolution 720' _ "$STREAM"
CHECK="bitrates: 6000 6000k 6M 6.5M";       check bash -c '. "$1"; [ "$(st_kbps 6000)" = 6000 ] && [ "$(st_kbps 6000k)" = 6000 ] && [ "$(st_kbps 6M)" = 6000 ] && [ "$(st_kbps 6.5M)" = 6500 ]' _ "$STREAM"
CHECK="a bad bitrate is refused";           check bash -c '. "$1"; ! st_kbps fast && ! st_kbps 6x' _ "$STREAM"
CHECK="page address is <server>/?kiosk&display=<name>"; check bash -c '. "$1"; [ "$(st_page_url http://192.0.2.5/ stream)" = "http://192.0.2.5/?kiosk&display=stream" ]' _ "$STREAM"
VA="$(st_video_args x264 6000)"
for f in "-c:v libx264" "-preset veryfast" "-b:v 6000k" "-maxrate 6000k" "-minrate 6000k" "-bufsize 12000k" "nal-hrd=cbr" "-g 60" "-keyint_min 60" "-sc_threshold 0"; do
  CHECK="x264 args have $f"; check grep -Fq -- "$f" <<< "$VA"
done
VA="$(st_video_args nvenc 20000)"
for f in "-c:v h264_nvenc" "-rc cbr" "-b:v 20000k" "-maxrate 20000k" "-g 60"; do
  CHECK="nvenc args have $f"; check grep -Fq -- "$f" <<< "$VA"
done
GF="$(st_gl_flags software)"
CHECK="software GL flags as in the kiosk";  check bash -c 'grep -Fq -- "--use-angle=swiftshader" <<< "$1" && grep -Fq -- "--enable-unsafe-swiftshader" <<< "$1"' _ "$GF"
BF="$(st_browser_flags 1920 1080 /p "$GF")"
for f in --kiosk --autoplay-policy=no-user-gesture-required --noerrdialogs --no-first-run --ozone-platform=x11 --window-size=1920,1080 --user-data-dir=/p; do
  CHECK="browser has $f"; check grep -Fq -- "$f" <<< "$BF"
done
for f in --no-sandbox --disable-web-security --remote-debugging-port --disable-gpu-sandbox; do
  CHECK="browser has no $f"; check bash -c '! grep -Fq -- "$1" <<< "$2"' _ "$f" "$BF"
done
CHECK="test file formats: flv mp4 mkv ts, nothing else"; check bash -c '. "$1"; st_file_format a.flv >/dev/null && st_file_format a.MP4 >/dev/null && st_file_format a.mkv >/dev/null && st_file_format a.ts >/dev/null && ! st_file_format a.txt' _ "$STREAM"

# encoder choice with stub ffmpeg builds
printf '#!/bin/sh\nexit 0\n' > "$T/ff-ok"; printf '#!/bin/sh\necho "Cannot load libcuda.so.1" >&2\nexit 1\n' > "$T/ff-nonv"; chmod +x "$T/ff-ok" "$T/ff-nonv"
CHECK="auto picks nvenc when the 1-second test encode works"; check bash -c '. "$1"; FFMPEG="$2"; [ "$(st_pick_encoder auto)" = nvenc ]' _ "$STREAM" "$T/ff-ok"
CHECK="auto falls back to x264 when it fails";               check bash -c '. "$1"; FFMPEG="$2"; [ "$(st_pick_encoder auto)" = x264 ]' _ "$STREAM" "$T/ff-nonv"
CHECK="x264 forces x264 without testing";                    check bash -c '. "$1"; FFMPEG="$2"; [ "$(st_pick_encoder x264)" = x264 ]' _ "$STREAM" "$T/ff-ok"
CHECK="nvenc forces nvenc without testing";                  check bash -c '. "$1"; FFMPEG="$2"; [ "$(st_pick_encoder nvenc)" = nvenc ]' _ "$STREAM" "$T/ff-nonv"
CHECK="an unknown encoder setting is refused";               check bash -c '. "$1"; ! st_pick_encoder vaapi' _ "$STREAM"
if [ -n "$FF" ] && "$FF" -hide_banner -encoders 2>&1 | grep -q h264_nvenc && ! "$FF" -hide_banner -f lavfi -i color=s=640x360:d=1 -c:v h264_nvenc -f null - >/dev/null 2>&1; then
  CHECK="real ffmpeg without a usable GPU: auto falls back to x264"; check bash -c '. "$1"; FFMPEG="$2"; [ "$(st_pick_encoder auto)" = x264 ]' _ "$STREAM" "$FF"
fi

# ---- plans (what would run), with the key set
export TERRACRON_STREAM_KEY="$KEY" TERRACRON_STREAM_BROWSER="$T/browser" TERRACRON_STREAM_HOME="$T/home" TERRACRON_STREAM_PLAN=1
mkdir -p "$T/home"; printf '#!/bin/sh\nexec sleep 1000\n' > "$T/browser"; chmod +x "$T/browser"
plan() { TERRACRON_STREAM_FFMPEG="${PLAN_FF:-$T/ff-nonv}" "$STREAM" 2>&1; }
P="$(TERRACRON_STREAM_ENCODER=x264 plan)"
CHECK="plan: default 1920x1080, 6000k, x264, flv to YouTube";  check bash -c 'grep -Fq "1920x1080" <<< "$1" && grep -Fq -- "-b:v 6000k" <<< "$1" && grep -Fq libx264 <<< "$1" && grep -Fq "rtmps://a.rtmps.youtube.com/live2/" <<< "$1"' _ "$P"
CHECK="plan: 30 fps, mouse not drawn, x11grab, silent stereo AAC 128k"; check bash -c 'grep -Fq -- "-framerate 30" <<< "$1" && grep -Fq -- "-draw_mouse 0" <<< "$1" && grep -Fq "x11grab" <<< "$1" && grep -Fq "anullsrc=channel_layout=stereo" <<< "$1" && grep -Fq -- "-b:a 128k" <<< "$1"' _ "$P"
CHECK="plan: page is ?kiosk&display=stream";                   check grep -Fq 'http://127.0.0.1/?kiosk&display=stream' <<< "$P"
CHECK="plan: the stream key is not shown";                     check bash -c '! grep -Fq -- "$2" <<< "$1"' _ "$P" "$KEY"
P="$(TERRACRON_STREAM_RESOLUTION=4k TERRACRON_STREAM_DISPLAY=wall TERRACRON_STREAM_SERVER=http://192.0.2.3:8080 plan)"
CHECK="plan: 4k is 3840x2160 at 20000k, own display name and server"; check bash -c 'grep -Fq "3840x2160" <<< "$1" && grep -Fq -- "-b:v 20000k" <<< "$1" && grep -Fq "http://192.0.2.3:8080/?kiosk&display=wall" <<< "$1"' _ "$P"
P="$(TERRACRON_STREAM_BITRATE=9M TERRACRON_STREAM_INGEST=rtmps://example.invalid:443/live2 plan)"
CHECK="plan: bitrate and ingest URL overridable";              check bash -c 'grep -Fq -- "-b:v 9000k" <<< "$1" && grep -Fq "rtmps://example.invalid:443/live2/" <<< "$1"' _ "$P"
P="$(TERRACRON_STREAM_ENCODER=nvenc plan)"
CHECK="plan: encoder nvenc forced, and logged";                check bash -c 'grep -Fq "h264_nvenc" <<< "$1" && grep -Fq "encoder: nvenc" <<< "$1"' _ "$P"
P="$(PLAN_FF="$T/ff-ok" plan)"   # (a bare PLAN_FF= assignment here would leak into the later plans)
CHECK="plan: auto chose nvenc (stub that works) and logged it"; check grep -Fq 'encoder: nvenc (setting: auto)' <<< "$P"
P="$(plan)"
CHECK="plan: auto fell back to x264 and logged why";           check grep -Fq 'encoder: x264 (setting: auto); h264_nvenc' <<< "$P"
P="$(TERRACRON_STREAM_OUTPUT="$T/x.mp4" TERRACRON_STREAM_KEY="" plan)"
CHECK="plan: test output needs no key and says nothing is sent"; check bash -c 'grep -Fq "nothing is sent" <<< "$1" && grep -Fq "x.mp4" <<< "$1" && grep -Fq "movflags" <<< "$1" && ! grep -Fq rtmp <<< "$1"' _ "$P"
for bad in "TERRACRON_STREAM_RESOLUTION=720" "TERRACRON_STREAM_ENCODER=vaapi" "TERRACRON_STREAM_BITRATE=fast" "TERRACRON_STREAM_BITRATE=100" "TERRACRON_STREAM_DISPLAY=Bad_Name" "TERRACRON_STREAM_SERVER=ftp://x" "TERRACRON_STREAM_INGEST=http://x/live2" "TERRACRON_STREAM_OUTPUT=/x/file.txt"; do
  CHECK="a bad setting is refused (78): $bad"; check bash -c 'env "$1" TERRACRON_STREAM_FFMPEG="$3" "$2" >/dev/null 2>&1; [ $? = 78 ]' _ "$bad" "$STREAM" "$T/ff-nonv"
done
CHECK="no key: exit 78 (systemd does not retry), message names the file"; check bash -c 'out="$(TERRACRON_STREAM_KEY= TERRACRON_STREAM_FFMPEG="$2" "$1" 2>&1)"; rc=$?; [ $rc = 78 ] && grep -Fq /etc/terracron/stream.env <<< "$out"' _ "$STREAM" "$T/ff-nonv"
CHECK="a key with odd characters is refused without showing it"; check bash -c 'out="$(TERRACRON_STREAM_KEY="bad key;rm" TERRACRON_STREAM_FFMPEG="$2" "$1" 2>&1)"; rc=$?; [ $rc = 78 ] && ! grep -Fq "bad key" <<< "$out"' _ "$STREAM" "$T/ff-nonv"

# ---- the frozen-picture watch (a local web server stands in for YouTube's thumbnail)
mkdir -p "$T/thumb"; echo one > "$T/thumb/a.jpg"
WPORT="$(python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
python3 -I -m http.server "$WPORT" --bind 127.0.0.1 --directory "$T/thumb" >/dev/null 2>&1 &
WSRV=$!; sleep 1
# prints how watching for at most $1 s ended: frozen | quiet; the watch's log goes to $2
watch_run() { TERRACRON_STREAM_WATCH_URL="http://127.0.0.1:$WPORT/$3" timeout "$1" bash -c '. "$1"; st_watch abcdefghijk 3 1' _ "$STREAM" 2> "$2" && echo frozen || echo quiet; }
( sleep 2.5; echo two > "$T/thumb/a.jpg" ) &
CHECK="watch: a picture that changed and then stopped is frozen"; check test "$(watch_run 12 "$T/w1.log" a.jpg)" = frozen
CHECK="watch: one that never changed since the start restarts nothing, and says so"; check bash -c '[ "$1" = quiet ] && [ "$(grep -c WARNING "$2")" = 1 ]' _ "$(watch_run 7 "$T/w2.log" a.jpg)" "$T/w2.log"
( for i in 1 2 3 4 5 6 7 8; do sleep 1; echo "n$i" > "$T/thumb/b.jpg"; done ) &
CHECK="watch: one that keeps changing is not frozen";             check test "$(watch_run 8 "$T/w3.log" b.jpg)" = quiet
CHECK="watch: failed downloads (404) restart nothing";            check test "$(watch_run 6 "$T/w4.log" none.jpg)" = quiet
CHECK="watch: an id that is not one is refused (exit 78)";        check bash -c 'TERRACRON_STREAM_WATCH="../x" TERRACRON_STREAM_KEY=abcd TERRACRON_STREAM_FFMPEG="$2" "$1" >/dev/null 2>&1; [ $? = 78 ]' _ "$STREAM" "$T/ff-nonv"

# ---- key delivery: ask the ffmpeg that is installed (never assume)
printf '#!/bin/sh\ncase "$*" in *-/rtmp_playpath*) exit 0;; esac\nexit 1\n' > "$T/ff-file"; chmod +x "$T/ff-file"
CHECK="probe: an ffmpeg that takes -/rtmp_playpath is detected"; check bash -c '. "$1"; FFMPEG="$2"; st_file_option_ok' _ "$STREAM" "$T/ff-file"
CHECK="probe: one that does not is detected";                    check bash -c '. "$1"; FFMPEG="$2"; ! st_file_option_ok' _ "$STREAM" "$T/ff-nonv"
P="$(PLAN_FF="$T/ff-file" plan)"
CHECK="file delivery: -/rtmp_playpath <file>, URL has no key"; check bash -c 'f="$(grep "^ffmpeg:" <<< "$1")"; grep -Fq -- "-/rtmp_playpath" <<< "$f" && grep -Eq "rtmps://a.rtmps.youtube.com/live2$" <<< "$f" && ! grep -Fq -- "$2" <<< "$1"' _ "$P" "$KEY"
CHECK="file delivery: the key file is mode 600";             check grep -Fq "keyfile: 600" <<< "$P"
P="$(plan)"
CHECK="argv delivery (this ffmpeg has no file option): warning is logged"; check bash -c 'grep -Fq "key delivery: argv" <<< "$1" && grep -Fq "WARNING" <<< "$1" && grep -Fq "SECURITY.md" <<< "$1"' _ "$P"
if [ -n "$FF" ]; then
  # st_file_option_ok lives in the stream script: ask it in a child shell, as the checks above do
  if bash -c '. "$1"; FFMPEG="$2"; st_file_option_ok' _ "$STREAM" "$FF"; then echo "info  $FF accepts -/rtmp_playpath: the key is delivered from a file"
  else echo "info  $FF does NOT accept -/rtmp_playpath: the key is delivered in ffmpeg's command line (SECURITY.md)"; fi
fi
unset TERRACRON_STREAM_PLAN

# ---- installer helpers
FN="$(sed -n '/^# ---- stream role helpers/,/^SRC=/p' "$INSTALL" | sed '$d')"
if [ -z "$FN" ]; then CHECK="stream helper functions exist in install.sh"; check false
else
  eval "$FN"
  R="$T/root"; mkdir -p "$R"
  ENV_OWNER="" stream_env_file "$R"
  F="$R/etc/terracron/stream.env"
  CHECK="stream.env created";                           check test -f "$F"
  CHECK="stream.env is mode 600";                       check bash -c '[ "$(stat -c %a "$1")" = 600 ]' _ "$F"
  CHECK="stream.env has an EMPTY key line";             check grep -Fxq 'TERRACRON_STREAM_KEY=' "$F"
  CHECK="stream.env: no key is set"; if stream_key_set "$F"; then check false; else check true; fi
  CHECK="a key line with a value counts as set";        check bash -c 'FN="$1"; eval "$FN"; printf "TERRACRON_STREAM_KEY=abcd-1234\n" > "$2"; stream_key_set "$2"' _ "$FN" "$T/k.env"
  CHECK="an empty or commented key does not count";     check bash -c 'FN="$1"; eval "$FN"; ! stream_key_set "$2" && printf "#TERRACRON_STREAM_KEY=abcd\nTERRACRON_STREAM_KEY=\n" > "$3" && ! stream_key_set "$3"' _ "$FN" "$F" "$T/k2.env"
  echo "TERRACRON_STREAM_KEY=$KEY" > "$F"; chmod 640 "$F"
  ENV_OWNER="" stream_env_file "$R"
  CHECK="an existing stream.env is never overwritten";  check grep -Fxq "TERRACRON_STREAM_KEY=$KEY" "$F"
  CHECK="an existing stream.env is never re-moded";     check bash -c '[ "$(stat -c %a "$1")" = 640 ]' _ "$F"
  CHECK="installer's template holds no key value";      check bash -c '! grep -Eq "^TERRACRON_STREAM_KEY=[^[:space:]#]" <<< "$1" && ! grep -Fq -- "$2" <<< "$1"' _ "$(stream_env_template)" "$KEY"
  SERVER="http://192.0.2.7" STREAM_DISPLAY="wall" STREAM_RES="4k" STREAM_ENC="nvenc" STREAM_CPU="400%"
  D="$(stream_dropin)"
  CHECK="drop-in carries server, display, resolution, encoder, quota"; check bash -c 'for w in TERRACRON_STREAM_SERVER=http://192.0.2.7 TERRACRON_STREAM_DISPLAY=wall TERRACRON_STREAM_RESOLUTION=4k TERRACRON_STREAM_ENCODER=nvenc CPUQuota=400%; do grep -Fq "$w" <<< "$1" || exit 1; done' _ "$D"
  STREAM_CPU=none; CHECK="quota none resets the limit"; check bash -c 'grep -Fxq "CPUQuota=" <<< "$1"' _ "$(stream_dropin)"
  printf '#!/bin/sh\ncase "$2" in chromium) echo "  Candidate: (none)";; chromium-browser) echo "  Candidate: 1.0";; esac\n' > "$T/apt"; chmod +x "$T/apt"
  CHECK="apt: chromium-browser is used when chromium has no candidate"; check bash -c 'FN="$1"; eval "$FN"; [ "$(APT_CACHE="$2" stream_apt_browser)" = chromium-browser ]' _ "$FN" "$T/apt"
fi
CHECK="install.sh has the --stream role and its options";     check bash -c 'for w in "--stream)" "--stream-display)" "--stream-resolution)" "--stream-encoder)" "--stream-cpu-quota)"; do grep -Fq -- "$w" "$1" || exit 1; done' _ "$INSTALL"
CHECK="pacman gets xorg-server-xvfb chromium ffmpeg";         check grep -Fq 'xorg-server-xvfb chromium noto-fonts ttf-dejavu mesa' "$INSTALL"
CHECK="--all does not include the stream";                    check bash -c '! grep -Eq -- "--all\).*STREAM=1" "$1"' _ "$INSTALL"
CHECK="stream role needs --server when there is no --web";    check has '--stream without --web needs --server' "$INSTALL"
CHECK="installer starts the stream only when a key is set";   check has 'stream_key_set /etc/terracron/stream.env' "$INSTALL"
CHECK="settings are seeded before the stream starts";         check bash -c 'a="$(grep -n "stream_seed_settings" "$1" | head -1 | cut -d: -f1)"; b="$(grep -n "systemctl restart terracron-stream.service" "$1" | head -1 | cut -d: -f1)"; [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ]' _ "$INSTALL"
CHECK="release carries deploy/stream";                        check has 'deploy/stream' "$ROOT/deploy/make-release.sh"

# ---- safe first settings
# the real live bus on a free port; $1 = state dir, $2 = write token (or empty). Sets EPID and PORT.
start_engine() {
  mkdir -p "$1"; rm -f "$T/hold" "$T/port"; mkfifo "$T/hold"
  TERRACRON_WRITE_TOKEN="$2" python3 -I "$HERE/test-engine.py" "$ROOT/engine" "$1/state" < "$T/hold" > "$T/port" 2>"$T/engine.err" &
  EPID=$!; exec 9> "$T/hold"
  for _ in $(seq 1 100); do [ -s "$T/port" ] && break; sleep 0.1; done
  PORT="$(head -1 "$T/port")"
}
stop_engine() { exec 9>&-; [ -z "$EPID" ] || kill "$EPID" 2>/dev/null; wait "$EPID" 2>/dev/null; EPID=""; }

. "$HERE/seed-settings.sh"
DOC="$(stream_seed_doc)"
CHECK="seed document is valid JSON";                          check bash -c 'python3 -I -c "import json,sys; json.loads(sys.argv[1])" "$1"' _ "$DOC"
CHECK="seed document passes the engine's own validator";      check python3 -I -c "
import sys, json
sys.path.insert(0, sys.argv[1])
from terracron_engine.live.state import validate_settings
validate_settings(json.loads(sys.argv[2]))" "$ROOT/engine" "$DOC"
CHECK="seed: home pin, custom pins, callsign off; art set open"; check python3 -I -c "
import json, sys
d = json.loads(sys.argv[1])
assert d['home'] is False and d['pins'] is False and d['customPins'] == [] and d['callsign'] is False and d['set'] == 'open'" "$DOC"
CHECK="seed: alert, radar, MUF and ISS-video layers off";     check python3 -I -c "
import json, sys
d = json.loads(sys.argv[1])
for k in ('quake-alerts', 'lightning-alerts', 'nws-alerts', 'precip-radar', 'precip-radar-loop', 'muf-3000km', 'iss-cameras'):
    assert d['layers'][k] == 0, k
assert not any(v for v in d['layers'].values())" "$DOC"
CHECK="seed: the data-credits line is not switched off";      check bash -c '! grep -Eiq "credit|legends" <<< "$1"' _ "$DOC"
CHECK="seed layer ids exist in the engine's layer table";     check python3 -I -c "
import json, re, sys
ids = set(re.findall(r'\"([a-z0-9-]+)\", \"\d+\"\]', open(sys.argv[2]).read()))
d = json.loads(sys.argv[1])
assert set(d['layers']) <= ids, set(d['layers']) - ids" "$DOC" "$ROOT/web/ids.js"

if command -v python3 >/dev/null && python3 -I -c "import sys; sys.path.insert(0, '$ROOT/engine'); from terracron_engine import live" 2>/dev/null; then
  start_engine "$T/st" ""
  SURL="http://127.0.0.1:$PORT"
  if [[ $PORT =~ ^[0-9]+$ ]]; then
    CHECK="real engine: a new display has no settings yet";   check bash -c '[ "$(curl -fsS "$1/api/settings/stream" | tr -d " \n")" = "{}" ]' _ "$SURL"
    CHECK="seeding creates the display";                      check bash -c '. "$1"; stream_seed_settings "$2" stream >/dev/null' _ "$HERE/seed-settings.sh" "$SURL"
    CHECK="the engine stored home=false, set=open, layers off"; check bash -c 'curl -fsS "$1/api/settings/stream" | python3 -I -c "import json,sys; d=json.load(sys.stdin); assert d[\"home\"] is False and d[\"set\"]==\"open\" and d[\"layers\"][\"precip-radar\"]==0"' _ "$SURL"
    curl -fsS -X PUT -H 'Content-Type: application/json' --data '{"home": true, "set": "open", "zoom": "world"}' "$SURL/api/settings/mine" >/dev/null
    OUT="$(. "$HERE/seed-settings.sh"; stream_seed_settings "$SURL" mine)"
    CHECK="an existing display is left alone (message)";      check grep -Fq 'left as they are' <<< "$OUT"
    CHECK="an existing display's settings are unchanged";     check bash -c '[ "$(curl -fsS "$1/api/settings/mine" | tr -d " \n")" = "{\"home\":true,\"set\":\"open\",\"zoom\":\"world\"}" ]' _ "$SURL"
    # the race: a document saved between the read and the write is refused by the engine (If-Match "0" -> 409)
    CHECK="the engine itself refuses a seed over an existing document (409)"; check bash -c '[ "$(. "$1"; stream_seed_doc | curl -sS -o /dev/null -w "%{http_code}" -X PUT -H "Content-Type: application/json" -H "If-Match: \"0\"" --data-binary @- "$2/api/settings/mine")" = 409 ]' _ "$HERE/seed-settings.sh" "$SURL"
    CHECK="the existing document survived that attempt";      check bash -c 'curl -fsS "$1/api/settings/mine" | python3 -I -c "import json,sys; assert json.load(sys.stdin)[\"home\"] is True"' _ "$SURL"
    CHECK="unreachable server: seeding fails (exit 1)";       check bash -c '. "$1"; ! stream_seed_settings http://127.0.0.1:9 stream >/dev/null 2>&1' _ "$HERE/seed-settings.sh"
  else CHECK="real engine live bus started for the seed test ($(head -c 200 "$T/engine.err"))"; check false; fi
  stop_engine
  # a write token: the engine refuses without it; the seed reads it from engine.env and sends it from a file
  WT="wt-$(date +%s)-0123456789abcdef"
  start_engine "$T/st2" "$WT"
  if [[ $PORT =~ ^[0-9]+$ ]]; then
    SURL="http://127.0.0.1:$PORT"
    printf 'TERRACRON_WRITE_%s=%s\n' TOKEN "$WT" > "$T/engine.env"
    CHECK="token engine: seeding without the token fails (exit 1)"; check bash -c '. "$1"; ! stream_seed_settings "$2" stream >/dev/null 2>&1' _ "$HERE/seed-settings.sh" "$SURL"
    CHECK="token engine: seeding with engine.env's token works";    check bash -c '. "$1"; stream_seed_settings "$2" stream "$3" >/dev/null' _ "$HERE/seed-settings.sh" "$SURL" "$T/engine.env"
    CHECK="token engine: the display now has the seed";             check bash -c 'curl -fsS "$1/api/settings/stream" | python3 -I -c "import json,sys; assert json.load(sys.stdin)[\"set\"] == \"open\""' _ "$SURL"
  else CHECK="real engine with a write token started"; check false; fi
  stop_engine
  CHECK="seeding never puts the token in a curl command line";   check bash -c '! grep "curl" "$1" | grep -Fq "\$tok"' _ "$HERE/seed-settings.sh"
else skip "engine libraries not importable here: seed test against the real engine skipped"; fi

# ---- real runs
have_real=0
if command -v Xvfb >/dev/null && [ -n "$FF" ] && command -v ffprobe >/dev/null && "$FF" -hide_banner -encoders 2>&1 | grep -q libx264; then have_real=1; fi
if [ "$have_real" = 0 ]; then skip "Xvfb, ffmpeg (x11grab, libx264, anullsrc) or ffprobe missing: the real runs are skipped"
else
  export TERRACRON_STREAM_FFMPEG="$FF" TERRACRON_STREAM_WAIT=0 TERRACRON_STREAM_SETTLE=1 TERRACRON_STREAM_ENCODER=x264 TERRACRON_STREAM_X_DISPLAY=:97
  export TERRACRON_STREAM_BROWSER="$T/browser" TERRACRON_STREAM_HOME="$T/home"
  # 1080: a file, 7 s, a keyframe every 2 s
  OUT="$T/o1080.mp4"
  TERRACRON_STREAM_OUTPUT="$OUT" TERRACRON_STREAM_DURATION=7 "$STREAM" > "$T/run1.log" 2>&1; rc=$?
  CHECK="1080 run: exits 0 after its duration";                 check test "$rc" = 0
  CHECK="1080 run: log names the encoder";                      check grep -Fq 'encoder: x264' "$T/run1.log"
  V="$(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height,r_frame_rate,pix_fmt -of csv=p=0 "$OUT" 2>/dev/null)"
  A="$(ffprobe -v error -select_streams a:0 -show_entries stream=codec_name,channels,sample_rate -of csv=p=0 "$OUT" 2>/dev/null)"
  CHECK="1080 run: h264 1920x1080 30 fps yuv420p";              check test "$V" = "h264,1920,1080,yuv420p,30/1"
  CHECK="1080 run: stereo AAC audio track";                     check test "$A" = "aac,44100,2"
  KF="$(ffprobe -v error -select_streams v:0 -show_entries packet=pts_time,flags -of csv=p=0 "$OUT" 2>/dev/null | awk -F, '$2 ~ /K/ {printf "%.0f ", $1}')"
  CHECK="1080 run: keyframes every 2 s (got: $KF)";              check bash -c 'set -- $1; [ $# -ge 3 ] && [ "$1" = 0 ] && [ "$2" = 2 ] && [ "$3" = 4 ]' _ "$KF"
  BR="$(ffprobe -v error -select_streams v:0 -show_entries packet=size -of csv=p=0 "$OUT" 2>/dev/null | awk '{s+=$1} END {print int(s*8/7/1000)}')"
  CHECK="1080 run: video rate is at or below the 6000k cap (got ${BR}k)"; check test "${BR:-99999}" -le 6600
  CHECK="no process left behind (Xvfb :97, stand-in browser)";   check_all gone "Xvfb :97" "$T/browser"
  # 4k
  OUT="$T/o4k.mp4"
  TERRACRON_STREAM_RESOLUTION=4k TERRACRON_STREAM_OUTPUT="$OUT" TERRACRON_STREAM_DURATION=4 "$STREAM" > "$T/run4.log" 2>&1; rc=$?
  V="$(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height,r_frame_rate -of csv=p=0 "$OUT" 2>/dev/null)"
  CHECK="4k run: exits 0, h264 3840x2160 30 fps";                check bash -c '[ "$1" = 0 ] && [ "$2" = "h264,3840,2160,30/1" ]' _ "$rc" "$V"
  # .flv works too
  TERRACRON_STREAM_OUTPUT="$T/o.flv" TERRACRON_STREAM_DURATION=3 "$STREAM" > "$T/runf.log" 2>&1
  CHECK=".flv test output is a valid video";                     check bash -c 'ffprobe -v error -select_streams v:0 -show_entries stream=codec_name -of csv=p=0 "$1" | grep -Fxq h264' _ "$T/o.flv"
  # SIGTERM: stops cleanly, the file is finished, nothing is left
  OUT="$T/term.mp4"
  TERRACRON_STREAM_OUTPUT="$OUT" "$STREAM" > "$T/runt.log" 2>&1 &
  SP=$!; sleep 5; kill -TERM "$SP"; wait "$SP"; rc=$?
  CHECK="SIGTERM: exits 0";                                      check test "$rc" = 0
  CHECK="SIGTERM: the recording is a finished, readable file";   check bash -c 'ffprobe -v error -select_streams v:0 -show_entries stream=width -of csv=p=0 "$1" | grep -Fxq 1920' _ "$OUT"
  CHECK="SIGTERM: Xvfb, browser and ffmpeg are gone";            check_all gone "Xvfb :97" "$T/browser" "$OUT"
  # browser death
  printf '#!/bin/sh\nexec sleep 3\n' > "$T/browser-dies"; chmod +x "$T/browser-dies"
  TERRACRON_STREAM_BROWSER="$T/browser-dies" TERRACRON_STREAM_SETTLE=1 TERRACRON_STREAM_OUTPUT="$T/dead.mp4" "$STREAM" > "$T/rund.log" 2>&1 &
  SP=$!
  for _ in $(seq 1 40); do kill -0 "$SP" 2>/dev/null || break; sleep 0.5; done
  CHECK="browser dies: the whole stream ends (so systemd restarts it)"; check bash -c '! kill -0 "$1" 2>/dev/null' _ "$SP"
  wait "$SP"; rc=$?
  CHECK="browser dies: non-zero exit";                           check test "$rc" != 0
  CHECK="browser dies: Xvfb and ffmpeg are gone too";            check_all gone "Xvfb :97" "$T/dead.mp4"
  # RTMP push to a local listener; the key must reach the server and never a log
  PORT="$(python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
  "$FF" -hide_banner -v error -rtmp_listen 1 -f flv -i "rtmp://127.0.0.1:$PORT/live2/$KEY" -t 6 -c copy -y "$T/recv.flv" > "$T/recv.log" 2>&1 &
  RP=$!; sleep 1
  TERRACRON_STREAM_KEY="$KEY" TERRACRON_STREAM_INGEST="rtmp://127.0.0.1:$PORT/live2" TERRACRON_STREAM_DURATION=4 "$STREAM" > "$T/runr.log" 2>&1; rc=$?
  wait "$RP" 2>/dev/null
  CHECK="rtmp push: the listener received h264 + aac under the key"; check bash -c 'ffprobe -v error -show_entries stream=codec_name -of csv=p=0 "$1" | sort | tr "\n" " " | grep -Fq "aac h264"' _ "$T/recv.flv"
  CHECK="rtmp push: the key is in no log line";                  check bash -c '! grep -Fq -- "$2" "$1"' _ "$T/runr.log" "$KEY"
  CHECK="rtmp push: the log says where it sent (without the key)"; check grep -Fq "sending to rtmp://127.0.0.1:$PORT/live2/<stream key>" "$T/runr.log"
  # YouTube shows a frozen picture: the whole stream ends, so systemd starts a new one
  echo f1 > "$T/thumb/c.jpg"; ( sleep 5; echo f2 > "$T/thumb/c.jpg" ) &
  PORT="$(python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
  "$FF" -hide_banner -v error -rtmp_listen 1 -f flv -i "rtmp://127.0.0.1:$PORT/live2/$KEY" -t 40 -c copy -y "$T/recvw.flv" > "$T/recvw.log" 2>&1 &
  RP=$!; sleep 1
  TERRACRON_STREAM_WATCH=abcdefghijk TERRACRON_STREAM_WATCH_URL="http://127.0.0.1:$WPORT/c.jpg" TERRACRON_STREAM_WATCH_MAX=3 TERRACRON_STREAM_WATCH_EVERY=1 \
    TERRACRON_STREAM_KEY="$KEY" TERRACRON_STREAM_INGEST="rtmp://127.0.0.1:$PORT/live2" timeout 30 "$STREAM" > "$T/runw.log" 2>&1; rc=$?
  wait "$RP" 2>/dev/null
  CHECK="frozen on YouTube: the stream ends non-zero and says why"; check bash -c '[ "$1" = 1 ] && grep -Fq "frozen picture" "$2"' _ "$rc" "$T/runw.log"
  CHECK="frozen on YouTube: Xvfb, browser and ffmpeg are gone";  check_all gone "Xvfb :97" "$T/browser"
  # no listener: ffmpeg's own error message names the full URL; the script must hide the key in it
  TERRACRON_STREAM_KEY="$KEY" TERRACRON_STREAM_INGEST="rtmp://127.0.0.1:9/live2" TERRACRON_STREAM_DURATION=4 "$STREAM" > "$T/rune.log" 2>&1; rc=$?
  CHECK="rtmp refused: the stream ends non-zero (systemd restarts it)"; check test "$rc" != 0
  CHECK="rtmp refused: ffmpeg's error is in the log, key hidden"; check bash -c 'grep -Fq "***" "$1" && ! grep -Fq -- "$2" "$1"' _ "$T/rune.log" "$KEY"
  CHECK="rtmp refused: Xvfb and the browser are gone";           check_all gone "Xvfb :97" "$T/browser"
  CHECK="no key written to disk under the state directory";      check bash -c '! grep -rFq -- "$2" "$1" 2>/dev/null' _ "$T/home" "$KEY"
fi

kill "$WSRV" 2>/dev/null
if [ "$fail" = 0 ]; then echo "TEST_OK"; else echo "TEST_FAILED"; exit 1; fi
