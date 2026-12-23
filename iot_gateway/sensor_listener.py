"""Receive-only MQTT 3.1.1 listener, so the PC version needs no separate broker.

Sensors connect and publish exactly as they do to Mosquitto on the edge device (same topic, payload,
QoS 0-2). Nothing is forwarded to other clients: subscriptions are refused. A message is acknowledged
only after the handler returned, i.e. after it was stored.
"""

import hashlib
import hmac
import json
import logging
import re
import secrets
import socket
import socketserver
import struct
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from system_monitor.fileutil import replace_file

logger = logging.getLogger("edgesentinel.sensors")

SENSOR_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
SENSOR_TOPIC = "edgesentinel/sensor/{}/data"
MAX_PACKET = 16 * 1024
MAX_CONNECTIONS = 64
CONNECT_TIMEOUT_SEC = 10.0
IDLE_TIMEOUT_SEC = 3600.0  # for clients that turned keepalive off
AUTH_FAIL_DELAY_SEC = 1.0
MAX_PENDING_QOS2 = 100

CONNECT, CONNACK, PUBLISH, PUBACK, PUBREC, PUBREL, PUBCOMP = 1, 2, 3, 4, 5, 6, 7
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK, PINGREQ, PINGRESP, DISCONNECT = 8, 9, 10, 11, 12, 13, 14


class ProtocolError(Exception):
    """Malformed or unsupported traffic; the connection is closed."""


