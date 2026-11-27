#!/usr/bin/env bash
# Dry-run check of install.sh's nginx and pacman handling. Needs no root and touches
# nothing outside a temporary directory: it pulls the helper functions out of install.sh
# and runs them on throw-away files.
# Usage: bash deploy/test-install-nginx.sh [install.sh]   (default: the one next to this file)
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
INSTALL="${1:-$HERE/install.sh}"
fail=0
check() { if "$@"; then echo "ok    $CHECK"; else echo "FAIL  $CHECK"; fail=1; fi; }
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
has() { grep -Fq -- "$1" "$2"; }
lacks() { ! grep -Fq -- "$1" "$2"; }
balanced() { [ "$(tr -cd '{' < "$1" | wc -c)" = "$(tr -cd '}' < "$1" | wc -c)" ]; }

# ---- install.sh itself
CHECK="install.sh parses (bash -n)";                       check bash -n "$INSTALL"
CHECK="installer no longer overwrites the whole nginx.conf"; check lacks 'nginx.conf.terracron' "$INSTALL"
CHECK="installer no longer deletes sites-enabled/default";  check lacks 'rm -f /etc/nginx/sites-enabled/default' "$INSTALL"
CHECK="pacman: only the filesystem sandbox is switched off"; check bash -c '! grep -Eq "DisableSandboxSyscalls|DownloadUser.*#&" "$1" && grep -q "DisableSandboxFilesystem" "$1"' _ "$INSTALL"
CHECK="static deploy/nginx.conf limits API writes";         check has 'limit_except GET' "$HERE/nginx.conf"
CHECK="static deploy/nginx.conf denies the rest";           check has 'deny all;' "$HERE/nginx.conf"

CHECK="the stock site is only switched off when TerraCron takes port 80"; check has '[ "$PORT" = 80 ] && [ -L "$DEF" ]' "$INSTALL"
CHECK="stock Debian site is not recognised by its web page text"; check lacks "grep -q 'Welcome to nginx'" "$INSTALL"
# ---- helper functions
FN="$(sed -n '/^# ---- nginx helpers/,/^SRC=/p' "$INSTALL" | sed '$d')"
if [ -z "$FN" ]; then
  CHECK="nginx helper functions exist in install.sh"; check false
