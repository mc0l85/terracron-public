#!/usr/bin/env bash
# Build the TerraCron kiosk USB image for any UEFI x86-64 PC:
# one raw GPT disk image = FAT boot partition (systemd-boot, kernel, and the
# operator's terracron.conf, editable from any computer) + ext4 root with Arch
# pinned to one archive date, the cage + Chromium kiosk from setup-kiosk.sh,
# wired DHCP / Wi-Fi, and SSH (key only, user terracron).
#
# Run as root on an Arch machine with loop devices:
#   bash build-usb-image.sh <out.img> <ssh-public-key-file> <map-server-url>
# The server URL is the stick's default; terracron.conf on the stick can change it.
# Needs setup-kiosk.sh next to it. Write the result to a USB stick with
# `dd bs=4M conv=fsync` or balenaEtcher.
set -euo pipefail
ARCHIVE_DATE="2026/09/22"
OUT="${1:?usage: build-usb-image.sh <out.img> <ssh-public-key-file>}"
PUBKEY="${2:?usage: build-usb-image.sh <out.img> <ssh-public-key-file> <map-server-url>}"
SERVER="${3:-${TERRACRON_SERVER:-}}"
SERVER="${SERVER%/}"
[[ $SERVER =~ ^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$ ]] || { echo "usage: build-usb-image.sh <out.img> <ssh-public-key-file> <http(s)://map-server[:port]>"; exit 1; }
SIZE="${SIZE:-6G}"
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT_GPT_TYPE=4f68bce3-e8cd-4db1-96e7-fbcaf984b709        # x86-64 root (Discoverable Partitions)

