#!/usr/bin/env bash
# TerraCron installer: any combination of the four parts, on one machine or spread out.
#
#   --engine   layer engine + live bus: fetches public data, renders the layers,
#              and serves them over HTTP (/layers, /live, /api)
#   --web      the map app: map, settings page, base-map pictures (over HTTP)
#   --kiosk    this machine's screen shows the map full screen (cage + Chromium;
#              turns the machine into a dedicated display)
#   --stream   this machine renders one display page in a browser (Xvfb + Chromium) and sends it
#              to YouTube as a live video stream (ffmpeg, RTMPS), 24/7. Needs a stream key
#              in /etc/terracron/stream.env afterwards; a public stream is a public instance (NOTICE.md)
#   --all      engine, web and kiosk: one self-contained machine, nothing else needed
#              (--stream is never part of --all)
#
# Where the other parts live, when they are not on this machine:
#   --engine-url URL   (--web without --engine) the engine machine, http://host[:port]
#   --server URL       (--kiosk or --stream without --web) the map server the screen / stream opens
# Options:
#   --display NAME     kiosk's display name (its own settings; default: kiosk)
#   --port N           HTTP port for the web / engine endpoints (default: 80)
#   --stream-display NAME       the stream's display name (its own settings; default: stream)
#   --stream-resolution 1080|4k 1920x1080 (default, 6 Mbit/s) or 3840x2160 (20 Mbit/s)
#   --stream-encoder auto|x264|nvenc   auto (default) tries the GPU encoder, else x264
#   --stream-cpu-quota PCT      CPU the stream may use, e.g. 600% (default), 400%, or none
#   --pin-archive YYYY/MM/DD   Arch: pin every package to that Arch Linux Archive date
#   --write-allow CIDR network allowed to change settings, site and presets (repeatable).
#                      Built in: this machine and the private ranges 10/8, 172.16/12, 192.168/16.
#   --trust-proxy ADDR (engine box, two-box layout) the web box in front of this engine: its
#                      client address is believed (repeatable; give the same --write-allow on both).
#
# Works on Arch Linux, Debian 12+, Ubuntu 24.04+ and Raspberry Pi OS (64-bit), x86-64 or ARM64.
# Run as root from an unpacked release (deploy/make-release.sh builds one):
#   sudo ./deploy/install.sh --all
# Re-running updates what is installed; parts named on a later run are added to
# the ones already here (/etc/terracron/install.conf remembers them).
set -euo pipefail

