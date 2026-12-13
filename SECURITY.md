# Security

## Who can change settings
Anyone can read `/api/*` and `/live/*`. A WRITE (HTTP PUT to `/api/settings/<display>`, `/api/site`, `/api/presets`) is accepted only from the local machine and private networks: `127.0.0.0/8`, `::1`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7` (and `fe80::/10`). nginx enforces this by client source address (`limit_except GET`). Add more ranges at install time with `--write-allow CIDR` (repeatable).

A write can change display settings, the site (home location, callsign, time zone), and presets. It cannot run commands or read files.

The engine validates every settings document (types and ranges) and caps the number of displays.

## Write token (optional)
By default writes are not authenticated: no passwords, accounts or tokens; only the address rule above applies.

Set `TERRACRON_WRITE_TOKEN` in `/etc/terracron/engine.env` (a line `TERRACRON_WRITE_TOKEN=<token>`, then `sudo systemctl restart terracron-engine`) to require a shared token as well. The installer creates that file once, owned by root and the `terracron` group, mode 0640, with commented examples. No install or upgrade overwrites it. Do not put the token in `terracron-engine.service`: every install or upgrade replaces the unit, which would silently drop the token, and values set with `Environment=` in a unit are readable by every local user through `systemctl show`. The engine logs `write protection on` at start when a token is set (never the token itself). With it set:
- Every PUT, POST, PATCH and DELETE must carry `Authorization: Bearer <token>`. A missing or wrong token gets `401`, with no hint about which. The address rule still applies on top.
- The token is compared in constant time. It is never accepted in a URL query string, and it never appears in a log line, an error body or any GET answer.
- Reading (`GET`) needs no token.
- The token must be at least 16 characters long and use only `A-Z a-z 0-9 . _ ~ + / = -`, with no spaces, quotes, backslashes, `#` or `$` (for example `openssl rand -hex 24`). Those other characters can be changed by systemd when it reads `engine.env`, so the browser's copy would never match. With a shorter token, or one with any other character, the engine logs why and does not start the live server at all, rather than run with a weak or mangled token.
- Rotation: also set `TERRACRON_WRITE_TOKEN_OLD` (in the same file) to the previous token while browsers still hold it; both are accepted. Remove it when they have the new one. Setting only `TERRACRON_WRITE_TOKEN_OLD` is refused the same way.

The settings page asks for the token the first time a save answers `401`, keeps it in that browser's `localStorage` for that address, and asks again when the stored one is refused. The display page sends it on its own saves when it knows it, from its own `localStorage` or from `#t=<token>` at the end of its own address (for example a kiosk start URL). Then the QR code in the on-screen menu carries it in the link's fragment (`#t=...`), so a phone that scans it can save at once. Browsers never send the fragment to the server, and the settings page stores it and removes it from the address bar.

This is a deliberate trade-off: anyone who can see the screen while the menu is open, or photograph it, can read the token from the QR code. A phone's browser history may also keep the scanned address with its fragment. To keep the token out of the QR code, open the display with `qrtoken=0` in its address (for example `/?display=kiosk&qrtoken=0#t=<token>`). The display still uses the token for its own saves, and phones then ask for it on their first save. Without a token on the display, the QR code is the plain address, as before.

Home location and callsign: with a token set, a client whose address is outside the write networks (the built-in private ranges plus `--write-allow`; the installer passes the same list to the engine as `TERRACRON_WRITE_ALLOW`) and that sends no valid token gets a reduced site document from `GET /api/site` and in the `site` event of its live stream: no home coordinates, callsign or time zone, and no LAN address; it keeps units, alert settings and the public URL, and says `"reduced": true`. Clients inside those networks, or sending the token, get the full document. Without a token, everyone gets the full document, as before. nginx tells the engine each client's address in an `X-TerraCron-Client` header that it always sets itself, so a client cannot fake it. With the engine and the map on two machines, run the engine box's installer with `--trust-proxy <web box address>` (and the same `--write-allow` on both): the engine box then keeps the address the web box reports and ignores the header from anyone else. Without it, every client that comes through the web box counts as local. The web box must run this installer's nginx block too, because an older one passes a client's own header on unchanged. A display's own settings stay readable by anyone who can reach the server, with or without a token: `GET /api/settings/<display>` can include the coordinates of custom pins and the callsign shown on the map (`hamCall`). Leave those empty on a server reachable from outside your network if they would locate you. Over plain HTTP the token crosses the network in the clear: use it on a network you trust, or behind HTTPS.