[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
grep -q '^ssh-' "$PUBKEY" || { echo "$PUBKEY is not an SSH public key"; exit 1; }

# The archive date applies to the IMAGE only: this machine's own /etc/pacman.conf and
# /etc/pacman.d/mirrorlist are never written. pacstrap gets a temporary pacman.conf
# that points at a temporary mirrorlist.
# make_pacman_conf <pacman.conf to copy> <out conf> <mirrorlist to write> <archive date>
make_pacman_conf() {
  printf 'Server = https://archive.archlinux.org/repos/%s/$repo/os/$arch\n' "$4" > "$3"
  sed -E "s|^(Include[[:space:]]*=[[:space:]]*)/etc/pacman\.d/mirrorlist[[:space:]]*\$|\1$3|" "$1" > "$2"
}

missing=()
for t in pacstrap sfdisk mkfs.fat mkfs.ext4 zstd; do command -v "$t" >/dev/null || missing+=("$t"); done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "installing the build tools (arch-install-scripts dosfstools e2fsprogs zstd) from this machine's own mirrors; missing: ${missing[*]}"
  pacman -S --noconfirm --needed arch-install-scripts dosfstools e2fsprogs zstd >/dev/null ||
    { echo "could not install the build tools; run 'pacman -Syu' on this machine and try again"; exit 1; }
fi

MNT="$(mktemp -d /var/tmp/terracron-usb.XXXXXX)"
TMPCONF="$(mktemp -d /var/tmp/terracron-pacman.XXXXXX)"
LOOP=""
make_pacman_conf /etc/pacman.conf "$TMPCONF/pacman.conf" "$TMPCONF/mirrorlist" "$ARCHIVE_DATE"
# pacstrap -K leaves a gpg-agent running with its home inside the image, which
# keeps the root file system busy: stop it before every unmount.
stop_agent() { gpgconf --homedir "$MNT/etc/pacman.d/gnupg" --kill gpg-agent 2>/dev/null || true; }
cleanup() {
  set +e
  stop_agent
  umount -R "$MNT" 2>/dev/null
  [ -n "$LOOP" ] && losetup -d "$LOOP"
  rmdir "$MNT"
  rm -rf "$TMPCONF"
}
trap cleanup EXIT

rm -f "$OUT"; truncate -s "$SIZE" "$OUT"
sfdisk -q "$OUT" <<EOF
label: gpt
size=512MiB, type=uefi, name=TERRACRON
type=${ROOT_GPT_TYPE}, name=TERRACRON_ROOT
EOF
LOOP="$(losetup --show -fP "$OUT")"
mkfs.fat -F 32 -n TERRACRON "${LOOP}p1" >/dev/null
mkfs.ext4 -q -L TERRACRON_ROOT "${LOOP}p2"
mount "${LOOP}p2" "$MNT"
mkdir -p "$MNT/boot"
mount -o umask=0077 "${LOOP}p1" "$MNT/boot"          # root only: terracron.conf holds the Wi-Fi password

# Initramfs without `autodetect`: built here it would keep only this VM's
# drivers, and the stick must boot on hardware we have never seen (USB, SATA,
# NVMe all included). Written before pacstrap so the kernel's first build uses it.
mkdir -p "$MNT/etc/mkinitcpio.conf.d"
echo 'HOOKS=(base systemd modconf keyboard block filesystems fsck)' > "$MNT/etc/mkinitcpio.conf.d/terracron.conf"

pacstrap -C "$TMPCONF/pacman.conf" -K -c "$MNT" base linux linux-firmware intel-ucode amd-ucode mkinitcpio \
  iwd wireless-regdb openssh sudo curl

# pacstrap copies the BUILD machine's mirrorlist into the image: the image gets the pinned one.
cp "$TMPCONF/mirrorlist" "$MNT/etc/pacman.d/mirrorlist"

# The kiosk itself: the same script that configures the VM.
cp "$HERE/setup-kiosk.sh" "$MNT/root/setup-kiosk.sh"
arch-chroot "$MNT" bash /root/setup-kiosk.sh
rm -f "$MNT/root/setup-kiosk.sh" "$MNT/etc/terracron-kiosk.env"     # regenerated from terracron.conf at every boot

# ---- boot loader: systemd-boot at the removable-media path (no NVRAM entry needed)
PARTUUID="$(blkid -s PARTUUID -o value "${LOOP}p2")"
install -D -m 644 "$MNT/usr/lib/systemd/boot/efi/systemd-bootx64.efi" "$MNT/boot/EFI/BOOT/BOOTX64.EFI"
install -D -m 644 "$MNT/usr/lib/systemd/boot/efi/systemd-bootx64.efi" "$MNT/boot/EFI/systemd/systemd-bootx64.efi"
mkdir -p "$MNT/boot/loader/entries"
printf 'default terracron.conf\ntimeout 0\neditor no\n' > "$MNT/boot/loader/loader.conf"
cat > "$MNT/boot/loader/entries/terracron.conf" <<EOF
title   TerraCron kiosk
linux   /vmlinuz-linux
initrd  /intel-ucode.img
initrd  /amd-ucode.img
initrd  /initramfs-linux.img
options root=PARTUUID=${PARTUUID} rw quiet loglevel=3 systemd.show_status=auto rd.udev.log_level=3
EOF
genfstab -U "$MNT" | awk '$3 != "swap"' > "$MNT/etc/fstab"   # genfstab also lists the build machine's swap

# ---- operator settings on the FAT partition (shows up as drive "TERRACRON" on any computer)
cat > "$MNT/boot/terracron.conf" <<'EOF'
# TerraCron kiosk settings. Edit this file on any computer (the USB stick shows up
# as a drive named TERRACRON), save it, and boot the display from the stick again.

# The TerraCron map server. The display opens <server>/?kiosk&display=<display>.
server=@SERVER@
display=kiosk

# Wi-Fi. Leave both empty when the display is on wired Ethernet.
wifi_ssid=
wifi_psk=

# The system's time zone (the map's own clocks follow the phone control page).
timezone=UTC
EOF

install -D -m 755 /dev/stdin "$MNT/usr/local/bin/terracron-apply-config" <<'EOF'
#!/bin/bash
# Apply /boot/terracron.conf. The file sits on a FAT drive anyone can edit, so it is
# untrusted input: read as key=value text (never sourced), every value checked
# against a strict pattern, and a bad value falls back to the default.
set -u
CONF=/boot/terracron.conf
server=@SERVER@ display=kiosk ssid="" psk="" tz=UTC
if [ -f "$CONF" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    case "$line" in ''|'#'*) continue ;; esac
    k=${line%%=*}; v=${line#*=}
    [ "$k" = "$line" ] && continue
    case "$k" in
      server) server=$v ;; display) display=$v ;; wifi_ssid) ssid=$v ;; wifi_psk) psk=$v ;; timezone) tz=$v ;;
    esac
  done < <(head -c 16384 "$CONF")
fi
server=${server%/}
if ! [[ $server =~ ^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*$ ]]; then
  echo "terracron.conf: server is not a plain http(s) URL; using @SERVER@"; server=@SERVER@
