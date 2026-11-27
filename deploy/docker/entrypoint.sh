#!/bin/bash
# TerraCron container start: the layer engine (as the unprivileged user terracron) and nginx.
# When either stops, the other is stopped too and the container exits, so Docker's restart
# policy brings both back together.
set -u

# a volume mounted over these arrives owned by root: hand it to the engine's user
for d in /var/lib/terracron /var/lib/terracron/cache /var/lib/terracron/state /srv/terracron/www/layers; do
  mkdir -p "$d"
  [ "$(stat -c %U "$d")" = terracron ] || chown terracron:terracron "$d"
done

# an empty variable from docker-compose.yml means "not set"
[ -n "${TERRACRON_WRITE_TOKEN:-}" ] || unset TERRACRON_WRITE_TOKEN
[ -n "${TERRACRON_WRITE_TOKEN_OLD:-}" ] || unset TERRACRON_WRITE_TOKEN_OLD
[ -n "${TERRACRON_CONTACT:-}" ] || unset TERRACRON_CONTACT
[ -n "${TERRACRON_WRITE_ALLOW:-}" ] || unset TERRACRON_WRITE_ALLOW

cd /opt/terracron/engine || exit 1
setpriv --reuid terracron --regid terracron --init-groups --no-new-privs \
  python -m terracron_engine run &
ENGINE=$!
nginx -g 'daemon off;' &
NGINX=$!

stop() { kill -TERM "$ENGINE" "$NGINX" 2>/dev/null; }
trap stop TERM INT
wait -n "$ENGINE" "$NGINX"
RC=$?
echo "terracron: a process stopped (exit $RC); stopping the container"
stop
wait
exit "$RC"
