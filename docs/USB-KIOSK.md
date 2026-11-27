# Running a kiosk from the TerraCron USB stick

The stick boots any UEFI x86-64 PC (a mini PC, a NUC, a thin client, an old laptop)
into the TerraCron kiosk: Arch Linux, Chromium full screen, showing the map from your TerraCron
server. **Nothing on the PC's own disk is changed** — pull the stick and reboot, and the
PC starts what it had before.

## What you need

- A USB stick, 8 GB or larger (everything on it is erased).
- A USB keyboard, to pick the boot device on the PC once.
- The image, `terracron-kiosk-usb.img.zst` (about 1.5 GB), built by
  `deploy/kiosk/build-usb-image.sh` (see Rebuilding the image below). It was
  boot-tested as a USB stick in a UEFI VM.

## 1. Write the stick

With balenaEtcher (or Raspberry Pi Imager), decompress first
(`zstd -d terracron-kiosk-usb.img.zst`; macOS: `brew install zstd`), then flash the
6 GB `.img`.

On Linux, with the stick at `/dev/sdX` (check with `lsblk` first — the wrong
letter erases that disk):

```
zstdcat terracron-kiosk-usb.img.zst | sudo dd of=/dev/sdX bs=4M conv=fsync status=progress
```

## 2. Settings (optional)

After writing, the stick shows up on any computer as a drive named **TERRACRON**
with a file `terracron.conf`:

| Setting | Default | Change it when |
|---|---|---|
| `server` | the server named when the image was built | the map server moves |
| `display` | `kiosk` | you want this screen to keep its own settings name |
| `wifi_ssid`, `wifi_psk` | empty | the PC is on Wi-Fi instead of Ethernet |
| `timezone` | `UTC` | — (the map's clocks follow the time zone on the settings page) |

The PC must be able to reach the server from wherever it is plugged in.

## 3. Boot the PC from the stick

1. Power the PC off, plug in the stick and the keyboard.
2. Power on and press the boot-menu key while the logo shows (on most mini-PC
   boards it is **F7**, **F11** or **Esc**; **Del** or **F2** opens setup, where
   the boot order lives).
3. Pick the entry that names the USB stick (often `UEFI: <stick name>`).
   UEFI boot is required; secure boot must be off.

About 30–60 seconds later the screen shows "TerraCron · connecting to the map
server…", then the map. To make it permanent, move the USB stick to the top of
the boot order in setup; to go back to the PC's own system, pull the stick.

## 4. If the map does not appear

Pull the stick and open **TERRACRON → `terracron-report.txt`** on any computer. It is
rewritten 90 seconds after boot and every 15 minutes, and lists:

- the CPU model and memory,
- the network addresses (none = no cable / wrong Wi-Fi settings),
- whether the kiosk is running and which URL it opens,
- which display outputs are connected, and the kiosk's last log lines.

## Remote access

The stick runs SSH with key-only login for user `terracron` (the key given to
`build-usb-image.sh`), so `deploy/kiosk/check-kiosk.py recovery|frames <ip>`
works against the kiosk too. There is no password login and root is locked.

## Rebuilding the image

On any Arch machine with loop devices, as root:

```
bash deploy/kiosk/build-usb-image.sh /var/tmp/terracron-kiosk-usb.img <ssh-public-key> http://<your-server>
zstd -T0 -10 /var/tmp/terracron-kiosk-usb.img
```

Packages come from the Arch Linux Archive snapshot pinned in the script
(`ARCHIVE_DATE`), so a rebuild gives the same system until the date is bumped.