fi
[[ $display =~ ^[a-z0-9-]{1,32}$ ]] || { echo "terracron.conf: bad display name; using kiosk"; display=kiosk; }
flags="--ignore-gpu-blocklist"
systemd-detect-virt -q && flags="--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader --ignore-gpu-blocklist"
# the boot page shows "connecting…" until the server answers, then opens the map
printf 'TERRACRON_URL="file:///usr/share/terracron/boot.html#%s/?kiosk&display=%s"\nTERRACRON_FLAGS="%s"\n' \
  "$server" "$display" "$flags" > /etc/terracron-kiosk.env.tmp && mv /etc/terracron-kiosk.env.tmp /etc/terracron-kiosk.env

if [[ $tz =~ ^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$ ]] && [ -f "/usr/share/zoneinfo/$tz" ]; then
  ln -sf "/usr/share/zoneinfo/$tz" /etc/localtime
else
  echo "terracron.conf: unknown time zone; leaving it unchanged"
fi

# iwd names a network's file after the SSID when it is plain text, else "=" + hex
rm -f /var/lib/iwd/*.psk
if [ -n "$ssid" ]; then
  if [ "${#ssid}" -gt 32 ] || [[ $ssid =~ [[:cntrl:]] ]]; then
    echo "terracron.conf: wifi_ssid longer than 32 characters; Wi-Fi not configured"
  elif ! [[ $psk =~ ^[[:print:]]{8,63}$ ]]; then
    echo "terracron.conf: wifi_psk must be 8-63 printable characters; Wi-Fi not configured"
  else
    if [[ $ssid =~ ^[A-Za-z0-9\ _-]+$ ]]; then name=$ssid; else name="=$(printf '%s' "$ssid" | od -An -tx1 | tr -d ' \n')"; fi
    install -d -m 700 /var/lib/iwd
    ( umask 077; printf '[Security]\nPassphrase=%s\n' "$psk" > "/var/lib/iwd/$name.psk" )
    echo "Wi-Fi configured for the network in terracron.conf"
  fi
fi
EOF
sed -i "s|@SERVER@|$SERVER|g" "$MNT/boot/terracron.conf" "$MNT/usr/local/bin/terracron-apply-config"   # the image's default server

cat > "$MNT/etc/systemd/system/terracron-config.service" <<'EOF'
[Unit]
Description=TerraCron: apply /boot/terracron.conf (server, display, Wi-Fi, time zone)
DefaultDependencies=no
After=local-fs.target
Before=network-pre.target iwd.service terracron-kiosk.service
Wants=network-pre.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/bin/terracron-apply-config

[Install]
WantedBy=multi-user.target
EOF

install -D -m 644 /dev/stdin "$MNT/usr/share/terracron/boot.html" <<'EOF'
<!doctype html>
<meta charset="utf-8">
<title>TerraCron</title>
<style>
  html, body { margin: 0; height: 100%; background: #0b1020; color: #cfd8e3; font: 28px system-ui, sans-serif; }
  body { display: flex; align-items: center; justify-content: center; text-align: center; }
  small { display: block; margin-top: 18px; font-size: 18px; color: #7f8ea3; }
</style>
<div><div id="msg">TerraCron · connecting to the map server…</div><small id="sub"></small></div>
<script>
  // Opened by the kiosk before the network may be up: wait until the server
  // answers, then open the map (a failed first load would leave an error page up).
  const to = location.hash.slice(1);
  const server = to.replace(/\/\?.*$/, "");
  const t0 = Date.now();
  async function poll() {
    if (!/^https?:\/\//.test(to)) { document.getElementById("msg").textContent = "TerraCron · no server set in terracron.conf"; return; }
    try {
      await fetch(server + "/version.txt?" + Date.now(), { mode: "no-cors", cache: "no-store" });
      location.replace(to);
      return;
    } catch (e) { /* not reachable yet */ }
    document.getElementById("sub").textContent = server + " · waiting " + Math.round((Date.now() - t0) / 1000) + " s";
    setTimeout(poll, 3000);
  }
  poll();
</script>
EOF

