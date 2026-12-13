#!/usr/bin/env bash
# Safe first settings for the stream display (a public stream is a public instance: NOTICE.md).
#   seed-settings.sh <server URL> <display name> [engine.env]
# Saves the document below as the display's settings ONLY when the display has none yet: the PUT carries
# If-Match: "0" (the revision of a display that was never saved), so the engine itself refuses to replace
# an existing document (HTTP 409 = left alone). The page would otherwise seed itself from its built-in
# defaults on its first start, which show the home pin.
# The write token (if the engine has one) is read from engine.env and sent from a 0600 header file, never
# in a command line; nothing here prints it.
# Exit: 0 seeded or left alone, 1 could not reach / refused.

# Off: home pin, custom pins, callsign, the near-home alert layers, and every layer whose provider's terms
# (NOTICE.md) forbid redistribution or ask permission first (RainViewer radar, KC2G MUF) or that embeds
# someone else's video (ISS cameras). Art set: open (the one this repository ships). The data-credits line is
# not in this document, so it stays on.
stream_seed_doc() {
  cat <<'JSON'
{
 "set": "open",
 "home": false,
 "pins": false,
 "customPins": [],
 "callsign": false,
 "layers": {
  "quake-alerts": 0,
  "lightning-alerts": 0,
  "nws-alerts": 0,
  "precip-radar": 0,
  "precip-radar-loop": 0,
  "muf-3000km": 0,
  "iss-cameras": 0
 }
}
JSON
}

# prints the token from an engine.env, or nothing
stream_token() {
  [ -r "$1" ] || return 0
  sed -n 's/^TERRACRON_WRITE_TOKEN=//p' "$1" | tail -1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'\$//"
}

stream_seed_settings() {   # $1 = server URL, $2 = display, $3 = engine.env (optional)
  local url="${1%/}/api/settings/$2" hdr cur code tok
  hdr="$(mktemp)" || return 1
  tok="$(stream_token "${3:-}")"
  if [ -n "$tok" ]; then ( umask 077; printf 'Authorization: Bearer %s\n' "$tok" > "$hdr" ); fi
  cur="$(curl -fsS --max-time 10 "$url")" || { rm -f "$hdr"; echo "stream: cannot read $url" >&2; return 1; }
  if [ "$(printf '%s' "$cur" | tr -d ' \t\r\n')" != '{}' ]; then
    rm -f "$hdr"; echo "stream: display '$2' already has settings: left as they are"; return 0
  fi
  code="$(stream_seed_doc | curl -sS --max-time 10 -o /dev/null -w '%{http_code}' -X PUT \
    -H 'Content-Type: application/json' -H 'If-Match: "0"' -H @"$hdr" --data-binary @- "$url")"
  rm -f "$hdr"
  case "$code" in
    200) echo "stream: display '$2' created with the safe public-stream settings"; return 0 ;;
    409) echo "stream: display '$2' got settings meanwhile: left as they are"; return 0 ;;
    *) echo "stream: saving the settings of display '$2' failed (HTTP $code)" >&2; return 1 ;;
  esac
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  [ $# -ge 2 ] || { echo "usage: $0 <server URL> <display> [engine.env]" >&2; exit 2; }
  stream_seed_settings "$@"
fi