usage() { sed -n '2,35p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
die() { echo "install.sh: $*" >&2; exit 1; }

# ---- nginx helpers (functions so deploy/test-install-nginx.sh can run them on temp files)
# Who may change settings, site and presets: this machine and the private networks, plus
# anything given with --write-allow. Reading stays open to every client.
WRITE_ALLOW_BUILTIN="127.0.0.0/8 ::1 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 fc00::/7 fe80::/10"
write_acl() {   # $1 = indent; prints the allow/deny lines of a limit_except block
  local a
  for a in $WRITE_ALLOW_BUILTIN $EXTRA_ALLOW; do echo "$1allow $a;"; done
  echo "${1}deny all;"
}

# The client address the engine is told (X-TerraCron-Client): with a write token set, it decides who
# reads the full site document (home, callsign) and who the reduced one (SECURITY.md). nginx always
# sets it, so a value the client sent never reaches the engine. A box the client reaches directly sends
# its own $remote_addr. An engine box behind a web box (--trust-proxy ADDR) keeps the value only when
# the request comes from that address; from anyone else it again sends $remote_addr.
TRUST_PROXY=""
client_map() {   # http-level geo/map, only on a box that trusts a web box in front of it
  [ -n "$TRUST_PROXY" ] || return 0
  local a
  echo 'geo $terracron_via_proxy {'
  echo '    default 0;'
  for a in $TRUST_PROXY; do echo "    $a 1;"; done
  echo '}'
  echo 'map "$terracron_via_proxy:$http_x_terracron_client" $terracron_client {'
  echo '    default $remote_addr;'
  echo '    "~^1:(?<terracron_fwd>[0-9A-Fa-f:.]+)$" $terracron_fwd;'
  echo '}'
}
client_header() {   # $1 = indent
  echo "${1}proxy_set_header X-TerraCron-Client $([ -n "$TRUST_PROXY" ] && echo '$terracron_client' || echo '$remote_addr');"
}
# The engine's copy of the write allow-list (systemd drop-in): the same networks nginx lets write.
engine_env_dropin() {
  echo "[Service]"
  echo "# Written by TerraCron deploy/install.sh: the networks nginx lets change settings (built in + --write-allow)."
  echo "# With TERRACRON_WRITE_TOKEN set, a client outside them reads the reduced site document (SECURITY.md)."
  echo "Environment=\"TERRACRON_WRITE_ALLOW=$WRITE_ALLOW_BUILTIN${EXTRA_ALLOW:+ $EXTRA_ALLOW}\""
}

# The owner's engine settings (write token, contact): /etc/terracron/engine.env, read by systemd
# (EnvironmentFile= in the unit). Created once from this template and then never overwritten,
# truncated or re-moded by any install or upgrade (the unit file itself is replaced every time, so
# it must never hold the token). root:terracron 0640: systemd (root) reads it before starting the
# service; other local users cannot (Environment= in a unit is visible to all of them via systemctl show).
engine_env_template() {
  cat <<'EOF'
# TerraCron engine settings, read by systemd (EnvironmentFile= in terracron-engine.service).
# The installer created this file once and never changes it again. Edit it here, then:
#   sudo systemctl restart terracron-engine
# Readable only by root and the terracron group (0640): keep the write token here, not in the unit.
#
# Write token: every settings change must then carry it (SECURITY.md). At least 16 characters,
# only A-Z a-z 0-9 . _ ~ + / = - (no quotes or spaces), for example the output of: openssl rand -hex 24
#TERRACRON_WRITE_TOKEN=
# The previous token, only while browsers still hold it (rotation); remove it afterwards.
#TERRACRON_WRITE_TOKEN_OLD=
# A contact (an e-mail address or a URL) for the User-Agent that some data sources ask for.
#TERRACRON_CONTACT=
EOF
}
engine_env_file() {   # $1 = root prefix ("" on a real install); ENV_OWNER="" skips the chown (tests)
  local d="$1/etc/terracron" f="$1/etc/terracron/engine.env" tmp
  if [ -e "$f" ] || [ -L "$f" ]; then return 0; fi
  install -d -m 755 "$d"
  tmp="$(mktemp "$d/.engine.env.XXXXXX")"
  engine_env_template > "$tmp"
  chmod 0640 "$tmp"
  if [ -n "${ENV_OWNER-root:terracron}" ]; then chown "${ENV_OWNER-root:terracron}" "$tmp"; fi
  ln "$tmp" "$f" 2>/dev/null || true   # a hard link never replaces: if the file appeared meanwhile, it stays
  rm -f "$tmp"
}

# Security headers on every response (`always`: the API's 403 and error pages too). The policy
# fits what web/ loads (tools/test_wave2_g.py csp proves it): scripts, styles, fonts, images and
# fetch/EventSource are same-origin files; 'unsafe-inline' styles only, because control.html and
# status.html carry a <style> block (no page has an inline script); data: images for the QR
# library's image output; frame-src is the ISS video embed the engine publishes.
# Keep deploy/nginx.conf's copy identical.
CSP="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-src https://www.youtube.com; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
# nginx drops the server's add_header lines in a location that has its own, so each such
# location repeats them. The map page sends cross-origin frames its origin as referrer (the
# browser default): the ISS video player refuses an embed that sends none (error 153).
sec_headers() {   # $1 = indent, $2 = Referrer-Policy (default no-referrer)
  echo "${1}add_header X-Content-Type-Options \"nosniff\" always;"
  echo "${1}add_header X-Frame-Options \"SAMEORIGIN\" always;"
  echo "${1}add_header Referrer-Policy \"${2:-no-referrer}\" always;"
  echo "${1}add_header Content-Security-Policy \"$CSP\" always;"
}

# The whole TerraCron site as ONE server block: it goes in /etc/nginx/conf.d/terracron.conf and
# leaves the machine's own nginx.conf (and every other site) alone.
nginx_server_block() {
  cat <<EOF
# Written by TerraCron deploy/install.sh (engine=$ENGINE web=$WEB); re-run the installer to change it.
$(client_map)
server {
    listen $PORT default_server;
    server_name _;
    root /srv/terracron/www;
    index index.html;
    types_hash_max_size 4096;
    gzip on;
    gzip_types text/css application/javascript application/json image/svg+xml;
$(sec_headers "    ")
EOF
  if [ "$ENGINE" = 1 ]; then
    cat <<EOF
    location = /layers/manifest.json {
        add_header Cache-Control "no-cache";
$(sec_headers "        ")
    }
    location /layers/ {
        add_header Cache-Control "public, max-age=31536000, immutable";
$(sec_headers "        ")
    }
EOF
  else
    cat <<EOF
    # the engine runs on $ENGINE_URL
    location /layers/ {
        proxy_pass $UP;
        proxy_ssl_server_name on;
$(client_header "        ")
    }
EOF
  fi
  cat <<EOF
    # live bus: Server-Sent Events + settings API
    location /live/ {
        proxy_pass $UP;
        proxy_ssl_server_name on;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
$(client_header "        ")
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 1h;
    }
    location /api/ {
        proxy_pass $UP;
        proxy_ssl_server_name on;
$(client_header "        ")
        client_max_body_size 64k;
        # anyone may read; only the local network may change settings, site and presets
        limit_except GET {
$(write_acl "            ")
        }
    }
EOF
  if [ "$WEB" = 1 ]; then
    cat <<EOF
    location = /index.html {
        add_header Cache-Control "no-cache";
$(sec_headers "        " strict-origin-when-cross-origin)
    }
    location /assets/ {
        add_header Cache-Control "public, max-age=86400";
$(sec_headers "        ")
    }
    location / { try_files \$uri \$uri/ /index.html; }
EOF
  else
    cat <<'EOF'
    location = / { default_type text/plain; return 200 "TerraCron engine. The map is served by a TerraCron web server; this machine serves /layers, /live and /api."; }
EOF
  fi
  echo "}"
}

# Debian and Ubuntu ship a default site that claims port 80 as default_server. It is switched off only
# while it is still the packaged file, byte for byte: its checksum is the one dpkg recorded for that
# conffile. (The "Welcome to nginx" text is in the web page it serves, not in this file.)
stock_default_site() {   # $1 = the enabled site file; true = dpkg owns /etc/nginx/sites-available/default and it is unmodified
  local dq="${DPKG_QUERY:-dpkg-query}" want have
  command -v "$dq" >/dev/null 2>&1 || return 1
  want="$("$dq" -W -f='${Conffiles}\n' 2>/dev/null | awk '$1 == "/etc/nginx/sites-available/default" { print $2; exit }')"
  have="$(md5sum "$1" 2>/dev/null | cut -d' ' -f1)"
  [ -n "$want" ] && [ "$want" = "$have" ]
}

CONFD_INCLUDE_RE='^[[:space:]]*include[[:space:]]+(/etc/nginx/)?conf\.d/\*\.conf;'
# nginx.conf with no conf.d include (Arch's stock file): add the one line right after
# "http {". Nothing else in the file changes. Returns 1 when that cannot be done safely.
ensure_confd_include() {   # $1 = nginx.conf
  grep -Eq "$CONFD_INCLUDE_RE" "$1" && return 0
  grep -Eq '^[[:space:]]*http[[:space:]]*\{[[:space:]]*$' "$1" || return 1
  sed -i -E '0,/^[[:space:]]*http[[:space:]]*\{[[:space:]]*$/s//&\n    include \/etc\/nginx\/conf.d\/*.conf;   # TerraCron: the map is conf.d\/terracron.conf/' "$1"
  grep -Eq "$CONFD_INCLUDE_RE" "$1"
}

# Our own earlier whole-file nginx.conf, when there is no backup of the admin's to restore
nginx_main_minimal() {
  cat <<'EOF'
# Written by TerraCron deploy/install.sh; the map is in conf.d/terracron.conf.
worker_processes auto;
events { worker_connections 1024; }
http {
    include       mime.types;
    default_type  application/octet-stream;
    sendfile on;
    include /etc/nginx/conf.d/*.conf;
}
EOF
}

# ---- preflight helpers: checks that run before anything is changed. Each takes its input as an
# argument (or an overridable command), so deploy/test-install-nginx.sh runs them on made-up values.
# Package-manager family from os-release: arch | debian (Debian, Ubuntu, Raspberry Pi OS) | unknown.
os_family() {   # $1 = os-release file (default /etc/os-release)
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
os_name() { sed -n 's/^PRETTY_NAME=//p' "${1:-/etc/os-release}" 2>/dev/null | tr -d '"' | head -1; }
# The engine's numeric libraries ship as binary wheels for 64-bit x86 and 64-bit ARM only.
machine_64bit() { case "$1" in x86_64|amd64|aarch64|arm64) return 0 ;; *) return 1 ;; esac; }
# Python 3.11 or newer, from a version string like "3.11.2-1+b1" or "3.13.5".
python_new_enough() {   # $1 = version string
  local maj min
  maj="${1%%.*}"; min="${1#*.}"; min="${min%%[!0-9]*}"
  [[ $maj =~ ^[0-9]+$ ]] && [[ $min =~ ^[0-9]+$ ]] || return 1
  [ "$maj" -gt 3 ] || { [ "$maj" = 3 ] && [ "$min" -ge 11 ]; }
}
# Free megabytes on the file system that will hold $1 (the nearest directory that exists).
free_mb() {
  local d="$1"
  while [ ! -d "$d" ] && [ "$d" != / ]; do d="$(dirname "$d")"; done
  df -Pm "$d" 2>/dev/null | awk 'NR==2 {print $4}'
}
space_ok() { [[ ${1:-} =~ ^[0-9]+$ ]] && [ "$1" -ge "$2" ]; }   # $1 = free MB, $2 = needed MB
# Names of the programs listening on TCP port $1, one per line (empty = free). SS can point a
# test at a stub; a machine without ss gives nothing (the check is then skipped).
port_holders() {
  local ss="${SS:-ss}"
  command -v "$ss" >/dev/null 2>&1 || return 0
  "$ss" -H -ltnp "sport = :$1" 2>/dev/null | grep -o 'users:(("[^"]*"' | sed 's/.*(("//; s/"$//' | sort -u
}
# true when something other than the program named $2 holds port $1
port_taken_by_other() {   # $1 = port, $2 = the program that may hold it
  local h
  h="$(port_holders "$1" | grep -vx -- "$2" || true)"
  [ -n "$h" ] && { echo "$h" | paste -sd, -; return 0; }
  return 1
}

# ---- stream role helpers (functions so deploy/stream/test-stream.sh can run them on temp files)
# The owner's stream settings and the stream KEY: /etc/terracron/stream.env, read by systemd
# (EnvironmentFile= in terracron-stream.service). Created once from this template, with an EMPTY key, and
# then never overwritten, truncated or re-moded by any install or upgrade. root:root 0600: systemd (root)
# reads it before the service starts as its own user; no other local user can read the key from it.
# The installer never writes, prints or logs a key.
stream_env_template() {
  cat <<'EOF'
# TerraCron live stream settings, read by systemd (EnvironmentFile= in terracron-stream.service).
# The installer created this file once and never changes it again. Edit it here, then:
#   sudo systemctl restart terracron-stream
# Root only (0600): this file holds your YouTube stream key. Never paste the key anywhere else.
#
# The stream key (YouTube Studio > Go live > Stream > Stream key). Empty = the stream does not start.
# Only letters, digits, - . _ ; no quotes or spaces.
TERRACRON_STREAM_KEY=
# Everything below is optional and overrides what the installer set (--stream-... options).
#TERRACRON_STREAM_BITRATE=6000k
#TERRACRON_STREAM_INGEST=rtmps://a.rtmps.youtube.com/live2
#TERRACRON_STREAM_RESOLUTION=1080
#TERRACRON_STREAM_ENCODER=auto
# Restart when YouTube shows viewers a frozen picture: the live video's id, the part after watch?v= in its address
#TERRACRON_STREAM_WATCH=
# Test without a key: record to a file instead of sending (also: sudo -u terracron-stream ... see docs/INSTALL.md)
#TERRACRON_STREAM_OUTPUT=/var/lib/terracron-stream/test.mp4
EOF
}
stream_env_file() {   # $1 = root prefix ("" on a real install); ENV_OWNER="" skips the chown (tests)
  local d="$1/etc/terracron" f="$1/etc/terracron/stream.env" tmp
  if [ -e "$f" ] || [ -L "$f" ]; then return 0; fi
  install -d -m 755 "$d"
  tmp="$(mktemp "$d/.stream.env.XXXXXX")"
  chmod 0600 "$tmp"
  stream_env_template > "$tmp"
  if [ -n "${ENV_OWNER-root:root}" ]; then chown "${ENV_OWNER-root:root}" "$tmp"; fi
  ln "$tmp" "$f" 2>/dev/null || true   # a hard link never replaces: if the file appeared meanwhile, it stays
  rm -f "$tmp"
}
# The installer's own settings for the stream unit (rewritten every run; the owner's stream.env overrides them).
stream_dropin() {   # uses SERVER STREAM_DISPLAY STREAM_RES STREAM_ENC STREAM_CPU
  echo "[Service]"
  echo "# Written by TerraCron deploy/install.sh. Your own settings go in /etc/terracron/stream.env, which overrides these."
  echo "Environment=\"TERRACRON_STREAM_SERVER=$SERVER\" \"TERRACRON_STREAM_DISPLAY=$STREAM_DISPLAY\" \"TERRACRON_STREAM_RESOLUTION=$STREAM_RES\" \"TERRACRON_STREAM_ENCODER=$STREAM_ENC\""
  case "$STREAM_CPU" in
    none) echo "CPUQuota=" ;;
    "") ;;
    *) echo "CPUQuota=$STREAM_CPU" ;;
  esac
}
# The Chromium package apt can install ("chromium" on Debian, "chromium-browser" on older Ubuntu).
stream_apt_browser() {
  local c="${APT_CACHE:-apt-cache}" p cand
  for p in chromium chromium-browser; do
    cand="$("$c" policy "$p" 2>/dev/null | sed -n 's/^ *Candidate: *//p' | head -1)"
    [ -n "$cand" ] && [ "$cand" != "(none)" ] && { echo "$p"; return 0; }
  done
  return 1
}
# true when the stream key line in an env file has a value (the value is never shown)
stream_key_set() { [ -r "$1" ] && grep -Eq '^TERRACRON_STREAM_KEY=[^[:space:]#]+' "$1"; }

SRC="$(cd "$(dirname "$0")/.." && pwd)"
ENGINE=0 WEB=0 KIOSK=0 STREAM=0 ENGINE_URL="" SERVER="" NAME="" PORT="" PIN="" EXTRA_ALLOW="" TRUST_PROXY=""
STREAM_DISPLAY="" STREAM_RES="" STREAM_ENC="" STREAM_CPU=""
CONF=/etc/terracron/install.conf
# earlier runs: keep their parts and settings unless this run changes them
if [ -f "$CONF" ]; then
  while IFS='=' read -r k v; do
    case "$k" in
      engine) ENGINE=$v ;; web) WEB=$v ;; kiosk) KIOSK=$v ;; engine_url) ENGINE_URL=$v ;;
      server) SERVER=$v ;; display) NAME=$v ;; port) PORT=$v ;; write_allow) EXTRA_ALLOW=$v ;; trust_proxy) TRUST_PROXY=$v ;;
      stream) STREAM=$v ;; stream_display) STREAM_DISPLAY=$v ;; stream_resolution) STREAM_RES=$v ;;
      stream_encoder) STREAM_ENC=$v ;; stream_cpu) STREAM_CPU=$v ;;
    esac
  done < "$CONF"