The live bus behind nginx listens only on `127.0.0.1:8417` and must never be exposed directly.

## Behind a reverse proxy, NAT or Docker
Behind a reverse proxy, NAT/port-forward, or Docker port publishing, nginx may see every client as coming from a private address (the proxy's or the Docker bridge's), so the private-range rule would let ANY client write.

If you expose TerraCron beyond your LAN:
- Do not port-forward it directly.
- Put it behind a reverse proxy that requires authentication.
- Narrow who may write: the installer always allows the private ranges, so remove the broad `allow` lines from `/etc/nginx/conf.d/terracron.conf` and keep only the networks you trust (`--write-allow` adds ranges; it does not remove them). Re-running the installer rewrites that file.

On shared networks (guest Wi-Fi, campus, office) "private address" does not mean trusted.

## Kiosk
On the kiosk USB image, SSH is key-only and root login is disabled.

## Live stream (the `--stream` role)

- **The stream key** is a secret that lets anyone broadcast on your channel. It lives only in
  `/etc/terracron/stream.env` (root, mode 0600). The installer creates the file with an empty key,
  never overwrites it, and never writes or prints a key. The capture script never writes the key to a
  log (ffmpeg's own messages are filtered), and the unit file holds no key.
- **Known limit: the key can be in ffmpeg's command line.** The preferred way is ffmpeg 7's
  `-/<option> <file>` (load an option value from a file), used for the RTMP `rtmp_playpath`. Tried on
  the ffmpeg 7.1 build available while this was written, ffmpeg refused it for a protocol option
  ("Unrecognized option '/rtmp_playpath'"; it works only for ffmpeg's own options), and Debian 12's
  ffmpeg 5.1 has no such syntax. The script asks the installed ffmpeg at every start; if it accepts the
  option, the key goes in a 0600 file and the URL has no key. Otherwise, as on the builds tested, the
  key is part of the RTMPS URL in ffmpeg's command line, and the script logs a warning saying so.
  Then any local user can read it with `ps` or `/proc/<pid>/cmdline`, and `systemctl status` shows it.
  Run the stream only on a machine whose local users you trust, or mount `/proc` with `hidepid=2`
  (`mount -o remount,hidepid=2 /proc`; make it permanent in `/etc/fstab`) so other users cannot see
  each other's processes (`systemctl status` also needs root then). If the key may have been seen,
  reset it in YouTube Studio.
- **A public stream is a public instance.** Anyone watching sees everything on the display. The installer
  saves safe settings for a new stream display (no home pin, callsign or near-home alerts); do not put
  your home location or callsign on a streamed display. See NOTICE.md for the layers to leave off.
- The stream runs as its own system user (`terracron-stream`), not root, with the unit sandboxed
  (no new privileges, read-only file system except its own state directory). Chromium keeps its own
  sandbox (no `--no-sandbox`).

## Response headers
nginx sends on every response (error pages included): `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: no-referrer`, and a `Content-Security-Policy` that allows only this server's own scripts, styles, fonts, images and API/live connections, no inline scripts and no eval, and no framing by other sites (`frame-ancestors 'self'`). Inline styles are allowed because the settings and status pages carry a `<style>` block. The one cross-origin frame allowed is the ISS live video (`frame-src https://www.youtube.com`). The map page itself uses `Referrer-Policy: strict-origin-when-cross-origin` (the browser default), because the video player refuses to play in a frame that sends no referrer; it receives only this server's origin. If you add your own pages to the web root, they get the same policy.

## Reporting a vulnerability
To report a vulnerability, use GitHub private vulnerability reporting on the repository (the Security tab, "Report a vulnerability" / security advisories). Do not open a public issue for security problems.