else
  eval "$FN"
  # Debian's default site: switched off only while it is the packaged file (dpkg's recorded checksum), found on a real Debian 13 install
  mkdir -p "$T/deb"; printf 'server {\n\tlisten 80 default_server;\n\troot /var/www/html;\n}\n' > "$T/deb/default"
  printf '#!/bin/sh\nprintf " /etc/nginx/nginx.conf 0123\\n /etc/nginx/sites-available/default %s\\n"\n' "$(md5sum "$T/deb/default" | cut -d" " -f1)" > "$T/deb/dq"; chmod +x "$T/deb/dq"
  if declare -F stock_default_site >/dev/null; then
    CHECK="untouched packaged default site is recognised";   check env DPKG_QUERY="$T/deb/dq" bash -c "$FN"'; stock_default_site "$1"' _ "$T/deb/default"
    echo "# my site" >> "$T/deb/default"
    CHECK="an edited default site is left alone";            check bash -c '! DPKG_QUERY="$2" bash -c "$3; stock_default_site \"\$1\"" _ "$1"' _ "$T/deb/default" "$T/deb/dq" "$FN"
    CHECK="no dpkg (Arch): nothing is recognised";           check bash -c '! DPKG_QUERY=/nonexistent/dq bash -c "$2; stock_default_site \"\$1\"" _ "$1"' _ "$T/deb/default" "$FN"
  else
    CHECK="stock_default_site helper exists"; check false
  fi
  PORT=80 ENGINE=1 WEB=1 ENGINE_URL="" UP="http://127.0.0.1:8417" EXTRA_ALLOW="203.0.113.0/24" TRUST_PROXY=""
  nginx_server_block > "$T/all.conf"
  CHECK="--all block is one server block, not a whole nginx.conf"
  check bash -c '! grep -Eq "^(http|events)[[:space:]]*\{|worker_processes" "$1" && grep -q "^server {" "$1"' _ "$T/all.conf"
  CHECK="--all block has balanced braces";                 check balanced "$T/all.conf"
  CHECK="--all block listens on the port";                 check has 'listen 80 default_server;' "$T/all.conf"
  CHECK="API writes limited: limit_except GET";            check has 'limit_except GET {' "$T/all.conf"
  CHECK="API writes: LAN ranges allowed";                  check bash -c 'grep -q "allow 192.168.0.0/16;" "$1" && grep -q "allow 10.0.0.0/8;" "$1" && grep -q "allow 127.0.0.0/8;" "$1"' _ "$T/all.conf"
  CHECK="API writes: --write-allow range added";           check has 'allow 203.0.113.0/24;' "$T/all.conf"
  CHECK="API writes: everything else denied";              check bash -c 'awk "/limit_except GET/{f=1} f&&/deny all;/{ok=1} END{exit !ok}" "$1"' _ "$T/all.conf"
  CHECK="deny comes after the allows";                     check bash -c 'awk "/limit_except GET/{f=1} f&&/allow /{a=NR} f&&/deny all;/{d=NR} END{exit !(d>a)}" "$1"' _ "$T/all.conf"

  ENGINE=1 WEB=0; nginx_server_block > "$T/engine.conf"
  CHECK="engine-only block keeps the write limit and the landing text"; check bash -c 'grep -q "limit_except GET" "$1" && grep -q "TerraCron engine" "$1" && grep -Eq "^\}$" "$1"' _ "$T/engine.conf"
  CHECK="engine-only block balanced";                      check balanced "$T/engine.conf"
  ENGINE=0 WEB=1 ENGINE_URL="http://192.0.2.5:8080" UP="http://192.0.2.5:8080"; nginx_server_block > "$T/web.conf"
  CHECK="web-only block proxies to the engine machine";    check has 'proxy_pass http://192.0.2.5:8080;' "$T/web.conf"
  CHECK="web-only block keeps the write limit";            check has 'limit_except GET {' "$T/web.conf"
  CHECK="web-only block balanced";                         check balanced "$T/web.conf"

  # ---- security headers: what each request really gets. nginx keeps the server's add_header
  # lines only in a location that has none of its own, so resolve the location per path
  # (= exact first, then longest prefix; "/" goes to /index.html through `index`).
  headers_for() {   # $1 = config file, $2 = path -> "Name: value" lines
    python3 - "$1" "$2" <<'PY'
import re, sys
text = re.sub(r"(?m)(^|\s)#.*$", r"\1", open(sys.argv[1]).read())
toks = iter(re.findall(r'"(?:[^"\\]|\\.)*"|[{};]|[^\s{};"]+', text))
def parse(it):
    out, cur = [], []
    for t in it:
        if t == ";": out.append((cur, None)); cur = []
        elif t == "{": out.append((cur, parse(it))); cur = []
        elif t == "}": return out
        else: cur.append(t)
    return out
def find_server(tree):
    for args, body in tree:
        if body is not None:
            if args[:1] == ["server"]: return body
            s = find_server(body)
            if s: return s
server = find_server(parse(toks))
def adds(body):
    return [a[1:] for a, b in body if b is None and a[:1] == ["add_header"]]
path = sys.argv[2] + ("index.html" if sys.argv[2].endswith("/") else "")
locs = [(a[1:], b) for a, b in server if b is not None and a[:1] == ["location"]]
exact = [b for a, b in locs if a[0] == "=" and a[1] == path]
pref = sorted(((a[0], b) for a, b in locs if a[0] != "=" and path.startswith(a[0])), key=lambda x: -len(x[0]))
body = exact[0] if exact else (pref[0][1] if pref else [])
h = adds(body) or adds(server)
for a in h:
    print(a[0] + ": " + a[1].strip('"') + (" [always]" if a[-1] == "always" else ""))
PY
  }
  hdr() { headers_for "$1" "$2" | grep -Fxq -- "$3"; }        # $3 = one exact header line
  assert_headers() {   # $1 = label, $2 = config, then paths
    local label="$1" conf="$2" p rp; shift 2
    for p in "$@"; do
      rp="no-referrer"; [ "$p" = / ] && rp="strict-origin-when-cross-origin"
      CHECK="$label $p: X-Content-Type-Options nosniff";   check hdr "$conf" "$p" 'X-Content-Type-Options: nosniff [always]'
      CHECK="$label $p: X-Frame-Options SAMEORIGIN";       check hdr "$conf" "$p" 'X-Frame-Options: SAMEORIGIN [always]'
      CHECK="$label $p: Referrer-Policy $rp";              check hdr "$conf" "$p" "Referrer-Policy: $rp [always]"
      CHECK="$label $p: Content-Security-Policy, frame-ancestors 'self'"
      check bash -c 'grep -Eq "^Content-Security-Policy: .*frame-ancestors '"'"'self'"'"'.* \[always\]$" <<< "$1"' _ "$(headers_for "$conf" "$p")"
    done
  }
  ENGINE=1 WEB=1 ENGINE_URL="" UP="http://127.0.0.1:8417"; nginx_server_block > "$T/hdr-all.conf"
  assert_headers "--all" "$T/hdr-all.conf" / /control.html /status.html /assets/sets.json /api/site /live/stream /layers/manifest.json /layers/x/1.png
  CHECK="--all /: map page keeps Cache-Control no-cache";        check hdr "$T/hdr-all.conf" / 'Cache-Control: no-cache'
  CHECK="--all asset keeps its Cache-Control";                   check hdr "$T/hdr-all.conf" /assets/sets.json 'Cache-Control: public, max-age=86400'
  CHECK="--all layer files keep immutable caching";               check hdr "$T/hdr-all.conf" /layers/x/1.png 'Cache-Control: public, max-age=31536000, immutable'
  ENGINE=1 WEB=0; nginx_server_block > "$T/hdr-engine.conf"
  assert_headers "engine-only" "$T/hdr-engine.conf" /api/site /live/stream /layers/manifest.json
  ENGINE=0 WEB=1 ENGINE_URL="http://192.0.2.5:8080" UP="http://192.0.2.5:8080"; nginx_server_block > "$T/hdr-web.conf"
  assert_headers "web-only" "$T/hdr-web.conf" / /control.html /assets/sets.json /api/site /live/stream /layers/manifest.json
  assert_headers "static deploy/nginx.conf" "$HERE/nginx.conf" / /control.html /assets/sets.json /api/site /live/stream /layers/manifest.json
  CHECK="static and rendered blocks send the same headers on /"
  check bash -c 'diff <(sort <<< "$1") <(sort <<< "$2") >/dev/null' _ "$(headers_for "$HERE/nginx.conf" /)" "$(headers_for "$T/hdr-all.conf" /)"
  CHECK="CSP covers what web/ loads (tools/test_wave2_g.py csp)"; check bash -c 'python3 "$1" csp >/dev/null' _ "$HERE/../tools/test_wave2_g.py"

  # ---- E-3: the client address the engine is told (X-TerraCron-Client). Every location that proxies
  # must set it itself (a location with any proxy_set_header of its own inherits none from above).
  client_hdr() {   # $1 = config -> one line per proxying location: "<location> <value or MISSING>"
    python3 - "$1" <<'PY'
import re, sys
text = re.sub(r"(?m)(^|\s)#.*$", r"\1", open(sys.argv[1]).read())
toks = iter(re.findall(r'"(?:[^"\\]|\\.)*"|[{};]|[^\s{};"]+', text))
def parse(it):
    out, cur = [], []
    for t in it:
        if t == ";": out.append((cur, None)); cur = []
        elif t == "{": out.append((cur, parse(it))); cur = []
        elif t == "}": return out
        else: cur.append(t)
    return out
def walk(tree):
    for args, body in tree:
        if body is None: continue
        if args[:1] == ["location"]:
            d = [a for a, b in body if b is None]
            if any(a[:1] == ["proxy_pass"] for a in d):
                v = [a[2] for a in d if a[:2] == ["proxy_set_header", "X-TerraCron-Client"]]
                print(" ".join(args[1:]) + " " + (v[0] if len(v) == 1 else "MISSING" if not v else "TWICE"))
        walk(body)
walk(parse(toks))
PY
  }
  every_proxy() {   # $1 = config, $2 = the value every proxying location must set; at least /api/ and /live/
    local out; out="$(client_hdr "$1")"
    grep -q '^/api/ ' <<< "$out" && grep -q '^/live/ ' <<< "$out" && ! grep -qv " $2\$" <<< "$out"
  }
  CHECK="E-3 --all: every proxied location sets X-TerraCron-Client \$remote_addr";       check every_proxy "$T/all.conf" '$remote_addr'
  CHECK="E-3 engine-only (single box, no --trust-proxy): \$remote_addr everywhere";      check every_proxy "$T/engine.conf" '$remote_addr'
  CHECK="E-3 web-only (two-box, the box the client reaches): \$remote_addr everywhere";  check every_proxy "$T/web.conf" '$remote_addr'
  CHECK="E-3 web-only: the /layers/ proxy sets it too";                                  check bash -c 'grep -q "^/layers/ \$remote_addr$" <<< "$1"' _ "$(client_hdr "$T/web.conf")"
  CHECK="E-3 static deploy/nginx.conf: \$remote_addr in every proxied location";        check every_proxy "$HERE/nginx.conf" '$remote_addr'
  CHECK="E-3 no config passes the client's own header on directly"
  check bash -c '! grep -q "proxy_set_header X-TerraCron-Client \$http_" "$@"' _ "$T/all.conf" "$T/engine.conf" "$T/web.conf" "$HERE/nginx.conf"
  CHECK="E-3 without --trust-proxy no geo/map is written";                              check bash -c '! grep -Eq "^(geo|map) " "$1"' _ "$T/engine.conf"
  # two-box: the engine box keeps the value only from the web box it trusts (--trust-proxy)
  ENGINE=1 WEB=0 UP="http://127.0.0.1:8417" TRUST_PROXY="192.0.2.10 2001:db8::10"; nginx_server_block > "$T/engine-trust.conf"
  CHECK="E-3 engine box with --trust-proxy: every proxied location sets \$terracron_client"; check every_proxy "$T/engine-trust.conf" '$terracron_client'
  CHECK="E-3   geo: only the trusted web boxes are 1, everyone else 0"
  check bash -c 'awk "/^geo \\\$terracron_via_proxy/{g=1} g&&/default 0;/{d=1} g&&/192.0.2.10 1;/{a=1} g&&/2001:db8::10 1;/{b=1} g&&/^}/{g=0} END{exit !(d&&a&&b)}" "$1"' _ "$T/engine-trust.conf"
  CHECK="E-3   map: default is nginx's own \$remote_addr"
  check bash -c 'awk "/^map .*\\\$terracron_client/{m=1} m&&/default \\\$remote_addr;/{ok=1} m&&/^}/{m=0} END{exit !ok}" "$1"' _ "$T/engine-trust.conf"
  CHECK="E-3   map: the forwarded value is used only when the peer is trusted (key 1:) and it is an address"
  check bash -c 'grep -Fq "map \"\$terracron_via_proxy:\$http_x_terracron_client\" \$terracron_client {" "$1" && grep -Fq "\"~^1:(?<terracron_fwd>[0-9A-Fa-f:.]+)\$\" \$terracron_fwd;" "$1" && [ "$(grep -c "terracron_fwd;" "$1")" = 1 ]' _ "$T/engine-trust.conf"
  CHECK="E-3   balanced, and the geo/map sit outside the server block"
  check bash -c '[ "$(tr -cd "{" < "$1" | wc -c)" = "$(tr -cd "}" < "$1" | wc -c)" ] && awk "/^server \\{/{s=NR} /^(geo|map) /{m=NR} END{exit !(m && m<s)}" "$1"' _ "$T/engine-trust.conf"
  ENGINE=0 WEB=1 ENGINE_URL="http://192.0.2.5:8080" UP="http://192.0.2.5:8080" TRUST_PROXY=""
  # the engine gets the same allow-list nginx writes
  EXTRA_ALLOW="203.0.113.0/24"; engine_env_dropin > "$T/dropin.conf"
  CHECK="E-3 engine drop-in: [Service] with TERRACRON_WRITE_ALLOW = built-in list + --write-allow"
  check bash -c 'grep -qx "\[Service\]" "$1" && grep -Fqx "Environment=\"TERRACRON_WRITE_ALLOW=$2 203.0.113.0/24\"" "$1"' _ "$T/dropin.conf" "$WRITE_ALLOW_BUILTIN"
  CHECK="E-3 engine's built-in list equals install.sh's"
  check bash -c 'grep -Fq "WRITE_ALLOW_BUILTIN = \"$1\"" "$2"' _ "$WRITE_ALLOW_BUILTIN" "$HERE/../engine/terracron_engine/live/server.py"
  CHECK="E-3 install.sh writes the drop-in and remembers --trust-proxy"
  check bash -c 'grep -q "engine_env_dropin >" "$1" && grep -q "trust_proxy=" "$1" && grep -q -- "--trust-proxy)" "$1"' _ "$INSTALL"

  # with nginx installed: the header that really reaches the upstream is nginx's, whatever the client sent
  if command -v nginx >/dev/null; then
    live_client() {   # $1 = TRUST_PROXY, $2 = forged header value -> what the upstream received
      local d="$T/live-$RANDOM" port up
      mkdir -p "$d/logs" "$d/conf.d" "$d/www"
      up=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
      port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
      python3 - "$up" "$d/got" <<'PY' &
import sys, http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        open(sys.argv[2], "w").write(self.headers.get("X-TerraCron-Client") or "NONE")
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
    def log_message(self, *a): pass
s = http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H); s.handle_request()
PY
      local upid=$!
      ( PORT=$port ENGINE=1 WEB=0 UP="http://127.0.0.1:$up" TRUST_PROXY="$1" EXTRA_ALLOW=""; nginx_server_block ) | sed "s|/srv/terracron/www|$d/www|" > "$d/conf.d/terracron.conf"
      printf 'worker_processes 1;\nerror_log %s/logs/e.log;\npid %s/n.pid;\nevents {}\nhttp {\n access_log off;\n include %s/conf.d/*.conf;\n}\n' "$d" "$d" "$d" > "$d/nginx.conf"
      nginx -p "$d" -c "$d/nginx.conf" 2>/dev/null
      sleep 0.5
      python3 -c 'import sys,urllib.request; urllib.request.urlopen(urllib.request.Request(sys.argv[1], headers={"X-TerraCron-Client": sys.argv[2]}), timeout=5).read()' "http://127.0.0.1:$port/api/site" "$2" >/dev/null 2>&1
      nginx -p "$d" -c "$d/nginx.conf" -s stop 2>/dev/null; wait "$upid" 2>/dev/null
      cat "$d/got" 2>/dev/null || echo "NOTHING"
    }
    CHECK="E-3 live: a forged X-TerraCron-Client is replaced by nginx's \$remote_addr"; check bash -c '[ "$1" = 127.0.0.1 ]' _ "$(live_client "" 203.0.113.66)"
    CHECK="E-3 live: an untrusted peer's value is replaced on the engine box too";   check bash -c '[ "$1" = 127.0.0.1 ]' _ "$(live_client "192.0.2.10" 203.0.113.66)"
    CHECK="E-3 live: the trusted web box's value is kept";                           check bash -c '[ "$1" = 203.0.113.66 ]' _ "$(live_client "127.0.0.1" 203.0.113.66)"
  else
    echo "skip  E-3 live header proof (nginx is not installed on this machine)"
  fi

  # Arch-style stock nginx.conf: no conf.d include
  cat > "$T/arch.conf" <<'CONF'