fi
ASKED=0
while [ $# -gt 0 ]; do
  case "$1" in
    --engine) ENGINE=1; ASKED=1 ;;
    --web) WEB=1; ASKED=1 ;;
    --kiosk) KIOSK=1; ASKED=1 ;;
    --stream) STREAM=1; ASKED=1 ;;
    --all) ENGINE=1 WEB=1 KIOSK=1; ASKED=1 ;;
    --engine-url) ENGINE_URL="${2:?}"; shift ;;
    --server) SERVER="${2:?}"; shift ;;
    --display) NAME="${2:?}"; shift ;;
    --port) PORT="${2:?}"; shift ;;
    --stream-display) STREAM_DISPLAY="${2:?}"; shift ;;
    --stream-resolution) STREAM_RES="${2:?}"; shift ;;
    --stream-encoder) STREAM_ENC="${2:?}"; shift ;;
    --stream-cpu-quota) STREAM_CPU="${2:?}"; shift ;;
    --pin-archive) PIN="${2:?}"; shift ;;
    --write-allow) [[ ${2:?} =~ ^[0-9A-Fa-f:.]+(/[0-9]{1,3})?$ ]] || die "--write-allow: an address or CIDR like 192.0.2.0/24"
                   case " $EXTRA_ALLOW " in *" $2 "*) ;; *) EXTRA_ALLOW="${EXTRA_ALLOW:+$EXTRA_ALLOW }$2" ;; esac; shift ;;
    --trust-proxy) [[ ${2:?} =~ ^[0-9A-Fa-f:.]+(/[0-9]{1,3})?$ ]] || die "--trust-proxy: the web box's address (or CIDR) like 192.0.2.10"
                   case " $TRUST_PROXY " in *" $2 "*) ;; *) TRUST_PROXY="${TRUST_PROXY:+$TRUST_PROXY }$2" ;; esac; shift ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage 1 ;;
  esac
  shift
