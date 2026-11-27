#!/usr/bin/env python3
"""Exit checks for the kiosk (run from a machine with SSH access to it and Playwright):

  recovery  kill Chromium on the kiosk, time until a new browser has painted a
            map frame again (passes within 30 s)
  hang      freeze every Chromium renderer (SIGSTOP) on the kiosk: the hang watchdog
            (terracron-kiosk-watchdog.timer) must restart the browser and a map must be painted
            again within 6 min (3 one-minute misses + start-up)
  frames    grab the kiosk's screen with grim and render the same URL in
            headless Chromium here; compare the map area (the server's
            and the kiosk's frames must match) — clocks and legends are masked out.

Usage: check-kiosk.py recovery|hang|frames <kiosk-ip>   (or TERRACRON_KIOSK); the map server is TERRACRON_SERVER
"""
import io
import os
import subprocess
import sys
import time

from PIL import Image, ImageChops, ImageStat

KIOSK = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("TERRACRON_KIOSK") or sys.exit("usage: check-kiosk.py recovery|hang|frames <kiosk-ip>")
SSH = ["ssh", "-o", "BatchMode=yes", f"terracron@{KIOSK}"]

GRIM = ("sudo -n -u kiosk env XDG_RUNTIME_DIR=/run/user/$(id -u kiosk) WAYLAND_DISPLAY=wayland-0 "
        "grim -t png -")

def server():
    """the map server the kiosk shows: REF_SERVER (an all-in-one kiosk: its own address) or TERRACRON_SERVER"""
    return os.environ.get("REF_SERVER") or os.environ.get("TERRACRON_SERVER") or sys.exit("set TERRACRON_SERVER=http://<map server>")


def grab():
    png = subprocess.run(SSH + [GRIM], capture_output=True, timeout=60, check=True).stdout
    return Image.open(io.BytesIO(png)).convert("RGB")


def painted(im):
    """A map frame, not a black/blank screen: enough bright, varied pixels."""
    small = im.resize((192, 108))
    st = ImageStat.Stat(small)
    return sum(st.mean) / 3 > 25 and sum(st.stddev) / 3 > 20


def recovery():
    before = subprocess.run(SSH + ["pgrep -o -f /usr/lib/chromium/chromium"], capture_output=True, text=True).stdout.strip()
    print("chromium pid before:", before or "none")
    t0 = time.time()
    subprocess.run(SSH + ["sudo -n pkill -KILL -f /usr/lib/chromium/chromium"], check=False)
    while time.time() - t0 < 90:
        time.sleep(2)
        pid = subprocess.run(SSH + ["pgrep -o -f /usr/lib/chromium/chromium"], capture_output=True, text=True).stdout.strip()
        if pid and pid != before:
            try:
                if painted(grab()):
                    dt = time.time() - t0
                    print(f"new chromium pid {pid}; map painted {dt:.1f} s after the kill")
                    print("PASS" if dt <= 30 else "FAIL (over 30 s)")
                    return 0 if dt <= 30 else 1
            except subprocess.SubprocessError:
                pass
    print("FAIL: no painted frame within 90 s")
    return 1


def hang():
    before = subprocess.run(SSH + ["pgrep -o -f /usr/lib/chromium/chromium"], capture_output=True, text=True).stdout.strip()
    print("chromium pid before:", before or "none")
    t0 = time.time()
    subprocess.run(SSH + ["sudo -n pkill -STOP -f -- '--type=renderer'"], check=False)
    while time.time() - t0 < 480:
        time.sleep(10)
        pid = subprocess.run(SSH + ["pgrep -o -f /usr/lib/chromium/chromium"], capture_output=True, text=True).stdout.strip()
        if pid and pid != before:
            try:
                if painted(grab()):
                    dt = time.time() - t0
                    print(f"watchdog restarted the browser (pid {pid}); map painted {dt:.0f} s after the freeze")
                    print("PASS" if dt <= 360 else "FAIL (over 6 min)")
                    return 0 if dt <= 360 else 1
            except subprocess.SubprocessError:
                pass
    print("FAIL: no restart within 8 min (journalctl -u terracron-kiosk-watchdog on the kiosk)")
    return 1


def frames():
    kiosk = grab()
    w, h = kiosk.size
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"])
        pg = b.new_page(viewport={"width": w, "height": h})
        # REF_EXTRA (e.g. "&gray=1") renders a deliberately different reference: the check must then FAIL
        # REF_SERVER: the map server the kiosk shows (an all-in-one kiosk: its own address)
        pg.goto(server() + "/?kiosk&display=kiosk" + os.environ.get("REF_EXTRA", ""), wait_until="load")   # the live stream never lets the network go idle
        pg.wait_for_function("window.TERRACRON_READY === true", timeout=120000)
        pg.wait_for_timeout(3000)
        ref = Image.open(io.BytesIO(pg.screenshot())).convert("RGB")
        box = pg.evaluate("[layout.mapX, layout.mapY, layout.mapW, layout.mapH]")
        b.close()
    kiosk = grab()                                       # fresh frame, close in time to the reference
    x, y, mw, mh = box
    # compare the map body only: skip the header (clock digits change), the bottom
    # 15 % (clocks) and 20 % margins either side (legends/panels)
    crop = (int(x + mw * 0.2), int(y + mh * 0.05), int(x + mw * 0.8), int(y + mh * 0.85))
    a, r = kiosk.crop(crop).resize((480, 270)), ref.crop(crop).resize((480, 270))
    diff = ImageChops.difference(a, r)
    mean = sum(ImageStat.Stat(diff).mean) / 3
    a.save("kiosk_frame.png"); r.save("server_frame.png")                 # both crops, for a look
    print(f"kiosk {w}x{h}; map-area mean abs difference {mean:.2f} / 255")
    print("PASS" if mean < 6 else "FAIL (frames differ)")
    return 0 if mean < 6 else 1


if __name__ == "__main__":
    sys.exit({"recovery": recovery, "hang": hang, "frames": frames}[sys.argv[1]]())
