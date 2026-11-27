"""Catalog layers the browser computes itself (no upstream fetch): they only need
a manifest entry so they appear in the menu, the status page and the coverage
check. The client keys its behaviour on the layer id / config.feature."""
import re
import time

from .. import net
from ..layer import Layer, Unchanged, Update

# NASA's official YouTube channel; its live_stream embed was the first choice, but
# YouTube no longer plays it ("This video is unavailable"). NASA's ISS streams embed
# fine by video id, and the ids change whenever NASA restarts a stream, so the
# engine reads the channel's Live tab every half hour. Two ISS streams:
#   hd   - Live High-Definition Views from the ISS: external Earth-view cameras.
#          The default.
#   live - Live Video from the ISS: crew cabin while on duty, else an Earth camera.
ISS_EMBED = "https://www.youtube.com/embed/live_stream?channel=UCLA_DiR1FfKNvjuUpBHmylQ&autoplay=1&mute=1"
NASA_STREAMS = "https://www.youtube.com/@NASA/streams"
ISS_STREAMS = {"hd": "Live High-Definition Views from the International Space Station",
               "live": "Live Video from the International Space Station"}
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"


def embed_url(vid):
    return f"https://www.youtube.com/embed/{vid}?autoplay=1&mute=1"


def iss_streams(state):
    html = net.get(NASA_STREAMS, timeout=30, max_bytes=net.SMALL, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.8"}).decode("utf-8", "replace")
    live = {}                                         # title -> video id, streams live right now
    for item in html.split('{"richItemRenderer":')[1:]:
        vid = re.search(r"i\.ytimg\.com/vi/([\w-]{11})/", item)
        title = re.search(r'"title":\{"content":"([^"]+)"', item)
        if vid and title and '"LIVE"' in item[:4000]:
            live.setdefault(title.group(1), vid.group(1))
    found = {}
    for key, prefix in ISS_STREAMS.items():
        vid = next((v for t, v in live.items() if t.startswith(prefix)), None)
        if vid:
            found[key] = vid
        else:
            # not listed live now: never republish the id we stored earlier as if it were current.
            # No id is guessed either: the display then plays the channel's own live embed (ISS_EMBED).
            state.pop(key, None)
    if not found:
        raise RuntimeError(f"no ISS stream on NASA's Live tab ({len(live)} live streams); the last known id is not republished")
    if all(state.get(k) == v for k, v in found.items()) and state.get("n") == len(found):
        raise Unchanged()
    state.update(found, n=len(found))
    streams = {k: {"title": ISS_STREAMS[k], "embed": embed_url(v)} for k, v in found.items()}
    return Update(time.time(), extra={"streams": streams, "embed": streams.get("hd", streams.get("live"))["embed"]},
                  note=", ".join(f"{k} {v}" for k, v in found.items()))


def client(lid, name, group, feature, credit="computed in the browser", uses=(), order=80, opacity=1.0, config=None):
    cfg = {"feature": feature, **(config or {})}
    return Layer(lid, name, group, 86400, credit, order=order, opacity=opacity, kind="client", uses=tuple(uses), config=cfg)


LAYERS = [
    client("lunar-phase", "Lunar phase", "Map", "moon_phase"),
    client("moon-subpoint", "Moon sub-point & terminator", "Map", "moon"),
    client("callsign-on-map", "Callsign on map", "Space & ham", "callsign"),
    client("center-on-home", "Center Projection (on home)", "Map", "center_home"),
    client("quake-ripples", "Earthquake ripples (animated)", "Hazards", "quake_ripples", credit="USGS", uses=("earthquakes",), order=61),
    client("quake-alerts", "Earthquake alert banners", "Hazards", "notify_quakes", credit="USGS", uses=("earthquakes",)),
    client("lightning-alerts", "Lightning alert banners", "Hazards", "notify_lightning", credit="NOAA GOES GLM", uses=("lightning-loop",)),
    Layer("iss-cameras", "ISS camera streams", "Orbits", 1800, "NASA", order=80, opacity=1.0, kind="client", run=iss_streams,
          config={"feature": "iss_video", "embed": ISS_EMBED}),
]