done
[ "$ASKED" = 1 ] || [ -f "$CONF" ] || usage 1
NAME="${NAME:-kiosk}" PORT="${PORT:-80}"
STREAM_DISPLAY="${STREAM_DISPLAY:-stream}" STREAM_RES="${STREAM_RES:-1080}" STREAM_ENC="${STREAM_ENC:-auto}" STREAM_CPU="${STREAM_CPU:-600%}"
ENGINE_URL="${ENGINE_URL%/}" SERVER="${SERVER%/}"

# ---- checks before touching anything
[ "$(id -u)" = 0 ] || die "run as root: put sudo in front of the command"
URL_RE='^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$'
[[ $PORT =~ ^[0-9]{1,5}$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "--port: 1-65535"
[[ $NAME =~ ^[a-z0-9-]{1,32}$ ]] || die "--display: 1-32 of a-z 0-9 -"
[ -z "$PIN" ] || [[ $PIN =~ ^20[0-9]{2}/[01][0-9]/[0-3][0-9]$ ]] || die "--pin-archive: YYYY/MM/DD"
if [ "$WEB" = 1 ] && [ "$ENGINE" = 0 ]; then
  [[ $ENGINE_URL =~ $URL_RE ]] || die "--web without --engine needs --engine-url http://engine-host[:port]"
fi
if [ "$KIOSK" = 1 ] && [ "$WEB" = 0 ]; then
  [[ $SERVER =~ $URL_RE ]] || die "--kiosk without --web needs --server http://map-server[:port]"
fi
if [ "$STREAM" = 1 ]; then
  [[ $STREAM_DISPLAY =~ ^[a-z0-9-]{1,32}$ ]] || die "--stream-display: 1-32 of a-z 0-9 -"
  case "$STREAM_RES" in 1080|4k) ;; *) die "--stream-resolution: 1080 or 4k" ;; esac
  case "$STREAM_ENC" in auto|x264|nvenc) ;; *) die "--stream-encoder: auto, x264 or nvenc" ;; esac
  [[ $STREAM_CPU =~ ^([0-9]{2,5}%|none)$ ]] || die "--stream-cpu-quota: a percentage like 600% (six cores' worth) or none"
  [ "$WEB" = 1 ] || [[ $SERVER =~ $URL_RE ]] || die "--stream without --web needs --server http://map-server[:port]"
