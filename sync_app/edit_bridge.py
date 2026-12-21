"""Single-purpose, same-machine link for the existing file:// catalogue. No web site, file serving or proxy."""

import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from storage import jstr

ROUTE = "/v1/save-asset"
LIMIT = 6144


class Ticket:
    """Pass a request to the single GUI-side writer. The HTTP handler cannot mutate data."""

    def __init__(self, payload, callback=None):
        self.payload = payload
        self.notice = threading.Event()
        self.lock = threading.Lock()
        self.claimed = False
        self.callback = callback
        self.answer = None

    def claim(self):
        with self.lock:
            if self.answer is not None or self.claimed:
                return False
            self.claimed = True
            return True

    def finish(self, answer):
        with self.lock:
            if self.answer is not None:
                return
            self.answer = answer
            self.notice.set()
        if self.callback:
            self.callback(answer)

    def wait(self, closed):
        end = time.monotonic() + 8
        while not self.notice.wait(0.2):
            with self.lock:
                if (
                    self.answer is None
                    and not self.claimed
                    and (time.monotonic() > end or closed.is_set())
                ):
                    self.answer = {"ok": False, "code": "CLOSED" if closed.is_set() else "EDIT_BUSY"}
                    self.notice.set()
                if time.monotonic() > end + 180:
                    return {"ok": False, "code": "UNCERTAIN"}
        return self.answer


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer.server_bind can do reverse DNS. This server never needs it.
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]

    def verify_request(self, request, client_address):
        return client_address[0] == "127.0.0.1"

    def handle_error(self, *args):
        pass


class ClientRequest(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def log_message(self, *args):
        pass

    def log_error(self, *args):
        pass

    def send_error(self, code, *args, **kw):
        self.reply(400)

    def reply(self, status, body=None, cors=False):
        raw = jstr(body).encode("utf8") if body is not None else b""
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "null")
            self.send_header("Vary", "Origin")
            if status == 204:
                self.send_header("Access-Control-Allow-Methods", "POST")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Catalog-Session")
                self.send_header("Access-Control-Max-Age", "30")
                if self.headers.get("Access-Control-Request-Private-Network") == "true":
                    self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def permitted(self):
        bridge = self.server.bridge
        return (
            not bridge.closed.is_set()
            and self.path == ROUTE
            and self.headers.get_all("Host") == ["127.0.0.1:" + str(bridge.port)]
            and self.headers.get_all("Origin") == ["null"]
            and not self.headers.get_all("Transfer-Encoding")
        )

    def do_GET(self):
        self.reply(405)

    def do_OPTIONS(self):
        headers = set(
            t.strip().lower() for t in self.headers.get("Access-Control-Request-Headers", "").split(",")
        )
        if (
            not self.permitted()
            or self.headers.get("Access-Control-Request-Method") != "POST"
            or headers != {"content-type", "x-catalog-session"}
        ):
            return self.reply(403)
        self.reply(204, cors=True)

    def do_POST(self):
        b = self.server.bridge
        if not self.permitted():
            return self.reply(403)
        auth = self.headers.get_all("X-Catalog-Session") or []
        if len(auth) != 1 or not auth[0].isascii() or not secrets.compare_digest(auth[0], b.session):
            return self.reply(403, {"ok": False, "code": "SESSION"}, True)
        sizes = self.headers.get_all("Content-Length") or []
        if (
            len(sizes) != 1
            or not sizes[0].isdecimal()
            or len(sizes[0]) > 5
            or not 1 <= int(sizes[0]) <= LIMIT
            or self.headers.get_content_type() != "application/json"
        ):
            return self.reply(400, {"ok": False, "code": "BAD_EDIT"}, True)
        try:
            raw = self.rfile.read(int(sizes[0]))
            payload = json.loads(raw.decode("utf8"))
            if not isinstance(payload, dict) or set(payload) != {
                "id",
                "target",
                "revision",
                "name",
                "path",
            }:
                raise ValueError()
            if not all(
                isinstance(k, str) and len(k) <= 1024 and k.encode("utf8") for k in payload.values()
            ):
                raise ValueError()
        except (ValueError, TypeError, RecursionError, UnicodeError):
            return self.reply(400, {"ok": False, "code": "BAD_EDIT"}, True)
        if not b.saving.acquire(False):
            return self.reply(409, {"ok": False, "code": "EDIT_BUSY"}, True)
        try:
            task = Ticket(payload)
            b.inbox.put(("request", task))
            answer = task.wait(b.closed)
            self.reply(200, answer, True)
        finally:
            b.saving.release()


class EditBridge:
    def __init__(self, inbox):
        self.closed = threading.Event()
        self.inbox = inbox
        self.saving = threading.Lock()
        self.session = secrets.token_hex(32)
        self.server = LocalServer(("127.0.0.1", 0), ClientRequest)
        self.port = self.server.server_port
        self.server.bridge = self
        self.thread = threading.Thread(
            target=self.server.serve_forever, args=(0.08,), name="local-catalog-edits", daemon=True
        )
        self.thread.start()

    def info(self):
        if not self.closed.is_set():
            return {"port": self.port, "session": self.session}

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)
        self.session = ""