worker_processes  1;
events { worker_connections  1024; }
http {
    include       mime.types;
    server {
        listen       80;
        server_name  localhost;
        location / { root /usr/share/nginx/html; }
    }
}
CONF
  cp "$T/arch.conf" "$T/arch.orig"
  CHECK="ensure_confd_include adds the include to an Arch-style file"; check ensure_confd_include "$T/arch.conf"
  CHECK="  the include sits right after 'http {'";          check bash -c 'awk "/^http/{h=NR} /include .*conf.d/{i=NR} END{exit !(i==h+1)}" "$1"' _ "$T/arch.conf"
  CHECK="  every original line is still there";             check bash -c 'diff <(cat "$1") <(grep -v "conf.d" "$2") >/dev/null' _ "$T/arch.orig" "$T/arch.conf"
  CHECK="  the result keeps balanced braces";               check balanced "$T/arch.conf"
  cp "$T/arch.conf" "$T/arch.once"
  ensure_confd_include "$T/arch.conf"
  CHECK="  a second run changes nothing";                   check cmp -s "$T/arch.conf" "$T/arch.once"

  # Debian-style: already includes conf.d and sites-enabled
  printf 'http {\n    include /etc/nginx/conf.d/*.conf;\n    include /etc/nginx/sites-enabled/*;\n}\n' > "$T/deb.conf"
  cp "$T/deb.conf" "$T/deb.orig"
  ensure_confd_include "$T/deb.conf"
  CHECK="Debian-style file with conf.d include is left untouched"; check cmp -s "$T/deb.conf" "$T/deb.orig"

  # no 'http {' line to anchor on: refuse and leave the file alone
  printf 'events {}\nhttp { include mime.types; }\n' > "$T/odd.conf"
  cp "$T/odd.conf" "$T/odd.orig"
  refuses() { ! ensure_confd_include "$1"; }
  CHECK="a file it cannot edit safely is refused";         check refuses "$T/odd.conf"
  CHECK="  and left byte-for-byte as it was";              check cmp -s "$T/odd.conf" "$T/odd.orig"

  nginx_main_minimal > "$T/min.conf"
  CHECK="minimal main file includes conf.d and is balanced"; check bash -c 'grep -Eq "$2" "$1"' _ "$T/min.conf" "$CONFD_INCLUDE_RE"
  CHECK="  balanced";                                      check balanced "$T/min.conf"

  # ---- preflight helpers (Debian, Ubuntu, Arch, Raspberry Pi OS; x86-64 and ARM64)
  mk_os() { printf '%s\n' "$@" > "$T/os-release"; echo "$T/os-release"; }
  CHECK="os: Arch Linux";                                  check test "$(os_family "$(mk_os 'ID=arch')")" = arch
  CHECK="os: Debian";                                      check test "$(os_family "$(mk_os 'ID=debian' 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"')")" = debian
  CHECK="os: its name is read for messages";               check test "$(os_name "$T/os-release")" = "Debian GNU/Linux 13 (trixie)"
  CHECK="os: Ubuntu";                                      check test "$(os_family "$(mk_os 'ID=ubuntu' 'ID_LIKE=debian')")" = debian
  CHECK="os: Raspberry Pi OS 64-bit reports debian";       check test "$(os_family "$(mk_os 'ID=debian' 'ID_LIKE=debian')")" = debian
  CHECK="os: Raspberry Pi OS 32-bit reports raspbian";     check test "$(os_family "$(mk_os 'ID=raspbian' 'ID_LIKE=debian')")" = debian
  CHECK="os: Fedora is unknown";                           check test "$(os_family "$(mk_os 'ID=fedora')")" = unknown
  CHECK="os: no os-release is unknown";                    check test "$(os_family "$T/none")" = unknown
  m64() { machine_64bit x86_64 && machine_64bit aarch64 && machine_64bit arm64 && machine_64bit amd64; }
  m32() { ! machine_64bit armv7l && ! machine_64bit armv6l && ! machine_64bit i686 && ! machine_64bit ""; }
  CHECK="machine: 64-bit x86 and ARM are accepted";        check m64
  CHECK="machine: 32-bit systems are refused";             check m32
  pyok() { python_new_enough 3.11.2-1+b1 && python_new_enough 3.13.5 && python_new_enough 3.12 && python_new_enough 4.0.1; }
  pyold() { ! python_new_enough 3.9.2-3 && ! python_new_enough 3.10.12-1~22.04 && ! python_new_enough 2.7.18 && ! python_new_enough "" && ! python_new_enough "(none)"; }
  CHECK="python: 3.11 and newer are accepted";             check pyok
  CHECK="python: 3.10 and older (and no version) are refused"; check pyold
  sp() { space_ok 2000 1200 && space_ok 1200 1200 && ! space_ok 1199 1200 && ! space_ok "" 100 && ! space_ok "?" 100; }
  CHECK="disk space: enough, exactly enough, too little, unknown"; check sp
  CHECK="disk space: a directory that does not exist yet uses its parent"; check bash -c "$FN"'; [[ "$(free_mb "$1/not/there/yet")" =~ ^[0-9]+$ ]]' _ "$T"
  # ss stub: prints what `ss -H -ltnp "sport = :PORT"` prints
  printf '#!/bin/sh\nfor a; do last=$a; done\ncase "$last" in\n "sport = :80") echo "LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:((\\"apache2\\",pid=612,fd=4),(\\"apache2\\",pid=611,fd=4))" ;;\n "sport = :8080") echo "LISTEN 0 511 0.0.0.0:8080 0.0.0.0:* users:((\\"nginx\\",pid=700,fd=6))" ;;\n "sport = :8417") echo "LISTEN 0 5 127.0.0.1:8417 0.0.0.0:* users:((\\"python\\",pid=900,fd=3))" ;;\nesac\n' > "$T/ss"; chmod +x "$T/ss"
  CHECK="port: another web server on the port is named";   check test "$(SS="$T/ss" port_taken_by_other 80 nginx)" = apache2
  free80() { ! SS="$T/ss" port_taken_by_other 8080 nginx >/dev/null; }
  CHECK="port: nginx itself on the port is fine (a re-run)"; check free80
  free81() { ! SS="$T/ss" port_taken_by_other 81 nginx >/dev/null; }
  CHECK="port: a free port is fine";                       check free81
  CHECK="port: the engine's internal port held by a stranger is named"; check test "$(SS="$T/ss" port_taken_by_other 8417 __none__)" = python
  noss() { ! SS=/nonexistent/ss port_taken_by_other 80 nginx >/dev/null; }
  CHECK="port: no ss on the machine skips the check";      check noss
  CHECK="the kiosk is no longer limited to Arch";          check lacks 'needs Arch Linux' "$INSTALL"
  before() { [ "$(grep -n "$1" "$INSTALL" | head -1 | cut -d: -f1)" -lt "$(grep -n '^# ---- packages' "$INSTALL" | head -1 | cut -d: -f1)" ]; }
  CHECK="systemd is checked before any package is installed";  check before 'this system is not running systemd'
  CHECK="32-bit is refused before any package is installed";   check before 'machine_64bit "$MACHINE" || die'
  CHECK="disk space is checked before any package is installed"; check before 'not enough disk space for'
  CHECK="a taken port is reported before any package is installed"; check before 'is already used by:'
  CHECK="an old Python is reported before any package is installed"; check before 'the engine needs Python 3.11 or newer'
  CHECK="a failed library install leaves the running engine alone"; check has 'The running engine, if any, was left as it was.' "$INSTALL"
  CHECK="a failed install says where to look";             check has 'journalctl -u terracron-engine -n 50 --no-pager' "$INSTALL"

  # when nginx is installed here, parse the rendered result with it (-t on a temp prefix)
  if command -v nginx >/dev/null; then
    ENGINE=1 WEB=1 UP="http://127.0.0.1:8417"; mkdir -p "$T/p/logs" "$T/p/conf.d" "$T/p/www"
    nginx_server_block | sed "s|/srv/terracron/www|$T/p/www|" > "$T/p/conf.d/terracron.conf"
    printf 'worker_processes 1;\nerror_log %s/p/logs/e.log;\npid %s/p/n.pid;\nevents {}\nhttp {\n include /etc/nginx/mime.types;\n access_log off;\n include %s/p/conf.d/*.conf;\n}\n' "$T" "$T" "$T" > "$T/p/nginx.conf"
    CHECK="nginx -t accepts the rendered block";           check nginx -t -q -p "$T/p" -c "$T/p/nginx.conf"
  else
    echo "skip  nginx -t (nginx is not installed on this machine)"
  fi
fi
[ "$fail" = 0 ] && echo "TEST_OK" || { echo "TEST_FAILED"; exit 1; }