fi
[ "$WEB" = 0 ] || [ -f "$SRC/www/index.html" ] || die "no www/ next to deploy/: run from an unpacked release (deploy/make-release.sh)"
[ "$ENGINE" = 0 ] || [ -f "$SRC/engine/terracron_engine/__main__.py" ] || die "no engine/ next to deploy/"
FAM="$(os_family)"; OSNAME="$(os_name)"; MACHINE="$(uname -m)"
case "$FAM" in
  arch) command -v pacman >/dev/null || die "this looks like Arch Linux but pacman is missing"; PM=pacman ;;
  debian) command -v apt-get >/dev/null || die "this looks like Debian/Ubuntu but apt-get is missing"; PM=apt ;;
  *) if command -v pacman >/dev/null; then PM=pacman; elif command -v apt-get >/dev/null; then PM=apt
     else die "unsupported system (${OSNAME:-unknown}): TerraCron installs on Arch Linux, Debian 12+, Ubuntu 24.04+ and Raspberry Pi OS (64-bit). On anything else, use the Docker image (docs/INSTALL.md)."; fi ;;
esac
[ -d /run/systemd/system ] || die "this system is not running systemd (a container, WSL1 or chroot?). The installer sets up systemd services; inside a container use the Docker image instead (docs/INSTALL.md)."
if [ "$ENGINE" = 1 ] || [ "$KIOSK" = 1 ] || [ "$STREAM" = 1 ]; then
  machine_64bit "$MACHINE" || die "this is a $MACHINE (32-bit) system. The engine, the kiosk and the stream need 64-bit: x86-64 or ARM64. On a Raspberry Pi (3, 4, 5, Zero 2 W) flash 'Raspberry Pi OS Lite (64-bit)' and run this again."
fi
if [ "$ENGINE" = 1 ] && [ "$PM" = apt ]; then
  PYV="$(apt-cache policy python3 2>/dev/null | sed -n 's/^ *Candidate: *//p' | head -1)"
  if [ -n "$PYV" ] && [ "$PYV" != "(none)" ]; then
    python_new_enough "$PYV" || die "this system's Python is $PYV; the engine needs Python 3.11 or newer (Debian 12+, Ubuntu 24.04+, Raspberry Pi OS Bookworm or newer). Upgrade the system, or run the engine with the Docker image (docs/INSTALL.md)."
  fi
fi
# disk space: the engine's Python libraries and layer cache, the base-map pictures, the browser
NEED_OPT=0 NEED_SRV=0 NEED_ROOT=0
[ "$ENGINE" = 1 ] && NEED_OPT=1200 && NEED_SRV=600
[ "$WEB" = 1 ] && NEED_SRV=$((NEED_SRV + 400))
[ "$KIOSK" = 1 ] && NEED_ROOT=1500
[ "$STREAM" = 1 ] && NEED_ROOT=$((NEED_ROOT + 1500))
for pair in "/opt/terracron:$NEED_OPT:the engine and its Python libraries" "/srv/terracron:$NEED_SRV:the map and its layers" "/usr:$NEED_ROOT:the browser"; do
  IFS=: read -r dir need what <<< "$pair"
  [ "$need" -gt 0 ] || continue
  have="$(free_mb "$dir")"
  space_ok "$have" "$need" || die "not enough disk space for $what: ${have:-?} MB free where $dir lives, about $need MB needed. Free some space (or use a larger disk / SD card) and run again."
done
# ports: someone else's web server on our port is the most common first-install failure
if [ "$ENGINE" = 1 ] || [ "$WEB" = 1 ]; then
  if other="$(port_taken_by_other "$PORT" nginx)"; then
    die "port $PORT is already used by: $other. Stop that program (for example: sudo systemctl disable --now apache2), or give TerraCron another port: --port $([ "$PORT" = 8080 ] && echo 8081 || echo 8080)"
  fi
fi
if [ "$ENGINE" = 1 ] && ! systemctl is-active -q terracron-engine.service 2>/dev/null; then
  if other="$(port_taken_by_other 8417 __none__)"; then
    die "port 8417 (the engine's internal live bus, on this machine only) is already used by: $other. Stop that program and run again."
  fi
fi
if [ "$ENGINE" = 1 ]; then
  MEM_MB="$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo 2>/dev/null)"
  [ -z "$MEM_MB" ] || [ "$MEM_MB" -ge 1800 ] || echo "WARNING: this machine has ${MEM_MB} MB of memory; the engine wants about 3 GB. It will run, but heavy layers may be slow or restart. Consider running the engine on a bigger machine (--web --engine-url here)."