# ---- a report on the FAT drive, readable on any computer (the unit has no shell for its owner)
install -D -m 755 /dev/stdin "$MNT/usr/local/bin/terracron-report" <<'EOF'
#!/bin/bash
{
  echo "TerraCron kiosk report  $(date -Is)"
  echo; cat /var/log/terracron-hwinfo.txt 2>/dev/null
  echo; grep -m1 -i "model name" /proc/cpuinfo
  echo; echo "Network:"; ip -brief address
  echo; echo "Kiosk: $(systemctl is-active terracron-kiosk.service)  $(sed -n 's/^TERRACRON_URL=//p' /etc/terracron-kiosk.env 2>/dev/null)"
  echo; echo "Displays:"; for s in /sys/class/drm/card*-*/status; do [ -f "$s" ] && echo "$(basename "$(dirname "$s")"): $(cat "$s") $(head -1 "$(dirname "$s")/modes" 2>/dev/null)"; done
  echo; echo "Last kiosk log lines:"; journalctl -u terracron-kiosk.service -n 15 --no-pager -o short 2>/dev/null
} > /boot/terracron-report.txt.tmp 2>&1 && mv /boot/terracron-report.txt.tmp /boot/terracron-report.txt
EOF
cat > "$MNT/etc/systemd/system/terracron-report.service" <<'EOF'
[Unit]
Description=TerraCron: write /boot/terracron-report.txt (hardware, network, kiosk state)
After=terracron-hwinfo.service network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/terracron-report
EOF
cat > "$MNT/etc/systemd/system/terracron-report.timer" <<'EOF'
[Unit]
Description=TerraCron: refresh the report on the USB drive

[Timer]
OnBootSec=90s
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
EOF

# ---- network: DHCP on any wired or wireless interface; iwd joins Wi-Fi
mkdir -p "$MNT/etc/systemd/network" "$MNT/etc/systemd/system/systemd-networkd-wait-online.service.d"
printf '[Match]\nName=en* eth*\n\n[Network]\nDHCP=yes\n' > "$MNT/etc/systemd/network/20-wired.network"
printf '[Match]\nName=wl*\n\n[Network]\nDHCP=yes\nIgnoreCarrierLoss=3s\n' > "$MNT/etc/systemd/network/25-wireless.network"
printf '[Service]\nExecStart=\nExecStart=/usr/lib/systemd/systemd-networkd-wait-online --any --timeout=30\n' \
  > "$MNT/etc/systemd/system/systemd-networkd-wait-online.service.d/any.conf"

# ---- admin access: user terracron, SSH key only, passwordless sudo (check-kiosk.py uses it)
arch-chroot "$MNT" useradd -m -G wheel -s /bin/bash terracron
install -d -m 700 "$MNT/home/terracron/.ssh"
install -m 600 "$PUBKEY" "$MNT/home/terracron/.ssh/authorized_keys"
arch-chroot "$MNT" chown -R terracron:terracron /home/terracron/.ssh
echo 'terracron ALL=(ALL) NOPASSWD: ALL' > "$MNT/etc/sudoers.d/terracron"; chmod 440 "$MNT/etc/sudoers.d/terracron"
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\n' > "$MNT/etc/ssh/sshd_config.d/10-terracron.conf"
arch-chroot "$MNT" passwd -l root >/dev/null

echo terracron-kiosk > "$MNT/etc/hostname"
echo 'LANG=en_US.UTF-8' > "$MNT/etc/locale.conf"
sed -i 's/^#en_US.UTF-8/en_US.UTF-8/' "$MNT/etc/locale.gen"
arch-chroot "$MNT" locale-gen >/dev/null
ln -sf /usr/share/zoneinfo/UTC "$MNT/etc/localtime"
# one image only: without autodetect the default image already has every driver
cat > "$MNT/etc/mkinitcpio.d/linux.preset" <<'EOF'
ALL_kver="/boot/vmlinuz-linux"
PRESETS=('default')
default_image="/boot/initramfs-linux.img"
EOF
arch-chroot "$MNT" systemctl enable terracron-config.service terracron-report.timer systemd-networkd systemd-resolved \
  systemd-timesyncd iwd sshd >/dev/null
arch-chroot "$MNT" mkinitcpio -P >/dev/null
rm -f "$MNT/boot/initramfs-linux-fallback.img"
ln -sf ../run/systemd/resolve/stub-resolv.conf "$MNT/etc/resolv.conf"
rm -rf "$MNT/var/cache/pacman/pkg/"*

df -h "$MNT" "$MNT/boot" | sed 's/^/  /'
sync
stop_agent
umount -R "$MNT"
losetup -d "$LOOP" 2>/dev/null; LOOP=""
echo "USB_IMAGE_DONE $(date -Is) $OUT ($(du -h --apparent-size "$OUT" | cut -f1), root PARTUUID ${PARTUUID})"
