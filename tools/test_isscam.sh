#!/usr/bin/env bash
# Self-test for deploy/isscam/terracron-isscam (run: bash tools/test_isscam.sh, about 50 s). The service runs for a few
# seconds per scenario with stub curl, yt-dlp and ffmpeg first on PATH (no network, no ssh); the stubs log every call.
# Checks: one frame per feed per interval, the stream address reused, retry after a failure, a hung ffmpeg killed,
# the picture never half written, and no process running between grabs.
set -u
here=$(cd "$(dirname "$0")" && pwd)
SVC=${ISSCAM_SCRIPT:-$here/../deploy/isscam/terracron-isscam}
W=$(mktemp -d "${TMPDIR:-/tmp}/isscam-test.XXXXXX"); trap 'rm -rf "$W"' EXIT
bad=0
check() { if [ "$2" = 1 ]; then echo "ok   $1"; else echo "FAIL $1 ($3)"; bad=$((bad + 1)); fi; }
mkdir -p "$W/bin"
cat > "$W/bin/curl" <<'S'
#!/bin/bash
echo "$(date +%s.%N) curl" >> "$STUB_LOG"
echo '{"layers":[{"id":"iss-cameras","streams":{"hd":{"embed":"https://www.youtube.com/embed/AAAAAAAAAAA"},"live":{"embed":"https://www.youtube.com/embed/BBBBBBBBBBB"}}}]}'
S
cat > "$W/bin/yt-dlp" <<'S'
#!/bin/bash
echo "$(date +%s.%N) yt-dlp ${*: -1}" >> "$STUB_LOG"
echo "http://stub.invalid/${*: -1}.m3u8"
S
cat > "$W/bin/ffmpeg" <<'S'
#!/bin/bash
out=${*: -1}; feed=$(basename "$out" | sed 's/^\.//; s/\..*//')
echo "$(date +%s.%N) ffmpeg $feed $*" >> "$STUB_LOG"
mode=$(cat "$STUB_MODE/$feed" 2>/dev/null || echo ok)
case $mode in
  ok)   printf '\xff\xd8JPEGBODY\xff\xd9' > "$out" ;;
  slow) printf '\xff\xd8JPEG' > "$out"; sleep 0.6; printf 'BODY\xff\xd9' >> "$out" ;;
  fail) exit 1 ;;
  cut)  printf '\xff\xd8JPEGBODY' > "$out" ;;          # exits 0 with an incomplete picture
  hang) exec sleep 100 ;;
esac
S
chmod +x "$W/bin/"*
export PATH="$W/bin:$PATH"

# run <scenario> <seconds> [modes: hd=<m> live=<m>] -> $W/<scenario>/{out,log,mode}
run() {
  local sc=$1 secs=$2; shift 2
  mkdir -p "$W/$sc/out" "$W/$sc/mode"; : > "$W/$sc/log"
  local kv; for kv in "$@"; do echo "${kv#*=}" > "$W/$sc/mode/${kv%%=*}"; done
  printf 'OLD' > "$W/$sc/out/hd.jpg"
  STUB_LOG="$W/$sc/log" STUB_MODE="$W/$sc/mode" TERRACRON_ISSCAM_DIR="$W/$sc/out" TERRACRON_ISSCAM_EVERY=3 \
  TERRACRON_ISSCAM_RETRY=1 TERRACRON_ISSCAM_TIMEOUT=2 setsid bash "$SVC" 2>"$W/$sc/err" &
  SVCPID=$!
}
stop() { kill -TERM -- "-$SVCPID" 2>/dev/null; wait "$SVCPID" 2>/dev/null; }
count() { grep -c "$2" "$W/$1/log"; }
isjpg() { [ "$(head -c2 "$1" | od -An -tx1 | tr -d ' \n')" = ffd8 ] && [ "$(tail -c2 "$1" | od -An -tx1 | tr -d ' \n')" = ffd9 ]; }