class SensorUsers:
    """Sensor accounts for LAN connections: user name = sensor id, password stored only as a hash."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._users: Dict[str, Dict[str, str]] = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._users = {k: v for k, v in data["users"].items() if SENSOR_ID_RE.fullmatch(k)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.error("Cannot read %s; LAN sensors must be registered again: %s", self.path, exc)

    @staticmethod
    def _hash(password: str, salt: str) -> str:
        return hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()

    def _save(self, users: Dict[str, Dict[str, str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"users": users}, indent=1), encoding="utf-8")
        replace_file(tmp, self.path)
        self._users = users

    def names(self) -> List[str]:
        return sorted(self._users)

    def add(self, sensor_id: str) -> str:
        """Register (or re-register) a sensor and return its new password, which is not kept."""
        if not isinstance(sensor_id, str) or not SENSOR_ID_RE.fullmatch(sensor_id):
            raise ValueError("센서 이름은 영문, 숫자, _, - 만 써서 32자까지 가능합니다.")
        password = secrets.token_urlsafe(12)
        salt = secrets.token_hex(16)
        with self._lock:
            self._save({**self._users, sensor_id: {"salt": salt, "hash": self._hash(password, salt)}})
        return password

    def remove(self, sensor_id: str) -> None:
        with self._lock:
            self._save({k: v for k, v in self._users.items() if k != sensor_id})

    def current(self, sensor_id: str) -> Optional[Dict[str, str]]:
        return self._users.get(sensor_id)

    def verify(self, sensor_id: Optional[str], password: Optional[str]) -> bool:
        user = self._users.get(sensor_id or "")
        if user is None or password is None:
            return False
        return hmac.compare_digest(self._hash(password, user["salt"]), user["hash"])


class _Reader:
    """Cursor over one packet body."""

    def __init__(self, data: bytes) -> None:
        self.data, self.pos = data, 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ProtocolError("truncated packet")
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def u16(self) -> int:
        return struct.unpack(">H", self.take(2))[0]

    def binary(self) -> bytes:
        return self.take(self.u16())

    def text(self) -> str:
        try:
            return self.binary().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("invalid text") from exc


class _Connection(socketserver.BaseRequestHandler):
    server: "_Server"

    def _recv(self, n: int) -> bytes:
        # The deadline covers the whole packet, so a client cannot hold a slot by dripping bytes.
        out = b""
        while len(out) < n:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            self.request.settimeout(left)
            chunk = self.request.recv(n - len(out))
            if not chunk:
                raise ConnectionError("closed")
            out += chunk
        return out

    def _packet(self) -> Tuple[int, int, _Reader]:
        self.deadline = time.monotonic() + self.idle_timeout
        first = self._recv(1)[0]
        if not self.connected and first != CONNECT << 4:
            raise ProtocolError("first packet is not CONNECT")
        length = shift = 0
        while True:
            byte = self._recv(1)[0]
            length |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
            if shift > 21:
                raise ProtocolError("bad length")
        if length > MAX_PACKET:
            raise ProtocolError(f"packet too large ({length} bytes)")
        return first >> 4, first & 0x0F, _Reader(self._recv(length))

    def _send(self, kind: int, body: bytes = b"", flags: int = 0) -> None:
        self.request.sendall(bytes([kind << 4 | flags, len(body)]) + body)

    def handle(self) -> None:
        self.idle_timeout = CONNECT_TIMEOUT_SEC
        self.connected = False
        self.user: Optional[str] = None
        self.account: Optional[Dict[str, str]] = None
        self.qos2: Set[int] = set()
        self.denied_logged = False
        peer = self.client_address[0]
        try:
            if not self._connect(peer):
                return
            while self._step():
                pass
        except ProtocolError as exc:
            logger.warning("Closed sensor connection from %s: %s", peer, exc)
        except (OSError, TimeoutError):
            pass  # sensor went away; the dashboard shows it as not responding

    def _connect(self, peer: str) -> bool:
        _, _, r = self._packet()
        name, level = r.text(), r.take(1)[0]
        if (name, level) not in (("MQTT", 4), ("MQIsdp", 3)):
            self._send(CONNACK, b"\x00\x01")
            raise ProtocolError(f"unsupported protocol {name!r} level {level} (use MQTT 3.1.1)")
        flags, keepalive = r.take(1)[0], r.u16()
        r.text()  # client id
        if flags & 0x04:  # last will: read past it, nobody could receive it
            r.text()
            r.binary()
        username = r.text() if flags & 0x80 else None
        password = r.binary().decode("utf-8", errors="replace") if flags & 0x40 else None
        if self.server.users is not None:
            if not self.server.users.verify(username, password):
                logger.warning("Refused sensor login from %s (name=%r)", peer, username)
                time.sleep(AUTH_FAIL_DELAY_SEC)
                self._send(CONNACK, b"\x00\x05")
                return False
            self.user = username
            self.account = self.server.users.current(username)
        self.idle_timeout = keepalive * 1.5 if keepalive else IDLE_TIMEOUT_SEC
        self.connected = True
        self._send(CONNACK, b"\x00\x00")
        return True

    def _step(self) -> bool:
        kind, flags, r = self._packet()
        # Deleting or re-registering a sensor also ends its open connection.
        if self.user is not None and self.server.users.current(self.user) is not self.account:
            return False
        if kind == PUBLISH:
            self._publish(flags, r)
        elif kind == PUBREL:
            packet_id = r.u16()
            self.qos2.discard(packet_id)
            self._send(PUBCOMP, struct.pack(">H", packet_id))
        elif kind == PINGREQ:
            self._send(PINGRESP)
        elif kind == SUBSCRIBE:
            packet_id, refused = r.u16(), 0
            while r.pos < len(r.data):
                r.text()
                r.take(1)
                refused += 1
            if refused > 100:
                raise ProtocolError("too many subscriptions")
            self._send(SUBACK, struct.pack(">H", packet_id) + b"\x80" * refused)
        elif kind == UNSUBSCRIBE:
            self._send(UNSUBACK, struct.pack(">H", r.u16()))
        elif kind == DISCONNECT:
            return False
        else:
            raise ProtocolError(f"unexpected packet type {kind}")
        return True

    def _publish(self, flags: int, r: _Reader) -> None:
        qos = flags >> 1 & 0x03
        if qos == 3:
            raise ProtocolError("bad QoS")
        topic = r.text()
        packet_id = r.u16() if qos else 0
        if not (qos == 2 and packet_id in self.qos2):
            if self.user is not None and topic != SENSOR_TOPIC.format(self.user):
                # Like Mosquitto: acknowledged but dropped.
                if not self.denied_logged:
                    self.denied_logged = True
                    logger.warning("Dropped message of sensor %s on foreign topic %r", self.user, topic)
            else:
                self.server.on_message(topic, r.data[r.pos:].decode("utf-8", errors="replace"))
        if qos == 1:
            self._send(PUBACK, struct.pack(">H", packet_id))
        elif qos == 2:
            self.qos2.add(packet_id)
            if len(self.qos2) > MAX_PENDING_QOS2:
                raise ProtocolError("too many unfinished QoS 2 messages")
            self._send(PUBREC, struct.pack(">H", packet_id))


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, address: Tuple[str, int], on_message: Callable[[str, str], Any], users) -> None:
        self.on_message = on_message
        self.users = users
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._open: Set[socket.socket] = set()
        self._open_lock = threading.Lock()
        super().__init__(address, _Connection)

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: never share the port
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        super().server_bind()

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        with self._open_lock:
            self._open.add(request)
        try:
            super().process_request(request, client_address)
        except Exception:
            self._release(request)
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(request)

    def _release(self, request) -> None:
        with self._open_lock:
            self._open.discard(request)
        self._slots.release()

    def handle_error(self, request, client_address) -> None:
        logger.exception("Sensor connection from %s failed", client_address[0])

    def close_all(self) -> None:
        self.shutdown()
        self.server_close()
        with self._open_lock:
            for conn in self._open:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class SensorListener:
    """One listening port. ``users=None`` accepts everyone, so use that only for 127.0.0.1."""

    def __init__(self, host: str, port: int, on_message: Callable[[str, str], Any], users: Optional[SensorUsers] = None):
        if users is None and host != "127.0.0.1":
            raise ValueError("a listener without accounts must stay on 127.0.0.1")
        self._server = _Server((host, port), on_message, users)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, name=f"sensors-{self.port}", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.close_all()
        self._thread.join(timeout=3.0)