fi
[ -z "$PIN" ] || [ "$PM" = pacman ] || echo "note: --pin-archive only applies to Arch Linux; ignored on this system"
HOSTURL="http://127.0.0.1$([ "$PORT" = 80 ] || echo ":$PORT")"
echo "TerraCron install: engine=$ENGINE web=$WEB kiosk=$KIOSK stream=$STREAM port=$PORT on ${OSNAME:-$FAM} $MACHINE ($PM)"

# ---- packages
PKGS=()
[ "$ENGINE" = 1 ] && PKGS+=(curl) && { [ "$PM" = pacman ] && PKGS+=(python) || PKGS+=(python3 python3-venv ca-certificates); }
{ [ "$ENGINE" = 1 ] || [ "$WEB" = 1 ]; } && PKGS+=(nginx rsync curl)
if [ "$STREAM" = 1 ]; then
  PKGS+=(curl ffmpeg)
  if [ "$PM" = pacman ]; then PKGS+=(xorg-server-xvfb chromium noto-fonts ttf-dejavu mesa)
  else
    STREAM_BROWSER_PKG="$(stream_apt_browser)" || die "apt has neither 'chromium' nor 'chromium-browser' to install. On Ubuntu enable the 'universe' component; on Debian check /etc/apt/sources.list has the main archive."
    PKGS+=(xvfb "$STREAM_BROWSER_PKG" fonts-noto-core fonts-dejavu-core libgl1-mesa-dri ca-certificates)
  fi
fi
if [ "${#PKGS[@]}" -gt 0 ]; then
  if [ "$PM" = pacman ]; then
    pacman-key --init >/dev/null 2>&1 || true
    pacman-key --populate archlinux >/dev/null 2>&1 || true
    # pacman 7's download sandbox needs Landlock, which an unprivileged container lacks.
    # Switch off only that part (the filesystem sandbox); keep the unprivileged
    # DownloadUser and the syscall filter.
    if systemd-detect-virt -q --container && grep -q '^DownloadUser' /etc/pacman.conf; then
      sed -i -E 's/^#[[:space:]]*(DisableSandboxFilesystem)/\1/' /etc/pacman.conf
    fi
    if [ -n "$PIN" ]; then
      echo "Server = https://archive.archlinux.org/repos/${PIN}/\$repo/os/\$arch" > /etc/pacman.d/mirrorlist
      pacman -Syyuu --noconfirm
    fi
    pacman -Syu --noconfirm --needed "${PKGS[@]}" || die "pacman could not install: ${PKGS[*]}. Check the internet connection and run 'pacman -Syu' by hand to see why."
  else
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q || die "apt-get update failed: check this machine's internet connection and its apt sources, then run again"
    apt-get install -y -q --no-install-recommends "${PKGS[@]}" || die "apt could not install: ${PKGS[*]}. Run 'sudo apt-get install ${PKGS[*]}' by hand to see why."
  fi
fi

# ---- engine
if [ "$ENGINE" = 1 ]; then
  echo "== engine"
  id terracron >/dev/null 2>&1 || useradd --system --home-dir /var/lib/terracron --shell "$(command -v nologin || echo /bin/false)" terracron
  install -d -o terracron -g terracron -m 755 /var/lib/terracron /var/lib/terracron/cache /var/lib/terracron/state
  install -d -m 755 /srv/terracron/www /opt/terracron
  install -d -o terracron -g terracron -m 755 /srv/terracron/www/layers
  rm -rf /opt/terracron/engine.new
  cp -a "$SRC/engine" /opt/terracron/engine.new
  find /opt/terracron/engine.new -name __pycache__ -prune -exec rm -rf {} +
  chmod -R u=rwX,go=rX /opt/terracron/engine.new
  # requirements first, from the staged copy; then swap by rename, so an engine that is
  # already running (a re-run) never sees new code before its libraries are in place
  # a venv left half-made by an interrupted run has no pip: start it again
  [ -x /opt/terracron/venv/bin/python ] && [ -x /opt/terracron/venv/bin/pip ] || { rm -rf /opt/terracron/venv; python3 -m venv /opt/terracron/venv \
    || die "could not create the Python environment in /opt/terracron/venv (on Debian/Ubuntu the package python3-venv provides it)"; }
  /opt/terracron/venv/bin/pip install -q --disable-pip-version-check --only-binary=:all: -r /opt/terracron/engine.new/requirements.txt \
    || { rm -rf /opt/terracron/engine.new
         die "could not install the engine's Python libraries. They are downloaded as ready-built packages for $(/opt/terracron/venv/bin/python -V 2>&1) on $MACHINE: check the internet connection; if a package has no build for this Python version, use the Docker image (docs/INSTALL.md). The running engine, if any, was left as it was."; }
  rm -rf /opt/terracron/engine.old
  [ ! -d /opt/terracron/engine ] || mv /opt/terracron/engine /opt/terracron/engine.old
  mv /opt/terracron/engine.new /opt/terracron/engine
  rm -rf /opt/terracron/engine.old
  install -m 644 "$SRC/deploy/terracron-engine.service" /etc/systemd/system/terracron-engine.service
  engine_env_file ""                   # the owner's token file: created on the first install only
  install -d -m 755 /etc/systemd/system/terracron-engine.service.d
  engine_env_dropin > /etc/systemd/system/terracron-engine.service.d/write-allow.conf
  chmod 644 /etc/systemd/system/terracron-engine.service.d/write-allow.conf
  systemctl daemon-reload
  systemctl enable terracron-engine.service >/dev/null 2>&1
  systemctl restart terracron-engine.service
fi

# ---- web app
if [ "$WEB" = 1 ]; then
  echo "== web"
  install -d -m 755 /srv/terracron/www
  # layers/ belongs to the engine and isscam/ to the ISS stills service (deploy/isscam): never delete or overwrite them
  rsync -rt --delete --exclude /layers/ --exclude /isscam/ --chmod=D755,F644 "$SRC/www/" /srv/terracron/www/
fi

