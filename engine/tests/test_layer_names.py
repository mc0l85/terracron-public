"""Layer display names (python -m tests.test_layer_names): our own plain descriptions, ids unchanged.
Reads the layer sources as text, so it needs none of the heavy imports (h5py, pygrib)."""
import hashlib
import re
import sys
from pathlib import Path

LAYERS = Path(__file__).resolve().parent.parent / "terracron_engine" / "layers"
WANT = {  # id -> display name
    "worst-air-cities": "Worst-air cities", "air-pollutants": "Air pollutants", "amateur-satellites": "Amateur satellites",
    "maidenhead-grid": "Maidenhead grid", "moon-subpoint": "Moon sub-point & terminator",
    "flights-by-airline": "Flights by airline", "power-plants": "Power plants", "aurora-forecast": "Aurora forecast (OVATION)",
    "callsign-on-map": "Callsign on map", "nws-alerts": "NWS alerts", "cq-itu-zones": "CQ / ITU zones",
    # renamed: none of these equals a third-party catalog name
    "forecast-fields": "Forecast fields (pick one)",
    "aircraft-adsb": "Aircraft in flight (ADS-B)",
    "lunar-phase": "Lunar phase",
    "city-air-quality": "City air-quality readings",
    "iss-cameras": "ISS camera streams",
    "quake-ripples": "Earthquake ripples (animated)",
    "precip-radar": "Rain and snow radar",
    "precip-radar-loop": "Rain and snow radar (loop)",
    "lightning-loop": "Lightning flashes (loop)",
    "wind-streamlines": "Wind flow streamlines",
    "lightning-flashes": "Recent lightning flashes",
    "relative-humidity": "Relative humidity",
    "air-quality-index": "Air quality index map",
    "surface-visibility": "Surface visibility forecast",
    "high-altitude-wind": "High-altitude wind speed",
    "wind-speed-10m": "10 m wind speed",
    "wave-height": "Significant wave height",
    "tide-level": "Predicted tide level",
    "ocean-currents": "Ocean current flow",
    "sea-surface-temp": "Sea-surface temperature",
    "satellite-water-vapor": "Satellite water-vapor imagery",
    "cyclones-fronts": "Tropical cyclones and fronts",
    "ft8": "FT8 reception reports",
    "dx-spots": "DX cluster spots",
    "pota": "Park activators (POTA)",
    "sota": "Summit activators (SOTA)",
    "quake-alerts": "Earthquake alert banners",
    "lightning-alerts": "Lightning alert banners",
    "iss-orbit": "ISS orbit track",
    "hubble-orbit": "Hubble telescope orbit track",
    "css-orbit": "Chinese space station orbit track",
    "hf-absorption": "HF radio absorption (D-region)",
    "population-density": "People per square mile", "shipping-lanes": "Ship traffic density (AIS)",
    "airline-routes": "Airline route network",
}
# sha256 of each retired third-party display name, lower-cased (the names themselves are not stored here).
# Two entries are the quoted form of a name, so their digests are taken with the double quotes included.
OLD = {
    "d29fc66d40e18f345ad74dc0f944a309fe288c57a18c6871f62dc96ec74f2715",
    "be42105d4a4794da9b7cd8339bba3eb81a63a729976195595bacd80bcf058c83",
    "c80fb94b22fda1dd5da76122e4c7a46a02c4508bacd04843dc56f4f81dd88ab1",
    "5332184d928b2bac4c2d588c65f833d90227b7e3307dd1f821a30dc28502e296",
    "3dec9d8fdfb4434f043d8f155a2f3732a7039e39348157bbc136f3694e31e77e",
    "143754809766f0e45489a858d400785ec8d50b8e5a507541b26a13362003cfff",
    "50029f7df59b3a0e67e8d79915eca1430a47f764a1f29aa12b9bd645197f5757",
    "7f3bbb6d0791576fe97a066c914d2e1c12a375b78a842b7378b25b86c36482cb",
    "4a4a95fd59366f613666ff0d534134d3ddf60581d157b83301e5eb28dcefed13",
    "65fcc6330417ceabfb3907cb9934b60722f3b1e981dac881f378e46c8b59f9f7",
    "b30fea852edafcd867ad912079b5ea36af81e5874e18f3dddb0e8dc77defbd31",
    "4f3781c3bf999cc94f77141d3038e6cebdd6504524cdadae7f9765523dd51301",
    "0125898107075f40b024e82d6dcc5ad30ca2e3fa93a01308a79f6e94d8a7b878",
    "aa229afa7275217ece65a08517751ccf3ad6c5ee0c8831a7c9dcab636707729c",
    "9f98e8798dfeaa7617842b6c6f27fca3716db5236cc7a15c324e06042bbd5ef2",
    "6109113036e878c87136cc78ec5631639a58eab262b8567dac5e267eea895c60",
}
# every string literal in a layer source: double-quoted or single-quoted, on one line
STR_LIT = re.compile(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'')


def digest(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def main():
    bad = []
    srcs = {p.name: p.read_text() for p in sorted(LAYERS.glob("*.py"))}
    src = "\n".join(srcs.values())
    for i, name in WANT.items():
        # Layer("id", "name", ...) / client("id", "name", ...) / {"id": "id", "name": "name"
        pat = rf'"{i}",\s*"{re.escape(name)}"|"id": "{i}",\s*"name": "{re.escape(name)}"'
        if not re.search(pat, src):
            bad.append(f"id {i} is not named {name!r}")
    for fname, text in srcs.items():
        for m in STR_LIT.finditer(text):
            lit = (m.group(1) if m.group(1) is not None else m.group(2)).lower()
            # bare form catches a plain name; the double-quoted form catches the quoted entries
            hit = {digest(lit), digest('"' + lit + '"')} & OLD
            if hit:
                bad.append(f"old display name still present (hash {min(hit)[:8]}) in {fname}")
    for b in bad:
        print("FAIL", b)
    print("PASS" if not bad else "FAILED", f"({len(WANT)} names checked)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