# 1 steady: a frame per interval, one frame per grab, address reused, nothing running between grabs
export STUB_LOG STUB_MODE
run steady 8; idle=""
sleep 1.8; idle=$(pgrep -f "$W/bin/(ffmpeg|yt-dlp|curl)" | wc -l)       # t=1.8 s: grabs (0.0 s) done, next at 3 s
sleep 6.2; stop
n=$(count steady "ffmpeg hd"); check "steady: hd grabbed 3 times in 8 s at 3 s" "$([ "$n" = 3 ] && echo 1)" "$n"
n=$(count steady "ffmpeg live"); check "steady: live grabbed 3 times" "$([ "$n" = 3 ] && echo 1)" "$n"
n=$(grep "ffmpeg" "$W/steady/log" | grep -vc -e '-frames:v 1 '); check "steady: every ffmpeg takes exactly one frame" "$([ "$n" = 0 ] && echo 1)" "$n"
n=$(count steady yt-dlp); check "steady: yt-dlp ran once per feed, not per grab" "$([ "$n" = 2 ] && echo 1)" "$n"
check "steady: no ffmpeg/yt-dlp/curl process between grabs" "$([ "$idle" = 0 ] && echo 1)" "$idle"
check "steady: hd.jpg and live.jpg are complete pictures" "$(isjpg "$W/steady/out/hd.jpg" && isjpg "$W/steady/out/live.jpg" && echo 1)" ""
check "steady: no temporary file left" "$([ -z "$(ls -A "$W/steady/out" | grep '^\.')" ] && echo 1)" "$(ls -A "$W/steady/out")"

# 2 failure: the old picture stays, retries come soon (1 s, then 2 s, then 3 s), the address is resolved again, live is unaffected
run fail 8 hd=fail; sleep 8; stop
check "fail: the old picture is kept" "$([ "$(cat "$W/fail/out/hd.jpg")" = OLD ] && echo 1)" ""
n=$(count fail "ffmpeg hd"); check "fail: retried 1 s, 2 s, 3 s after (4 tries in 8 s)" "$([ "$n" = 4 ] && echo 1)" "$n"
n=$(count fail "yt-dlp.*AAAAAAAAAAA"); check "fail: the address is resolved again after a failed grab" "$([ "$n" = 4 ] && echo 1)" "$n"
check "fail: the failure is logged" "$(grep -q 'hd: grab failed' "$W/fail/err" && echo 1)" ""
check "fail: live kept going" "$(isjpg "$W/fail/out/live.jpg" && echo 1)" ""

# 3 incomplete output (ffmpeg exits 0 with half a picture): never published
run cut 4 hd=cut; sleep 4; stop
check "cut: an incomplete picture is not published" "$([ "$(cat "$W/cut/out/hd.jpg")" = OLD ] && echo 1)" ""

# 4 hang: killed after the timeout (2 s), then retried; no stray process
run hang 9 hd=hang; sleep 9; stop
n=$(count hang "ffmpeg hd"); check "hang: a hung ffmpeg is killed and the grab retried (>=3 starts)" "$([ "$n" -ge 3 ] && echo 1)" "$n"
check "hang: the old picture is kept" "$([ "$(cat "$W/hang/out/hd.jpg")" = OLD ] && echo 1)" ""
sleep 0.3; check "hang: no stub left running" "$([ "$(pgrep -f "$W/bin" | wc -l)" = 0 ] && echo 1)" "$(pgrep -fa "$W/bin")"

# 5 atomic: a reader polling during slow writes only ever sees a complete picture
run atomic 7 hd=slow live=slow
seen=0; badread=0; end=$((SECONDS + 7))
while [ $SECONDS -lt $end ]; do
  if [ -s "$W/atomic/out/hd.jpg" ] && [ "$(cat "$W/atomic/out/hd.jpg")" != OLD ]; then
    seen=$((seen + 1)); isjpg "$W/atomic/out/hd.jpg" || badread=$((badread + 1))
  fi
  sleep 0.02
done; stop
check "atomic: the picture was read while grabs ran (reads: $seen)" "$([ "$seen" -gt 50 ] && echo 1)" "$seen"
check "atomic: every read was a complete picture" "$([ "$badread" = 0 ] && echo 1)" "$badread"

# 6 default interval
check "default interval is 60 s" "$(grep -q 'EVERY:-60}' "$SVC" && echo 1)" ""
[ "$bad" = 0 ] && echo "ALL OK" || { echo "$bad FAILED"; exit 1; }
