#!/usr/bin/env bash
# Install the ISS stills service on this machine (root). Needs ffmpeg and yt-dlp from the distribution.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
command -v ffmpeg >/dev/null || { echo "needs ffmpeg" >&2; exit 1; }
command -v yt-dlp >/dev/null || { echo "needs yt-dlp (pacman -S yt-dlp / apt install yt-dlp)" >&2; exit 1; }
id terracron-isscam >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/bin/nologin terracron-isscam
install -d -o terracron-isscam -g terracron-isscam -m 0755 /srv/terracron/www/isscam
install -m 0755 "$here/terracron-isscam" /usr/local/bin/terracron-isscam
install -m 0644 "$here/terracron-isscam.service" /etc/systemd/system/terracron-isscam.service
systemctl daemon-reload
systemctl enable --now terracron-isscam.service
systemctl restart terracron-isscam.service
