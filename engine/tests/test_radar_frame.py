"""radar() publishes a frame's image together with that frame's time (python -m tests.test_radar_frame),
even when another job replaces the cached newest frame the moment the lock is released."""
import sys
import threading

from PIL import Image

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import net
from terracron_engine.layers import radar

A, B = (255, 0, 0, 255), (0, 0, 255, 255)


class SwapAfterRelease:
    """Stands in for radar._lock; the first time it is released, 'another thread' installs frame B."""
    def __init__(self):
        self.real = threading.Lock()
        self.swapped = False

    def __enter__(self):
        self.real.acquire()
        return self

    def __exit__(self, *a):
        self.real.release()
        if not self.swapped:
            self.swapped = True
            radar._latest.update(path="/B", image=Image.new("RGBA", (2, 2), B))
        return False


def main():
    c = Checks()
    real = (net.get_json, radar.render_frame, radar._lock)
    net.get_json = lambda url, timeout=30: {"host": "h", "radar": {"past": [{"path": "/A", "time": 1000}]}}
    radar.render_frame = lambda host, path, *a, **k: Image.new("RGBA", (2, 2), A if path == "/A" else B)
    radar._lock = SwapAfterRelease()
    radar._frames.clear()
    radar._latest.clear()
    try:
        up = radar.radar({})
    finally:
        net.get_json, radar.render_frame, radar._lock = real
    c.check("the update is for frame A (time 1000)", up.data_time == 1000.0, str(up.data_time))
    c.check("its image is frame A's, not the newer frame B swapped in meanwhile",
            up.image.getpixel((0, 0)) == A, str(up.image.getpixel((0, 0))))
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
