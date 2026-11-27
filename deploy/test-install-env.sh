#!/usr/bin/env bash
# Dry-run check of the engine's environment file (/etc/terracron/engine.env: the write token and
# other owner settings). Needs no root and touches nothing outside a temporary directory: it pulls
# engine_env_file / engine_env_template out of both installers and runs them against a temp root.
# Usage: bash deploy/test-install-env.sh
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$HERE/.."
fail=0
check() { if "$@"; then echo "ok    $CHECK"; else echo "FAIL  $CHECK"; fail=1; fi; }
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mode() { stat -c '%a' "$1"; }
sum() { sha256sum "$1" | cut -d' ' -f1; }
TOKEN="$(printf '%s-' fixture token built at run time | sed 's/-$//')"      # not a literal credential in the repo

fns() {   # $1 = installer -> the two shell functions, as text
  sed -n '/^engine_env_template() {/,/^}/p; /^engine_env_file() {/,/^}/p' "$1"
}
for inst in install.sh install-engine-service.sh; do
  F="$(fns "$HERE/$inst")"
  CHECK="$inst defines engine_env_template and engine_env_file"
  check bash -c 'grep -q "^engine_env_template() {" <<< "$1" && grep -q "^engine_env_file() {" <<< "$1"' _ "$F"
  R="$T/root-$inst"; mkdir -p "$R"
  # not root here: ENV_OWNER="" skips the chown to root:terracron that a real install does
  ( eval "$F"; ENV_OWNER="" engine_env_file "$R" ) 2>"$T/err"
  E="$R/etc/terracron/engine.env"
  CHECK="$inst: first run creates etc/terracron/engine.env";           check test -f "$E"
  CHECK="$inst:   mode 0640";                                           check bash -c '[ "$(stat -c %a "$1")" = 640 ]' _ "$E"
  CHECK="$inst:   a commented template naming the three variables"
  check bash -c 'grep -q "^#TERRACRON_WRITE_TOKEN=" "$1" && grep -q "^#TERRACRON_WRITE_TOKEN_OLD=" "$1" && grep -q "^#TERRACRON_CONTACT=" "$1"' _ "$E"
  CHECK="$inst:   nothing in it is active (every line a comment or blank)"; check bash -c '! grep -Ev "^(#.*)?$" "$1"' _ "$E"
  CHECK="$inst:   no temp file left beside it";                         check bash -c '[ "$(ls -A "$(dirname "$1")" | wc -l)" = 1 ]' _ "$E"
  # the owner sets a token; the next install or upgrade must leave it exactly as it is
  printf 'TERRACRON_WRITE_TOKEN=%s\n' "$TOKEN" >> "$E"
  before="$(sum "$E")"
  ( eval "$F"; ENV_OWNER="" engine_env_file "$R" ) 2>>"$T/err"
  CHECK="$inst: second run keeps the token byte for byte";             check bash -c '[ "$(sha256sum "$1" | cut -d" " -f1)" = "$2" ]' _ "$E" "$before"
  CHECK="$inst:   still mode 0640";                                     check bash -c '[ "$(stat -c %a "$1")" = 640 ]' _ "$E"
  chmod 600 "$E"; before="$(sum "$E")"
  ( eval "$F"; ENV_OWNER="" engine_env_file "$R" ) 2>>"$T/err"
  CHECK="$inst: an existing file the owner made 0600 is not touched (mode, bytes)"
  check bash -c '[ "$(stat -c %a "$1")" = 600 ] && [ "$(sha256sum "$1" | cut -d" " -f1)" = "$2" ]' _ "$E" "$before"
  CHECK="$inst: the real install gives it to root:terracron";         check grep -Fq 'ENV_OWNER-root:terracron' <<< "$F"
  CHECK="$inst: no errors";                                             check bash -c '[ ! -s "$1" ]' _ "$T/err"
done
CHECK="both installers write the same template"
check bash -c 'diff <(cat "$1/root-install.sh/etc/terracron/engine.env" | grep -v "^TERRACRON_WRITE_TOKEN=") <(grep -v "^TERRACRON_WRITE_TOKEN=" "$1/root-install-engine-service.sh/etc/terracron/engine.env") >/dev/null' _ "$T"
CHECK="install.sh's engine branch creates it (before the restart)"
check bash -c 'awk "/^if \\[ \"\\\$ENGINE\" = 1 \\]; then/{e=1} e&&/engine_env_file \"\"/{c=NR} e&&/systemctl restart terracron-engine/{r=NR; e=0} END{exit !(c && r && c<r)}" "$1"' _ "$HERE/install.sh"
CHECK="install-engine-service.sh creates it before starting the service"
check bash -c 'awk "/^engine_env_file \"\"/{c=NR} /systemctl enable --now/{r=NR} END{exit !(c && r && c<r)}" "$1"' _ "$HERE/install-engine-service.sh"

# the unit reads the file; the token is never in the unit
U="$HERE/terracron-engine.service"
CHECK="unit: EnvironmentFile=-/etc/terracron/engine.env";             check grep -qx 'EnvironmentFile=-/etc/terracron/engine.env' "$U"
CHECK="unit: no line sets or suggests Environment=TERRACRON_WRITE_TOKEN"; check bash -c '! grep -q "Environment=TERRACRON_WRITE_TOKEN" "$1"' _ "$U"
CHECK="unit: its comment points at the env file for the token";       check bash -c 'grep -E "^#.*TERRACRON_WRITE_TOKEN" "$1" | grep -q "/etc/terracron/engine.env"' _ "$U"
for d in SECURITY.md docs/INSTALL.md docs/LIVE-API.md; do
  CHECK="$d: never tells the owner to put the token in the unit";     check bash -c '! grep -q "Environment=TERRACRON_WRITE_TOKEN" "$1"' _ "$REPO/$d"
  CHECK="$d: names /etc/terracron/engine.env";                         check grep -q '/etc/terracron/engine.env' "$REPO/$d"
done
# the allow-list is installer-managed and lives in its own drop-in, rewritten every run
CHECK="install.sh still rewrites the TERRACRON_WRITE_ALLOW drop-in (not the env file)"
check bash -c 'grep -q "engine_env_dropin > /etc/systemd/system/terracron-engine.service.d/write-allow.conf" "$1" && ! grep -q "> /etc/terracron/engine.env" "$1"' _ "$HERE/install.sh"
# N6: the template and the docs name the token alphabet the engine enforces (server.py TOKEN_CHARS)
ALPHA='A-Z a-z 0-9 . _ ~ + / = -'
CHECK="engine enforces exactly that alphabet";                       check grep -Fq "TOKEN_CHARS = \"$ALPHA\"" "$REPO/engine/terracron_engine/live/server.py"
for f in deploy/install.sh deploy/install-engine-service.sh SECURITY.md docs/LIVE-API.md; do
  CHECK="$f names the token alphabet ($ALPHA)";                       check grep -Fq "$ALPHA" "$REPO/$f"
done
[ "$fail" = 0 ] && echo "TEST_OK" || { echo "TEST_FAILED"; exit 1; }
