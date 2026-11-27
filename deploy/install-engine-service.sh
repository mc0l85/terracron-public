#!/usr/bin/env bash
# One-time: create the engine's user, directories, venv and systemd unit on the server.
# Run there as root (deploy/install.sh --engine does all of this for a new machine):
#   bash /root/install-engine-service.sh
set -euo pipefail

# The owner's engine settings (write token, contact): /etc/terracron/engine.env, read by systemd
# (EnvironmentFile= in the unit). Created once from this template and then never overwritten,
# truncated or re-moded by any install or upgrade (the unit file itself is replaced every time, so
# it must never hold the token). root:terracron 0640: systemd (root) reads it before starting the
# service; other local users cannot (Environment= in a unit is visible to all of them via systemctl show).
# Keep this copy identical to deploy/install.sh's (deploy/test-install-env.sh checks).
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

id terracron >/dev/null 2>&1 || useradd --system --home-dir /var/lib/terracron --shell /usr/bin/nologin terracron
# every ReadWritePaths= directory of the unit must exist before it starts
install -d -o terracron -g terracron -m 755 /var/lib/terracron /var/lib/terracron/cache /var/lib/terracron/state /srv/terracron/www/layers
install -d -m 755 /srv/terracron/www
install -d -m 755 /opt/terracron
[ -x /opt/terracron/venv/bin/python ] || python3 -m venv /opt/terracron/venv
/opt/terracron/venv/bin/pip install -q --only-binary=:all: -r /opt/terracron/engine/requirements.txt
install -m 644 /root/terracron-engine.service /etc/systemd/system/terracron-engine.service
engine_env_file ""                     # the owner's token file: created once, never overwritten
# TERRACRON_WRITE_ALLOW is not set here: the engine then uses the built-in private ranges, which match
# an nginx without --write-allow. deploy/install.sh writes it as a drop-in (write-allow.conf).
systemctl daemon-reload
systemctl enable --now terracron-engine.service
sleep 5
systemctl is-active terracron-engine.service
echo "ENGINE_INSTALL_DONE $(date -Is)"
