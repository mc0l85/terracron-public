"""Weather radar from RainViewer's public API (global composite, new frame every
10 minutes). The free API serves a single colour scheme ("Universal Blue")
whatever scheme is requested, so the legend below is that scheme's table from
rainviewer.com/files/rainviewer_api_colors_table.csv.

precip-radar is the newest frame at full resolution; precip-radar-loop is the last ~2 hours as a
timelapse (half resolution, so a dozen frames fit in a kiosk GPU). Frames are
rendered once and shared between the two layers."""
import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

from .. import net, proj
from ..layer import Layer, Unchanged, Update

API = "https://api.rainviewer.com/public/weather-maps.json"
ZOOM = 4                       # 4096 px world; the map is 3600 px wide
ANIM_ZOOM = 3                  # 2048 px world for the half-size animation frames (48 tiles, not 176)
TILE = 256
ANIM_SIZE = (proj.W // 2, proj.H // 2)
MAX_RPS = 6                    # tile requests per second; a cold start once tripped RainViewer's 429

LEGEND = {"kind": "gradient", "title": "Radar", "unit": "dBZ", "position": "left",
          "stops": [[15, "#88ddee"], [20, "#00a3e0"], [25, "#0077aa"], [30, "#005588"],
                    [35, "#ffee00"], [40, "#ffaa00"], [45, "#ff4400"], [50, "#c10000"],
                    [55, "#ffaaff"], [60, "#ff77ff"], [65, "#ffffff"]],
          "labels": {"15": "Light", "35": "Moderate", "50": "Heavy"}}

_frames = {}                   # path -> (time, half-res RGBA image) — ~7 MB each
_latest = {}                   # {"path", "image"}: newest frame at full resolution only
_lock = threading.Lock()


_rate_lock = threading.Lock()
_next_slot = [0.0]


def _throttle():
    with _rate_lock:
        now = time.monotonic()
        slot = max(now, _next_slot[0])
        _next_slot[0] = slot + 1.0 / MAX_RPS
    time.sleep(max(0.0, slot - now))


def _tile(host, path, zoom, x, y):
    url = f"{host}{path}/{TILE}/{zoom}/{x}/{y}/2/1_1.png"
    for backoff in (0, 10, 30, 60):
        time.sleep(backoff)
        _throttle()
        try:
            return Image.open(io.BytesIO(net.get(url, timeout=30, max_bytes=net.SMALL))).convert("RGBA")
        except RuntimeError as ex:
            if "HTTP 429" not in str(ex):
                raise
    raise RuntimeError(f"RainViewer kept answering 429 for {url}")


def render_frame(host, path, zoom=ZOOM, size=(proj.W, proj.H)):
    n = 2 ** zoom
    world = TILE * n
    left, top, right, bottom = proj.mercator_crop_box(world)
    ty0, ty1 = int(top // TILE), int((bottom - 1e-6) // TILE)
    strip = Image.new("RGBA", (world, (ty1 - ty0 + 1) * TILE), (0, 0, 0, 0))
    jobs = [(x, y) for y in range(ty0, ty1 + 1) for x in range(n)]
    with ThreadPoolExecutor(4) as ex:
        for (x, y), im in zip(jobs, ex.map(lambda xy: _tile(host, path, zoom, *xy), jobs)):
            strip.paste(im, (x * TILE, (y - ty0) * TILE))
    box = (0, round(top - ty0 * TILE), world, round(bottom - ty0 * TILE))
    return strip.crop(box).convert("RGBa").resize(size, Image.LANCZOS).convert("RGBA")


def _sync_frames():
    """Render any frame RainViewer lists that we do not have yet; drop old ones. Returns
    (frames sorted by time, the newest frame's full-resolution image); the image is read under
    the lock, so it is the one that belongs to frames[-1]."""
    meta = net.get_json(API, timeout=30)
    past = meta["radar"]["past"]
    with _lock:
        for f in past:
            if f["path"] not in _frames:
                _frames[f["path"]] = (float(f["time"]),
                                      render_frame(meta["host"], f["path"], ANIM_ZOOM, ANIM_SIZE))
        if _latest.get("path") != past[-1]["path"]:
            _latest.update(path=past[-1]["path"], image=render_frame(meta["host"], past[-1]["path"]))
        keep = {f["path"] for f in past}
        for p in list(_frames):
            if p not in keep:
                del _frames[p]
        return sorted(_frames.items(), key=lambda kv: kv[1][0]), _latest["image"]


def radar(state):
    frames, image = _sync_frames()
    path, (t, _) = frames[-1]
    if state.get("path") == path:
        raise Unchanged(path)
    state["path"] = path
    return Update(t, image=image, legend=LEGEND)


def radar_anim(state):
    frames, _ = _sync_frames()
    if state.get("path") == frames[-1][0]:
        raise Unchanged(frames[-1][0])
    state["path"] = frames[-1][0]
    small = [{"t": t, "image": img} for _, (t, img) in frames]
    anim = {"type": "timelapse", "frame_ms": 200, "hold_ms": 1500, "frames": small}
    return Update(frames[-1][1][0], anim=anim, legend=LEGEND,
                  note=f"{len(small)} frames, {round((small[-1]['t'] - small[0]['t']) / 60)} min")


LAYERS = [
    Layer("precip-radar", "Rain and snow radar", "Weather", 600, "Weather data by RainViewer (rainviewer.com)", order=70, opacity=0.9, run=radar,
          check=120, latency=900),
    Layer("precip-radar-loop", "Rain and snow radar (loop)", "Weather", 600, "Weather data by RainViewer (rainviewer.com)", order=71, opacity=0.9,
          run=radar_anim, check=120, latency=900, heavy=True),
]
