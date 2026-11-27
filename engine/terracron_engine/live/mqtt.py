"""Minimal MQTT 3.1.1 subscriber (stdlib only): connect, subscribe at QoS 0,
yield (topic, payload) for each PUBLISH, keep the session alive with pings.
Enough for a public read-only feed; no QoS 1/2 publishing, no retained state."""
import os
import socket
import ssl
import struct
import time

CONNECT, CONNACK, PUBLISH, SUBSCRIBE, SUBACK, PINGREQ, PINGRESP, DISCONNECT = 1, 2, 3, 8, 9, 12, 13, 14


class MQTTError(Exception):
    pass


def _str(s):
    b = s.encode()
    return struct.pack("!H", len(b)) + b


def _varlen(n):
    out = bytearray()
    while True:
        d, n = n % 128, n // 128
        out.append(d | (0x80 if n else 0))
        if not n:
            return bytes(out)


def packet(ptype, flags, body):
    return bytes([(ptype << 4) | flags]) + _varlen(len(body)) + body


def connect_packet(client_id, keepalive):
    return packet(CONNECT, 0, _str("MQTT") + bytes([4, 0x02]) + struct.pack("!H", keepalive) + _str(client_id))


def subscribe_packet(pid, topics):
    return packet(SUBSCRIBE, 0x02, struct.pack("!H", pid) + b"".join(_str(t) + b"\x00" for t in topics))


def publish_packet(topic, payload):
    """QoS 0 PUBLISH (used by the tests' fake broker)."""
    return packet(PUBLISH, 0, _str(topic) + payload)


def parse_publish(flags, body):
    """(topic, payload) from a PUBLISH body."""
    (tlen,) = struct.unpack_from("!H", body, 0)
    topic = body[2:2 + tlen].decode("utf-8", "replace")
    pos = 2 + tlen
    if (flags >> 1) & 3:                 # QoS 1/2 carry a packet id
        pos += 2
    return topic, body[pos:]


class Subscriber:
    def __init__(self, host, port, topics, tls=False, keepalive=60, timeout=30):
        self.host, self.port, self.topics, self.tls = host, port, list(topics), tls
        self.keepalive, self.timeout = keepalive, timeout
        self.sock = None
        self.buf = b""

    def _take_packet(self):
        """Remove and return one complete packet from the buffer, or None."""
        b = self.buf
        if len(b) < 2:
            return None
        mult, length, pos = 1, 0, 1
        while True:
            if pos >= len(b):
                return None
            d = b[pos]
            length += (d & 0x7F) * mult
            pos += 1
            if not d & 0x80:
                break
            mult *= 128
            if pos > 4:
                raise MQTTError("bad remaining length")
        if length > 1_000_000:
            raise MQTTError(f"packet too large ({length} bytes)")
        if len(b) < pos + length:
            return None
        self.buf = b[pos + length:]
        return b[0] >> 4, b[0] & 0x0F, b[pos:pos + length]

    def _read_packet(self):
        """Next packet; socket.timeout leaves a partial packet buffered for the next call."""
        while True:
            p = self._take_packet()
            if p:
                return p
            chunk = self.sock.recv(65536)
            if not chunk:
                raise MQTTError("connection closed by broker")
            self.buf += chunk

    def connect(self):
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        try:
            if self.tls:
                raw = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
            self.sock = raw
            self.sock.sendall(connect_packet("terracron-" + os.urandom(6).hex(), self.keepalive))
            ptype, _, body = self._read_packet()
            if ptype != CONNACK or len(body) < 2 or body[1] != 0:
                raise MQTTError(f"connect refused (type {ptype}, code {body[1] if len(body) > 1 else '?'})")
            self.sock.sendall(subscribe_packet(1, self.topics))
        except BaseException:              # a refused or failed handshake must not leak the socket
            try:
                raw.close()
            finally:
                self.sock = None
            raise

    def messages(self, stop):
        """Yield (topic, payload bytes) until `stop` (threading.Event) is set or the link fails."""
        if self.sock is None:
            self.connect()
        self.sock.settimeout(1.0)
        last_tx = last_rx = time.time()
        try:
            while not stop.is_set():
                now = time.time()
                if now - last_tx > self.keepalive / 2:
                    self.sock.sendall(packet(PINGREQ, 0, b""))
                    last_tx = now
                if now - last_rx > self.keepalive * 1.5:
                    raise MQTTError("broker silent")
                try:
                    ptype, flags, body = self._read_packet()
                except socket.timeout:
                    continue
                last_rx = time.time()
                if ptype == PUBLISH:
                    yield parse_publish(flags, body)
                elif ptype == SUBACK:
                    if 0x80 in body[2:]:
                        raise MQTTError("subscription refused")
        finally:
            self.close()

    def close(self):
        if self.sock is not None:
            try:
                self.sock.sendall(packet(DISCONNECT, 0, b""))
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
