"""Live (event-stream) layers: the engine does not render them. Their items come
from the live bus (terracron_engine/live, SSE at /live/stream — docs/LIVE-API.md) and
the client draws them. `cadence` is the longest normal gap between events, so
the status page flags a feed that has gone silent (overdue after Layer.budget():
2 x cadence + latency); a collector that needs a callsign reports "idle" instead of data."""
from ..layer import Layer

LIVE = {"stream": "/live/stream", "snapshot": "/live/snapshot"}

LAYERS = [
    Layer("ft8", "FT8 reception reports", "Space & ham", cadence=60, order=58, opacity=1.0, kind="live",
          credit="PSKReporter (pskreporter.info), live feed via mqtt.pskreporter.info",
          config={**LIVE, "window_s": 1800}),
    Layer("wspr", "WSPR", "Space & ham", cadence=300, latency=600, order=59, opacity=1.0, kind="live",
          credit="WSPR.live (wsprnet.org spots)", config={**LIVE, "window_s": 1800}),
    Layer("dx-spots", "DX cluster spots", "Space & ham", cadence=300, order=57, opacity=1.0, kind="live",
          credit="DX cluster (NC7J / VE7CC nodes) / Reverse Beacon Network; locations: cty.dat (country-files.com)",
          config={**LIVE, "window_s": 1800}),
    Layer("pota", "Park activators (POTA)", "Space & ham", cadence=900, order=61, opacity=1.0, kind="live",
          credit="Parks on the Air (pota.app)", config={**LIVE, "window_s": 1800}),
    Layer("sota", "Summit activators (SOTA)", "Space & ham", cadence=1800, order=61, opacity=1.0, kind="live",
          credit="Summits on the Air (sota.org.uk)", config={**LIVE, "window_s": 1800}),
    # nws-alerts: data_time is the last good poll (the feed's own "updated" stamp only moves when the alert set
    # changes, so a quiet spell of up to 12 min in 17 days read as "late" with a healthy collector)
    Layer("nws-alerts", "NWS alerts", "Hazards", cadence=300, order=60, opacity=0.9, kind="live",
          credit="NOAA National Weather Service (api.weather.gov)", config={**LIVE, "window_s": None}),
]
