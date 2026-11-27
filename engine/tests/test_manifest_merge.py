"""`once` and the running service both write the manifest (python -m tests.test_manifest_merge):
neither loses the other's layer updates."""
import sys
import threading
import time

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import __main__ as eng_mod
from terracron_engine import store
from terracron_engine.layer import Layer, Update


def mk(lid, tag):
    return Layer(lid, lid, "Map", 300, "x", run=lambda st: Update(time.time(), points=[{"lat": 0, "lon": 0, "label": tag[0]}]))


def disk_label(lid):
    e = store.read_manifest()["layers"].get(lid, {})
    return (e.get("status") or {}).get("note")


def migration(c):
    """A manifest written under the old catalog numbers is carried over to the slugs."""
    old = {"layers": {"1190": {"id": "1190", "image": "layers/img/abc.webp", "status": {"fetched": 5.0, "note": "kept"}},
                      "9999": {"id": "9999"}},
           "soak": {"since": 123.0, "layers": ["1190"], "rule": eng_mod.SOAK_RULE, "worst": {"1190": 0.5}, "stale_min": {}, "late_min": {}}}
    store.write_manifest(old)
    e = eng_mod.Engine([mk("precip-radar", "r")])
    got = e.man["layers"]
    c.check("legacy manifest: the entry moves to its slug with its image and status",
            list(got) == ["precip-radar"] and got["precip-radar"]["image"] == "layers/img/abc.webp"
            and got["precip-radar"]["status"]["note"] == "kept" and got["precip-radar"]["id"] == "precip-radar", str(got))
    c.check("legacy manifest: an unknown id is dropped", "9999" not in got)
    c.check("legacy manifest: the 48 h soak continues under the slugs",
            e.man["soak"]["since"] == 123.0 and e.man["soak"]["worst"] == {"precip-radar": 0.5}, str(e.man["soak"]))
    e.publish()
    c.check("legacy manifest: the next write replaces the numeric key on disk", list(store.read_manifest()["layers"]) == ["precip-radar"],
            str(list(store.read_manifest()["layers"])))


def main():
    c = Checks()
    migration(c)
    la, lb = mk("A", "a"), mk("B", "b")
    service = eng_mod.Engine([la, lb])
    service.publish()
    once = eng_mod.Engine([la, lb])                    # a `once B` run in another shell, started from the same disk state

    once.man["layers"]["B"]["status"].update(fetched=2000.0, note="B from once")
    once.publish(only={"B"})
    service.man["layers"]["A"]["status"].update(fetched=3000.0, note="A from service")
    service.publish()                                  # the service's periodic full write
    c.check("the service's full write keeps the layer `once` just updated", disk_label("B") == "B from once", str(disk_label("B")))
    c.check("the service's own update is on disk", disk_label("A") == "A from service", str(disk_label("A")))
    c.check("the service adopted the newer entry", service.man["layers"]["B"]["status"].get("note") == "B from once")

    service.man["layers"]["B"]["status"].update(fetched=4000.0, note="B newer in service")
    service.publish()
    c.check("a newer in-memory entry still wins", disk_label("B") == "B newer in service", str(disk_label("B")))

    # concurrent writers: each keeps updating its own layer; the final disk state has both finals
    stop = threading.Event()
    errs = []

    def writer(eng, lid, only):
        try:
            for i in range(150):
                with eng.lock:
                    eng.man["layers"][lid]["status"].update(fetched=10000.0 + i, note=f"{lid}{i}")
                eng.publish(only=only)
        except Exception as ex:
            errs.append(repr(ex))
    t1 = threading.Thread(target=writer, args=(service, "A", None))
    t2 = threading.Thread(target=writer, args=(once, "B", {"B"}))
    t1.start(); t2.start(); t1.join(); t2.join()
    service.publish()
    c.check("no writer crashed", not errs, errs[0] if errs else "")
    c.check("after racing writers both layers' last updates are on disk", disk_label("A") == "A149" and disk_label("B") == "B149",
            f"{disk_label('A')} {disk_label('B')}")
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
