#!/usr/bin/env python3
"""The one table of open-data map styles, and where build_assets.py picks each of them up.

Every style leaves, under <open-basemap> (build/open-basemap):

  <style>/parts.json + <part>.webp               the world map in switchable parts
  <zoom folder>/zooms.json + <REGION>.webp       its 13 regional zoom maps

Oceanic is drawn by tools/open_basemap.py (world) and tools/open_zoom.py (regional maps),
Topographical and Geopolitical by tools/open_styles.py, Human by tools/open_human.py and
Ham radio by tools/open_ham.py. OPEN_STYLES is the single list of them (order = the style
picker's order); problems() says what is not built, register_modes / register_zoom add the
built styles to the "open" art set ("Earth View") and to each zoom region, so the web client
lists them in its style picker. A style that is missing or incomplete stops the build: a
sets.json that quietly lacks a style (or has a map that 404s) is worse than no sets.json.
Kept free of numpy and the drawing code: build_assets imports it.
"""
import json
import shutil
from pathlib import Path

CREDIT_OCEANIC = "Natural Earth; NOAA ETOPO 2022; time zones: timezone-boundary-builder, © OpenStreetMap contributors"
CREDIT_TOPOGRAPHICAL = "Natural Earth; NOAA ETOPO 2022"
CREDIT_GEOPOLITICAL = "Natural Earth"
CREDIT_HUMAN = "Natural Earth; population density: GPW v4 (CIESIN, Columbia University / NASA SEDAC), CC BY 4.0; NOAA ETOPO 2022"
CREDIT_HAM = ("Natural Earth; NOAA ETOPO 2022; prefixes: cty.dat by AD1C (country-files.com, MIT); "
              "zones: HB9HIL/hamradio-zones-geojson (MIT)")

# (style id, label in the style picker, credit line shown while it is the chosen map,
#  folder of its regional maps under the open-basemap folder)
OPEN_STYLES = [
    ("oceanic", "Oceanic", CREDIT_OCEANIC, "zoom"),
    ("topographical", "Topographical", CREDIT_TOPOGRAPHICAL, "topographical-zoom"),
    ("geopolitical", "Geopolitical", CREDIT_GEOPOLITICAL, "geopolitical-zoom"),
    ("human", "Human", CREDIT_HUMAN, "human/zoom"),
    ("ham", "Ham radio", CREDIT_HAM, "ham/zoom"),
]


def tools_for(style):
    """(tool that draws the world map, tool that draws the regional maps) of a style"""
    if style == "oceanic":
        return "tools/open_basemap.py", "tools/open_zoom.py"
    if style in ("topographical", "geopolitical"):
        return (f"tools/open_styles.py --style {style}",) * 2
    return (f"tools/open_{style}.py",) * 2


def _world_problem(root, style):
    """why the world map of `style` cannot be used, or None"""
    tool = tools_for(style)[0]
    man = Path(root) / style / "parts.json"
    if not man.is_file():
        return f"{style}: world map not built ({man} is missing); run {tool}"
    parts = json.loads(man.read_text())["parts"]
    if not parts:
        return f"{style}: {man} lists no parts; run {tool} again"
    gone = [p["url"] for p in parts if not (Path(root) / style / p["url"]).is_file()]
    if gone:
        return f"{style}: parts.json lists files that are missing in {Path(root) / style}: {', '.join(gone)}; run {tool} again"
    return None


def _zoom_problem(root, style, folder, zids):
    """why the regional maps of `style` cannot be used for the regions `zids`, or None"""
    tool = tools_for(style)[1]
    zman = Path(root) / folder / "zooms.json"
    if not zman.is_file():
        return f"{style}: regional maps not built ({zman} is missing); run {tool}"
    have = json.loads(zman.read_text()).get("zooms", {})
    gone = [zid for zid in zids if zid not in have or not (Path(root) / folder / f"{zid}.webp").is_file()]
    if gone:
        return f"{style}: regional maps missing in {Path(root) / folder}: {', '.join(gone)}; run {tool} again (no --only)"
    return None


def problems(root, zoom_ids):
    """What is missing or incomplete under `root` for each open style, each with the tool that
    draws it. An empty list means every style has its world map in parts and a regional map
    for every id in `zoom_ids`."""
    out = []
    for style, _, _, folder in OPEN_STYLES:
        for p in (_world_problem(root, style), _zoom_problem(root, style, folder, zoom_ids)):
            if p:
                out.append(p)
    return out


def register_modes(modes, out, open_basemaps, asset_url):
    """add each style's world map to `modes` (the open set's mode table); copies its part
    images under <out>/basemaps/open/<style>/. Returns the ids added. A style that is not
    drawn, or drawn only in part, raises RuntimeError naming the tool to run."""
    added = []
    for style, label, credit, _ in OPEN_STYLES:
        problem = _world_problem(open_basemaps, style)
        if problem:
            raise RuntimeError(f"open style {problem}")
        parts = json.loads((Path(open_basemaps) / style / "parts.json").read_text())["parts"]
        dest = Path(out) / f"basemaps/open/{style}"
        dest.mkdir(parents=True, exist_ok=True)
        for part in parts:
            shutil.copyfile(Path(open_basemaps) / style / part["url"], dest / part["url"])
            part["url"] = asset_url(dest / part["url"])
        modes[style] = {"label": label, "url": parts[0]["url"], "parts": parts, "credit": credit}
        print("open", style, len(parts), "parts")
        added.append(style)
    return added


def register_zoom(z, zid, modes, out, open_basemaps, asset_url, zoom_extent):
    """add each registered style's regional map for zoom region `zid` to z["maps"]["open"].
    Every registered style must have a map for every region: a missing one raises RuntimeError."""
    for style, label, credit, folder in OPEN_STYLES:
        if style not in modes:
            continue
        problem = _zoom_problem(open_basemaps, style, folder, [zid])
        if problem:
            raise RuntimeError(f"open style {problem}")
        entry = json.loads((Path(open_basemaps) / folder / "zooms.json").read_text())["zooms"][zid]
        vp = entry.get("viewport") if isinstance(entry, dict) else None
        if not (isinstance(vp, list) and len(vp) == 4 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in vp)):
            raise ValueError(f"open {style} zoom map {zid}: viewport must be four numbers")
        dest = Path(out) / f"zoom/open/{zid}-{style}.webp"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(open_basemaps) / folder / f"{zid}.webp", dest)
        z["maps"]["open"][style] = {"url": asset_url(dest), "extent": zoom_extent(vp)}