# ---- HTTP (nginx): the map, and the engine's endpoints (served here or proxied to the engine machine)
if [ "$ENGINE" = 1 ] || [ "$WEB" = 1 ]; then
  echo "== nginx"
  if [ "$ENGINE" = 1 ]; then UP="http://127.0.0.1:8417"; else UP="$ENGINE_URL"; fi
  MAIN=/etc/nginx/nginx.conf SITE=/etc/nginx/conf.d/terracron.conf DEF=/etc/nginx/sites-enabled/default
  install -d -m 755 /etc/nginx/conf.d
  MAIN_BAK="$(mktemp)" SITE_BAK="$(mktemp)" SITE_HAD=0 RELINK=""
  [ -f "$MAIN" ] && cp -p "$MAIN" "$MAIN_BAK"
  [ -f "$SITE" ] && { cp -p "$SITE" "$SITE_BAK"; SITE_HAD=1; }
  # An earlier installer replaced the whole nginx.conf: give the admin's file back (or, with
  # no backup, keep only our own minimal one that includes conf.d).
  if grep -q 'TerraCron deploy/install.sh' "$MAIN" 2>/dev/null; then
    if [ -f "$MAIN.before-terracron" ]; then
      cp -p "$MAIN.before-terracron" "$MAIN"; echo "   restored your nginx.conf from $MAIN.before-terracron"
    else
      nginx_main_minimal > "$MAIN"
    fi
  fi
  if [ ! -f "$MAIN" ]; then
    nginx_main_minimal > "$MAIN"
  elif ! grep -Eq "$CONFD_INCLUDE_RE" "$MAIN"; then
    # the machine's own nginx.conf keeps everything it has; one include line is added
    [ -f "$MAIN.before-terracron" ] || { cp -p "$MAIN" "$MAIN.before-terracron"; echo "   previous nginx.conf kept as $MAIN.before-terracron"; }
    ensure_confd_include "$MAIN" || { [ -s "$MAIN_BAK" ] && cp -p "$MAIN_BAK" "$MAIN"
      die "cannot add 'include /etc/nginx/conf.d/*.conf;' to $MAIN (no line with just 'http {'); add it yourself and re-run"; }
  fi
  # Debian's stock default site also claims port 80 as default_server: take only its symlink
  # away (the file stays in sites-available), and only when it is the untouched stock site.
  # Only when TerraCron itself takes port 80: with --port the stock site (and whatever the user serves from it) stays.
  if [ "$PORT" = 80 ] && [ -L "$DEF" ] && [ "$(readlink -f "$DEF")" = /etc/nginx/sites-available/default ] && stock_default_site "$DEF"; then
    rm -f "$DEF"; RELINK=1
    echo "   Debian's stock default site disabled (sites-available/default is kept)"
  fi
  nginx_server_block > "$SITE"
  chmod 644 "$SITE"
  if ! nginx -t -q; then
    # leave nginx exactly as it was
    if [ "$SITE_HAD" = 1 ]; then cp -p "$SITE_BAK" "$SITE"; else rm -f "$SITE"; fi
    [ -s "$MAIN_BAK" ] && cp -p "$MAIN_BAK" "$MAIN"
    [ -n "$RELINK" ] && ln -sf /etc/nginx/sites-available/default "$DEF"
    rm -f "$MAIN_BAK" "$SITE_BAK"
    die "nginx -t failed with the TerraCron site block; nginx.conf and conf.d are back as they were (run: nginx -t). If another site already claims this port as default_server, use --port or disable that site."
  fi
  rm -f "$MAIN_BAK" "$SITE_BAK"
  systemctl enable nginx >/dev/null 2>&1
  systemctl restart nginx
fi

# ---- kiosk
if [ "$KIOSK" = 1 ]; then
  echo "== kiosk"
  [ "$WEB" = 1 ] && SERVER="$HOSTURL"
  TERRACRON_ARCHIVE_DATE="$PIN" bash "$SRC/deploy/kiosk/setup-kiosk.sh" "$SERVER" "$NAME"
  if [ "$WEB" = 1 ]; then             # the map is on this machine: start the screen after it
    install -d /etc/systemd/system/terracron-kiosk.service.d
    printf '[Unit]\nAfter=nginx.service%s\nWants=nginx.service\n' "$([ "$ENGINE" = 1 ] && echo ' terracron-engine.service')" \
      > /etc/systemd/system/terracron-kiosk.service.d/local-server.conf
    systemctl daemon-reload
  fi
fi

# ---- stream
if [ "$STREAM" = 1 ]; then
  echo "== stream"
  [ "$WEB" = 1 ] && SERVER="$HOSTURL"
  STREAM_BIN=""
  for b in /usr/bin/chromium /usr/bin/chromium-browser; do [ -x "$b" ] && { STREAM_BIN="$b"; break; }; done
  [ -n "$STREAM_BIN" ] || die "the browser was installed but no chromium binary was found in /usr/bin"
  head -c 4096 "$STREAM_BIN" 2>/dev/null | grep -aq '/snap/' && die "$STREAM_BIN starts a snap package, which a system service user cannot run. Install a non-snap Chromium (Debian's 'chromium', or Google Chrome's .deb via /usr/bin/chromium) and run this again."
  id terracron-stream >/dev/null 2>&1 || useradd --system --home-dir /var/lib/terracron-stream --shell "$(command -v nologin || echo /bin/false)" terracron-stream
  for g in video render; do getent group "$g" >/dev/null && usermod -aG "$g" terracron-stream; done
  install -d -m 755 /usr/local/bin
  install -m 755 "$SRC/deploy/stream/terracron-stream" /usr/local/bin/terracron-stream
  install -m 644 "$SRC/deploy/stream/terracron-stream.service" /etc/systemd/system/terracron-stream.service
  stream_env_file ""                    # the owner's key file: created on the first install only, empty key
  install -d -m 755 /etc/systemd/system/terracron-stream.service.d
  stream_dropin > /etc/systemd/system/terracron-stream.service.d/install.conf
  chmod 644 /etc/systemd/system/terracron-stream.service.d/install.conf
  if [ "$WEB" = 1 ]; then               # the map is on this machine: start the stream after it
    printf '[Unit]\nAfter=nginx.service%s\nWants=nginx.service\n' "$([ "$ENGINE" = 1 ] && echo ' terracron-engine.service')" \
      > /etc/systemd/system/terracron-stream.service.d/local-server.conf
  else
    rm -f /etc/systemd/system/terracron-stream.service.d/local-server.conf
  fi
  systemctl daemon-reload
  systemctl enable terracron-stream.service >/dev/null 2>&1
