# Installing TerraCron

This guide assumes you have never installed TerraCron before. Pick the one way that fits you:

| You have | Use | Time |
|---|---|---|
| Any computer with Docker | [A. Docker](#a-docker) | about 10 minutes |
| A Linux machine that stays on (a mini PC, a home server, a virtual machine) | [B. Linux server](#b-linux-server) | about 10 minutes |
| A Raspberry Pi wired to a TV | [C. Raspberry Pi kiosk](#c-raspberry-pi-kiosk) | about 30 minutes |

All three end the same way: a web address on your home network that shows the map. Any phone,
tablet, computer or smart TV with a modern browser can open it.

**Before you start, one rule.** TerraCron has no login. Anyone who can reach it on your network can
change its settings. That is fine at home. Do not make it reachable from the internet: no port
forwarding on your router, no public server. The details are in [SECURITY.md](../SECURITY.md).

## What TerraCron is made of

You do not need to know this to install it, but the words come up below.

| Part | What it does | Needs |
|---|---|---|
| **engine** | Fetches public data (NOAA, NASA, USGS, CelesTrak, ham networks…), renders the map layers, runs the live bus (spots, alerts, per-display settings). Serves `/layers`, `/live`, `/api` over HTTP. | 64-bit Linux (x86-64 or ARM64): Arch Linux, Debian 12+, Ubuntu 24.04+ or Raspberry Pi OS (64-bit). Python 3.11+, 2 CPU cores, 3 GB RAM, internet |
| **web** | The map itself, the settings page and the base-map pictures, for any browser. | Arch Linux or Debian / Ubuntu / Raspberry Pi OS |
| **stream** | This machine renders one display page in a browser on a virtual screen (Xvfb + Chromium) and sends it to YouTube as a live video stream (ffmpeg, RTMPS), 24/7, restarting itself after any failure. A public stream is a public instance: see [Live stream to YouTube](#live-stream-to-youtube). | 64-bit Arch Linux, Debian 12+ or Ubuntu 24.04+; a non-snap Chromium; 4 CPU cores for 1080p (8+ for 4k, or an NVIDIA GPU); a YouTube stream key |
| **kiosk** | This machine's screen shows the map full screen (cage + Chromium), restarted within seconds if the browser dies. Makes the machine a dedicated display. | 64-bit Arch Linux, Debian 12+, Ubuntu 24.04+ or Raspberry Pi OS (Bookworm or newer); a screen; a GPU (Intel iGPU or a Raspberry Pi 4 / 5 is fine) |

## Get a release

A release is one file, `terracron-<version>.tar.gz`, with a checksum file beside it. It holds the
map, the engine, the installer and the open-data base maps. (If you are building from the source
tree instead, `deploy/make-release.sh` writes one to `build/release/`. The release carries only the
open-data base maps; private art packs never ship.)

Copy it to the machine that will run TerraCron, then, in a terminal on that machine:

```
sha256sum -c terracron-<version>.tar.gz.sha256     # should print: OK
tar xzf terracron-<version>.tar.gz
cd terracron-<version>
```

Every command below is run from inside that `terracron-<version>` folder.

## A. Docker

**What you need:** Docker with the Compose plugin ([Docker's install guide](https://docs.docker.com/engine/install/)),
a 64-bit machine (x86 or ARM) with 3 GB of free memory, and an internet connection.

1. Check Docker works:
   ```
   docker --version
   docker compose version
   ```
   Both should print a version number. If the second says "unknown command", install the Compose plugin.

2. Build and start TerraCron:
   ```
   docker compose up -d
   ```
   The first run builds the image, which takes a few minutes. It downloads a small Linux base
   image and the engine's Python libraries; the map pictures come from the release folder itself.

3. Open the map. On the same machine: `http://localhost:8080/`. From another device on your
   network: `http://<this machine's address>:8080/` (find the address with `hostname -I`).

4. Give it a few minutes. The map appears at once; the live layers fill in as the engine fetches
   them. `http://<address>:8080/status.html` shows each layer's progress.

**Settings** go in a file named `.env` next to `docker-compose.yml`. All are optional:

```
TERRACRON_PORT=8080          # the port on this machine
TERRACRON_BIND=0.0.0.0       # 127.0.0.1 = reachable from this machine only
TERRACRON_WRITE_TOKEN=       # a shared secret needed to change settings (see below)
TERRACRON_CONTACT=           # an e-mail address or URL for the User-Agent some data sources ask for
```

After changing `.env`, run `docker compose up -d` again.

**Security with Docker (please read).** TerraCron normally lets only devices on your local network
change settings, and it tells them apart by their address. Docker's port publishing can hide the
real address, so every client may look local. In practice:

- Keep the published port on your home or office network. Never forward it from your router, and
  never run it this way on a machine with a public internet address.
- To use it on one machine only, set `TERRACRON_BIND=127.0.0.1`.
- On a network you share with people you do not know (an office, a campus, guest Wi-Fi), set a write
  token: put `TERRACRON_WRITE_TOKEN=<token>` in `.env`, where the token is at least 16 characters
  (make one with `openssl rand -hex 24`). The settings page then asks for it once per browser.
- The full rules are in [SECURITY.md](../SECURITY.md), section "Behind a reverse proxy, NAT or Docker".

**Everyday commands:**

| To | Run |
|---|---|
| See what it is doing | `docker compose logs -f` |
| Stop it | `docker compose down` (your settings are kept) |
| Start it again | `docker compose up -d` |
| Update to a newer release | unpack the new release, copy your `.env` into it, then `docker compose up -d --build` there |
| Remove it and its data | `docker compose down -v` |

Your settings and the download cache live in the Docker volume `terracron-data`; the fetched layers
in `terracron-layers`. Both survive updates.

To build for another kind of processor (for example on a PC, for a Raspberry Pi):
`docker buildx build --platform linux/amd64,linux/arm64 -t terracron .`

## B. Linux server

**What you need:** a 64-bit machine running Debian 12 or newer, Ubuntu 24.04 or newer, Raspberry Pi
OS (64-bit) or Arch Linux; 3 GB of memory; about 2 GB of free disk; an internet connection; and a
user that can run `sudo`.

1. From inside the release folder, run:
   ```
   sudo ./deploy/install.sh --engine --web
   ```

2. Wait. The installer first checks the machine (operating system, disk space, whether port 80 is
   free) and stops with a plain message if something is in the way, before it changes anything.
   Then it installs nginx and Python, sets up the engine, and tests every part. It ends with:
   ```
   Map:      http://192.0.2.10/        Settings: http://192.0.2.10/control.html
   INSTALL_OK 2026-01-01T12:00:00+00:00
   ```
   (with your machine's own address).

3. Open the `Map:` address in a browser on any device on your network.

4. Open the `Settings:` address to set your home location and time zone.

Running the installer again is always safe: it updates what is installed and keeps your settings.
To update TerraCron, unpack the newer release and run the same command from its folder.

### Other layouts

| Setup | Command |
|---|---|
| Everything on one machine, with its own screen (fully local) | `sudo ./deploy/install.sh --all` |
| A server for browsers anywhere on the network | `sudo ./deploy/install.sh --engine --web` |
| A screen that shows a server's map | `sudo ./deploy/install.sh --kiosk --server http://map-server` |
| Server and screen in one box, other screens use it too | `sudo ./deploy/install.sh --all` (others: `--kiosk --server http://this-box`) |
| Add a live YouTube stream of one display (see below) | `sudo ./deploy/install.sh --stream` (or `--stream --server http://map-server`) |
| Engine on one machine, map on another | engine box: `--engine`; web box: `--web --engine-url http://engine-box` |

Options: `--display NAME` (the kiosk's settings name, default `kiosk`), `--port N`
(HTTP port, default 80), `--pin-archive YYYY/MM/DD` (Arch only: pin every package to an
Arch Linux Archive date, as the appliance image does).

Running the installer again updates the installed parts; parts named on a later run
are added (`/etc/terracron/install.conf` remembers them). The installer ends with a
check of every part it installed and prints `INSTALL_OK`, or the failing check.

## C. Raspberry Pi kiosk

This turns a Raspberry Pi into a wall display: it boots straight into the map, full screen, with no
desktop, keyboard or mouse.

**What you need:**

- A Raspberry Pi 4 or 5 with 4 GB of memory or more. (A Pi 3 or Zero 2 W can be a screen for
  another machine's map, step 6b, but is too small to run the engine.)
- A microSD card, 16 GB or larger, and a way to write it from your computer.
- The Pi's power supply, and an HDMI cable to the TV or monitor.
- A network connection for the Pi (Ethernet is simplest; Wi-Fi works).
- Another computer to prepare the card and to type commands from.

**Steps:**

1. **Flash the card.** Install [Raspberry Pi Imager](https://www.raspberrypi.com/software/) on your
   computer and start it.
   - Device: your Pi model.
   - Operating system: *Raspberry Pi OS (other)* → **Raspberry Pi OS Lite (64-bit)**. It must be
     the 64-bit one; "Lite" means no desktop, which is what a kiosk wants.
   - Storage: your microSD card.

2. **Set it up before writing.** When Imager asks about customisation, choose *Edit settings* and set:
   - a hostname, for example `clock`
   - a username and password (remember them)
   - your Wi-Fi name and password, if you are not using Ethernet
   - your time zone
   - under *Services*: **Enable SSH**, with password authentication

   Save, then write the card.

3. **Boot the Pi.** Put the card in, connect HDMI and network, then power. The first boot takes a
   minute or two and ends at a text login prompt on the TV.

4. **Connect to it** from your computer's terminal (on Windows: PowerShell):
   ```
   ssh <username>@clock.local
   ```
   If that name is not found, use the Pi's address instead; your router's list of devices shows it.

5. **Copy the release to the Pi.** In a second terminal on your computer, from the folder that
   holds the release file:
   ```
   scp terracron-<version>.tar.gz <username>@clock.local:
   ```
   Then, back in the SSH session on the Pi:
   ```
   tar xzf terracron-<version>.tar.gz
   cd terracron-<version>
   ```

6. **Run the installer** on the Pi. Choose one:

   a. The Pi does everything (fetches the data, serves the map, shows it):
   ```
   sudo ./deploy/install.sh --all
   ```
   b. The Pi is only a screen for a TerraCron server you already run elsewhere:
   ```
   sudo ./deploy/install.sh --kiosk --server http://<server address>
   ```
   This takes 10 to 20 minutes on a Pi: it installs the web browser and, for (a), the engine's
   libraries. It ends with `INSTALL_OK`.

7. **Restart the Pi:**
   ```
   sudo reboot
   ```
   The TV shows "TerraCron · connecting to the map server…" and then the map.

8. **Change settings from your phone or computer:** open
   `http://clock.local/control.html?display=kiosk` (for 6b, use the server's address instead).

**Good to know:**

- The kiosk's browser restarts by itself if it crashes or freezes.
- To turn the screen off at night, run the installer again with both times set, for example:
  `sudo TERRACRON_SCREEN_OFF=23:00 TERRACRON_SCREEN_ON=07:00 ./deploy/install.sh --kiosk`
- To get a text login back on the TV for maintenance, use SSH; the screen itself belongs to the map.
- The same steps work on an ordinary PC with Debian, Ubuntu or Arch Linux installed: skip steps 1 to 3.
- This path has been written and checked but not yet run on a real Raspberry Pi (see "Known limits"
  in the README). If a step does not match what you see, the Troubleshooting section below is the
  place to start, and a report is welcome.

## Live stream to YouTube

The `--stream` role turns a machine into a broadcaster: Xvfb (a virtual screen), a non-headless
Chromium in kiosk mode showing `<server>/?kiosk&display=<name>`, and ffmpeg capturing that screen
(`x11grab`, mouse not drawn) plus a silent stereo AAC track (YouTube expects audio), sent over
RTMPS. Video is 30 fps with a keyframe every 2 seconds and constant-bitrate-style rate control.

**A public stream is a public instance.** Several data providers allow personal and small-community
use only (NOTICE.md). So the installer gives the stream its own display (default name `stream`;
any new name is a new display, with its own settings) and, only when that display has no saved
settings yet, saves safe ones: home pin, custom pins and callsign off; the quake, lightning and NWS
alert layers off (they point at wherever the home is); the `open` art set; and off the layers whose
providers ask for permission before a public instance or forbid redistribution: the RainViewer radar
(`precip-radar`, `precip-radar-loop`), the KC2G MUF map (`muf-3000km`) and the ISS video embed
(`iss-cameras`). The data-credits line stays on. Existing settings are never overwritten (the save is
a conditional write the engine itself refuses over an existing document). Pick the layers you want on
`http://<machine>/control.html?display=stream`, and leave those off.

**Install** (on the machine that runs the engine and the map, from the release folder):

```
sudo ./deploy/install.sh --stream
```

This adds the stream to what is already installed here (`install.conf` remembers it). On a machine
with nothing else yet, use `--engine --web --stream`; for a stream machine that shows another
machine's map, `--stream --server http://map-server`. Packages: on Arch `xorg-server-xvfb chromium
ffmpeg` and fonts; on Debian and Ubuntu `xvfb chromium ffmpeg` and fonts (a snap Chromium cannot run
under a service user: the installer stops and says so).

Options (the installer rewrites them every run in `terracron-stream.service.d/install.conf`):

| Option | Default | Meaning |
|---|---|---|
| `--stream-display NAME` | `stream` | the display name (its own settings) |
| `--stream-resolution 1080\|4k` | `1080` | 1920x1080 at 6 Mbit/s, or 3840x2160 at 20 Mbit/s |
| `--stream-encoder auto\|x264\|nvenc` | `auto` | `auto` tries `h264_nvenc` with a 1-second test encode and falls back to `libx264 -preset veryfast`; the log says which was chosen |
| `--stream-cpu-quota PCT\|none` | `600%` | `CPUQuota=` of the unit. 600% is six cores' worth: it leaves two of an 8-core machine to the engine and nginx. On a 4-core box use about 300%; 4k software encoding needs more than six cores |

**The stream key** goes in `/etc/terracron/stream.env` (root, mode 0600), read by systemd
(`EnvironmentFile=`). The installer creates it once with an empty `TERRACRON_STREAM_KEY=` and never
writes, prints or logs a key, nor overwrites the file later. Edit it as root, then
`sudo systemctl restart terracron-stream`. Until a key is set the stream stays stopped (the
installer says so). Optional lines in the same file override the installer's settings:
`TERRACRON_STREAM_BITRATE` (for example `9000k`), `TERRACRON_STREAM_INGEST` (default
`rtmps://a.rtmps.youtube.com/live2`), `TERRACRON_STREAM_RESOLUTION`, `TERRACRON_STREAM_ENCODER`.
**Read the key section of [SECURITY.md](../SECURITY.md): on the ffmpeg builds tested the key is part of
ffmpeg's command line.**

**Test without a key.** A file-output mode records the same picture to a local file instead of
sending anything (`.flv`, `.mp4`, `.mkv` or `.ts`):

```
sudo -u terracron-stream env TERRACRON_STREAM_OUTPUT=/var/lib/terracron-stream/test.mp4 \
  TERRACRON_STREAM_DURATION=30 TERRACRON_STREAM_SERVER=http://127.0.0.1 /usr/local/bin/terracron-stream
```

Run it while the service is stopped (`sudo systemctl stop terracron-stream`; both use virtual screen
`:99`, or add `TERRACRON_STREAM_X_DISPLAY=:98`). Then open `test.mp4` in a player.

**Running it.** `journalctl -u terracron-stream -f` shows the chosen encoder, the page address and
ffmpeg's warnings (the key is replaced by `***` in them). The unit restarts after any failure (ten
seconds apart, with no limit), and stops Xvfb, Chromium and ffmpeg together. `sudo systemctl edit
terracron-stream` changes anything else, for example `CPUQuota=`. The stream and the engine run
side by side: separate users, no shared ports, and the stream starts after nginx and the engine.

**A frozen picture.** YouTube can go on accepting the stream while viewers see a picture that stopped;
nothing on this machine shows an error. Put the live video's id (the part after `watch?v=`) in
`stream.env` as `TERRACRON_STREAM_WATCH=` and the script looks at the video's public thumbnail once a
minute. It restarts the stream when that has not changed for 20 minutes (`TERRACRON_STREAM_WATCH_MAX`,
in seconds). The id changes when YouTube starts a new broadcast; with an old id the script logs a
warning and restarts nothing.

## ISS camera stills (the "frames" player)

The ISS box can show a still of NASA's stream, a new one about every minute (the page cross-fades to
it over 2 seconds), instead of the YouTube video player: a display set to the "frames" player (setting `pipPlayer`) needs no video decoder, which
some TV sticks lack (they draw a black box). This server must make the stills. On the machine that
serves the map, as root, with `ffmpeg` and `yt-dlp` installed from your distribution:

```
sudo bash deploy/isscam/install-isscam.sh
```

It creates the user `terracron-isscam` and the service `terracron-isscam`, which writes
`/srv/terracron/www/isscam/hd.jpg` and `live.jpg` (served as `/isscam/`) and reads the stream ids from
the engine's layer manifest on `http://127.0.0.1`. Each grab opens the stream, decodes one frame and
disconnects, so nothing runs between grabs; a failed grab keeps the old picture and is retried after
30 seconds. The page says "No new picture for N min" when the picture is more than 4 minutes old. Settings go in `sudo systemctl edit
terracron-isscam` as `Environment=` lines: `TERRACRON_ISSCAM_SERVER` (a map server elsewhere),
`TERRACRON_ISSCAM_DIR`, `TERRACRON_ISSCAM_EVERY` (seconds between pictures, default 60),
`TERRACRON_ISSCAM_HOURS` (how long a resolved stream address is reused, default 2),
`TERRACRON_ISSCAM_RETRY` (seconds before retrying a failed grab, default 30) and `TERRACRON_ISSCAM_TIMEOUT`
(seconds before a stuck yt-dlp or ffmpeg is killed, default 60). Watch it with
`journalctl -u terracron-isscam -f`. `deploy/install.sh` leaves the `isscam/` folder alone on upgrades.

## Troubleshooting

The installer checks the machine before it changes anything, and each failure names its fix. The
common ones:

| Message or symptom | What it means | What to do |
|---|---|---|
| `run as root` | The installer needs administrator rights. | Put `sudo` in front of the command. |
| `this is a armv7l (32-bit) system` | The Pi is running the 32-bit operating system. | Flash **Raspberry Pi OS Lite (64-bit)** and start again. |
| `port 80 is already used by: apache2` | Another web server already has the port. | Stop it (`sudo systemctl disable --now apache2`), or give TerraCron another port: add `--port 8080`. |
| `not enough disk space` | The disk or SD card is nearly full. | Free some space or use a larger card, then run again. |
| `this system's Python is 3.9…` | The operating system is too old for the engine. | Upgrade to Debian 12 / Ubuntu 24.04 or newer, or use Docker (section A). |
| `this system is not running systemd` | You are inside a container or similar. | Use Docker (section A). |
| `apt has neither 'chromium' nor 'chromium-browser'` | The browser package is not available. | On Ubuntu: `sudo add-apt-repository universe`, then run again. |
| `could not install the engine's Python libraries` | A download failed, or no ready-built package exists for this machine. | Check the internet connection and run again; if it persists, use Docker. |
| `INSTALL_FAILED` | A part was installed but did not answer its test. | The lines above it say which. `journalctl -u terracron-engine -n 50` shows the engine's log. Running the installer again is safe. |
| The map loads but layers stay empty | The engine is still fetching, or cannot reach the internet. | Wait a few minutes and open `/status.html`. Then check `journalctl -u terracron-engine -n 50`. |
| Kiosk screen stays black | The display program found no graphics device, or the browser did not start. | Over SSH: `journalctl -u terracron-kiosk -n 50`. "Found 0 GPUs" means the kernel has no graphics driver: on a virtual machine or cloud image install the full kernel (Debian: `sudo apt-get install linux-image-amd64`; Ubuntu: `sudo apt-get install linux-generic`) and reboot. The installer warns about this when it runs. |
| Kiosk shows "connecting to the map server…" forever | The screen cannot reach the server address it was given. | Check the address, and that the server is on: re-run with the right `--server`. |
| Docker: `port is already allocated` | Port 8080 is in use on this machine. | Put `TERRACRON_PORT=8090` in `.env` and run `docker compose up -d` again. |
| Docker: the container keeps restarting | The engine or nginx stopped. | `docker compose logs --tail 50` shows why. With a write token set, a token shorter than 16 characters stops the live server on purpose. |

## Reference: after installing

- Map: `http://<machine>/` · settings: `http://<machine>/control.html?display=<name>`.
- The engine needs a few minutes after the first start to fetch every layer;
  `http://<machine>/status.html` shows each layer's freshness.
- A kiosk starts on the next boot (or `systemctl start terracron-kiosk`).
- nginx: the installer adds one server block, `/etc/nginx/conf.d/terracron.conf`, and leaves your
  `nginx.conf` and other sites alone. If `nginx.conf` has no `include .../conf.d/*.conf;` line
  (Arch's stock file), that single line is added after `http {` and the previous file is kept as
  `nginx.conf.before-terracron`. Debian's stock "Welcome to nginx" site is switched off (only its
  symlink; `sites-available/default` stays) because it also claims port 80. If `nginx -t` rejects
  the result, everything is put back and the installer stops. On a machine that already serves
  something on port 80, use `--port`.
- Security: there is no authentication, and behind a reverse proxy, NAT or Docker every client can look
  local. Read [SECURITY.md](../SECURITY.md) before exposing a server beyond your own network.
- Who may change settings: anyone can read `/api/*`, but a PUT (settings, site, presets) is accepted
  only from this machine and the private networks (10/8, 172.16/12, 192.168/16, fc00::/7). Add more
  with `--write-allow 203.0.113.0/24` (repeatable). The engine also validates every settings
  document (types and ranges) and caps the number of displays. The installer gives the engine the
  same list (`TERRACRON_WRITE_ALLOW`, in the systemd drop-in `terracron-engine.service.d/write-allow.conf`).
  With a write token set, clients outside it read the site without home and callsign (SECURITY.md).
- Engine settings that are yours: `/etc/terracron/engine.env` (root:terracron, mode 0640). The installer
  creates it once with commented examples and never overwrites it, so a write token set there
  (`TERRACRON_WRITE_TOKEN=...`, see SECURITY.md) and `TERRACRON_CONTACT` survive every re-install and
  upgrade; restart the engine after editing it. Do not edit `terracron-engine.service`: the installer
  replaces it every time. `TERRACRON_WRITE_ALLOW` is the installer's own and is rewritten every run in
  the drop-in above; a value in `engine.env` would override it.
- Engine on one machine, map on another, with a write token: run the engine box with
  `--trust-proxy <web box address>` and give both boxes the same `--write-allow`, so the engine
  learns each client's real address from the web box.
- Pacman in a container: only its filesystem sandbox (Landlock) is switched off.

## Reference: kiosk hang watchdog, screen schedule, updates

- Hang watchdog (on by default): every minute the kiosk grabs its own screen (`grim`, locally; no
  network). Three checks in a row with an unchanged screen, or no screen grab while cage reports an
  output that is on, restart the browser (`terracron-kiosk.service`), at most once every 30 minutes, so a server that is down cannot cause a
  restart loop. The clock and the day/night line change the picture every minute, so a working map
  never looks frozen (the whole screen is compared, wherever the clock is, also under the night
  dimmer). A screen that is off is not checked: while the schedule says off, or when cage reports no
  output that is on (TV switched off and unplugged from HDMI, `terracron-screen off`). When cage
  cannot say which outputs are on, a failed grab is not counted either (the TV may be off). Times are
  counted from boot, so the kiosk's time zone and clock changes do not matter (the installer masks
  suspend and hibernate: a wall display never sleeps). Log: `journalctl -u terracron-kiosk-watchdog`. Off: set
  `TERRACRON_WATCHDOG=0` when running the installer (or `systemctl disable --now terracron-kiosk-watchdog.timer`).
  The kiosk part turns the machine into a display that never sleeps. To let it suspend again (after
  you stop using it as a kiosk): `systemctl unmask sleep.target suspend.target hibernate.target hybrid-sleep.target`.
- Screen off at night (off by default): run the installer with both times set, in the machine's
  local time, e.g. `sudo TERRACRON_SCREEN_OFF=23:00 TERRACRON_SCREEN_ON=07:00 ./deploy/install.sh --kiosk ...`.
  The screen is switched by the compositor's own output power control (`wlopm`, or `wlr-randr`), so
  the page keeps running. Re-run without the two variables to go back to always on.
  `terracron-screen on` / `off` switches it by hand until the next scheduled check (at most 10 min).
- Updating an installed kiosk: as root on the kiosk, `terracron-kiosk-update`. On Debian, Ubuntu and
  Raspberry Pi OS it upgrades every package with apt from the system's own sources. On Arch it moves the package
  pin to yesterday's Arch Linux Archive date (or `--archive-date YYYY/MM/DD`), updates every package,
  re-applies the kiosk's own files (the setup script it was installed with, or a newer one from a
  release: `--setup /path/to/setup-kiosk.sh`) with the same server, display and options, and
  reboots (`--no-reboot` to skip). It stops at the first failing step without rebooting, and only
  one runs at a time, so it is safe to run from cron or over SSH. Rollback: each pin change is
  listed in `/var/lib/terracron-kiosk/pin-history`; `terracron-kiosk-update --archive-date <old date>`
  moves every package back to that date.
