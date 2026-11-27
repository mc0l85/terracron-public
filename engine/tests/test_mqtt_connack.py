"""A refused MQTT CONNACK closes the socket (python -m tests.test_mqtt_connack)."""
import socket
import sys
import threading

from tests._fakes import Checks

from terracron_engine.live import mqtt


def main():
    c = Checks()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def broker():
        conn, _ = srv.accept()
        conn.recv(4096)
        conn.sendall(b"\x20\x02\x00\x05")            # CONNACK, return code 5 = not authorised
        conn.settimeout(3)
        try:
            conn.recv(1)
        except OSError:
            pass
        conn.close()
    t = threading.Thread(target=broker, daemon=True)
    t.start()

    made = []
    real = socket.create_connection

    def spy(*a, **k):
        s = real(*a, **k)
        made.append(s)
        return s
    mqtt.socket.create_connection = spy
    sub = mqtt.Subscriber("127.0.0.1", port, ["t/#"], timeout=3)
    err = None
    try:
        sub.connect()
    except mqtt.MQTTError as ex:
        err = str(ex)
    finally:
        mqtt.socket.create_connection = real
    c.check("a refused CONNACK raises MQTTError", err is not None and "refused" in err, str(err))
    c.check("the socket was created", len(made) == 1)
    c.check("the socket is closed after the refusal", bool(made) and made[0].fileno() == -1,
            f"fileno={made[0].fileno() if made else None}")
    c.check("the subscriber holds no socket", sub.sock is None, str(sub.sock))
    srv.close()
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