fi

install -d -m 755 /etc/terracron
printf 'engine=%s\nweb=%s\nkiosk=%s\nengine_url=%s\nserver=%s\ndisplay=%s\nport=%s\nwrite_allow=%s\ntrust_proxy=%s\nstream=%s\nstream_display=%s\nstream_resolution=%s\nstream_encoder=%s\nstream_cpu=%s\n' \
  "$ENGINE" "$WEB" "$KIOSK" "$ENGINE_URL" "$SERVER" "$NAME" "$PORT" "$EXTRA_ALLOW" "$TRUST_PROXY" "$STREAM" "$STREAM_DISPLAY" "$STREAM_RES" "$STREAM_ENC" "$STREAM_CPU" > "$CONF"

# ---- checks: every part answers
echo "== checks"
fail=0
check() { if "$@"; then echo "   ok    $CHECK"; else echo "   FAIL  $CHECK"; fail=1; fi; }
wait_url() { for _ in $(seq 1 "${2:-30}"); do curl -fsS -o /dev/null "$1" 2>/dev/null && return 0; sleep 2; done; return 1; }
if [ "$ENGINE" = 1 ]; then
  CHECK="engine service running";        check systemctl is-active -q terracron-engine.service
  CHECK="live bus answers (/api/site)";  check wait_url "$HOSTURL/api/site" 45
  CHECK="layer manifest published";      check wait_url "$HOSTURL/layers/manifest.json" 45
fi
if [ "$WEB" = 1 ]; then
  CHECK="map page";                      check wait_url "$HOSTURL/" 5
  CHECK="base maps (assets/sets.json)";  check wait_url "$HOSTURL/assets/sets.json" 5
  if [ "$ENGINE" = 0 ]; then
    CHECK="engine reachable through this server ($ENGINE_URL)"
    check wait_url "$HOSTURL/layers/manifest.json" 5
  fi
fi
if [ "$KIOSK" = 1 ]; then
  CHECK="kiosk enabled at boot";         check systemctl is-enabled -q terracron-kiosk.service
fi
STREAM_STARTED=0
if [ "$STREAM" = 1 ]; then
  CHECK="stream enabled at boot";        check systemctl is-enabled -q terracron-stream.service
  # The display needs its safe settings BEFORE the stream's browser first opens it: otherwise the page saves
  # its own defaults, which show the home pin. Never overwrites existing settings.
  CHECK="map server answers for the stream ($SERVER)"; check wait_url "$SERVER/api/site" 45
  if [ "$fail" = 0 ]; then
    CHECK="stream display '$STREAM_DISPLAY' has settings"
    check bash -c '. "$1"; stream_seed_settings "$2" "$3" "$4"' _ "$SRC/deploy/stream/seed-settings.sh" "$SERVER" "$STREAM_DISPLAY" /etc/terracron/engine.env
  fi
  if [ "$fail" = 0 ] && stream_key_set /etc/terracron/stream.env; then
    systemctl restart terracron-stream.service; STREAM_STARTED=1
  elif [ "$fail" = 0 ]; then
    systemctl stop terracron-stream.service 2>/dev/null || true
  fi
fi
IP="$(ip -4 -o route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')"
P="$([ "$PORT" = 80 ] || echo ":$PORT")"
[ "$WEB" = 1 ] && echo "Map:      http://${IP:-this-machine}$P/        Settings: http://${IP:-this-machine}$P/control.html"
[ "$ENGINE" = 1 ] && [ "$WEB" = 0 ] && echo "Engine:   http://${IP:-this-machine}$P/  (point a web server at it: install.sh --web --engine-url http://${IP:-this-machine}$P)"
if [ "$STREAM" = 1 ]; then
  if [ "$STREAM_STARTED" = 1 ]; then echo "Stream:   started: ${SERVER}/?kiosk&display=$STREAM_DISPLAY at $STREAM_RES (journalctl -u terracron-stream -f)"
  else echo "Stream:   NOT started: no key yet. Put TERRACRON_STREAM_KEY=<your YouTube stream key> in /etc/terracron/stream.env (as root), then: systemctl restart terracron-stream"; fi
  echo "          a public stream is a public instance: leave off the layers NOTICE.md names (the installer seeded display '$STREAM_DISPLAY' that way)"
fi
[ "$KIOSK" = 1 ] && echo "Screen:   shows ${SERVER}/?display=$NAME after a reboot (or: systemctl start terracron-kiosk)"
if [ "$fail" = 0 ]; then echo "INSTALL_OK $(date -Is)"; else
  echo "INSTALL_FAILED: see the FAIL lines above."
  [ "$ENGINE" = 0 ] || echo "  engine log:  journalctl -u terracron-engine -n 50 --no-pager"
  { [ "$ENGINE" = 0 ] && [ "$WEB" = 0 ]; } || echo "  web server:  nginx -t ; journalctl -u nginx -n 30 --no-pager"
  [ "$KIOSK" = 0 ] || echo "  kiosk:       journalctl -u terracron-kiosk -n 50 --no-pager"
  [ "$STREAM" = 0 ] || echo "  stream:      journalctl -u terracron-stream -n 50 --no-pager"
  echo "  Running the installer again is safe: it picks up where it can."
  exit 1
fi
