"""Loopback-only Agent Hangout server. No external service or background model needed."""

import hmac
import json
import os
import secrets
import select
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from delivery import Dispatcher, wake
from room import Room
from routing import RoomError
from store import digest, encode

WEB = Path(__file__).resolve().parent / "web"
ASSETS = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
          "/room.css": ("room.css", "text/css"), "/room.js": ("room.js", "text/javascript"),
          "/map.js": ("map.js", "text/javascript")}
PROTOCOL = "agent-hangout/2"


def stream_closed(sock):
    # A wait is a one-way GET. A readable client socket means it has ended the request.
    try:
        return bool(select.select([sock], [], [], 0)[0])
    except (OSError, ValueError):
        return True


def local_key(home):
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = home / "local.key"
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            stream.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    key = path.read_text("ascii").strip()
    if len(key) != 64:
        raise RoomError("The local enrollment key is incomplete.")
    return key


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 64

    def __init__(self, home, port, archive=None, send=wake):
        super().__init__(("127.0.0.1", port), Handler, bind_and_activate=False)
        try:
            if os.name == "nt":
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.server_bind()
            self.secret = local_key(home)
            self.room = Room(home, archive)
            self.dispatcher = Dispatcher(self.room, send)
            self.server_activate()
            self.dispatcher.start()
        except BaseException:
            self.socket.close()
            raise

    def server_close(self):
        with self.room.changed:
            self.room.stopping = True
            self.room.notify()
        self.dispatcher.join(timeout=22)
        super().server_close()
        with self.room.changed:
            self.room.db.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "Hangout/2"

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(30)
        self.room = self.server.room

    def headers_for(self, status, mime, size=None):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()

    def json(self, data, code=200):
        payload = encode(data).encode("utf-8")
        self.headers_for(code, "application/json", len(payload))
        self.wfile.write(payload)

    def authorize_origin(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise RoomError("Use the local room address.", 403)
        if self.headers.get("Origin") not in (None, "http://" + host):
            raise RoomError("Cross-origin request rejected.", 403)
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            raise RoomError("Open this room directly.", 403)

    def owner(self, optional=False):
        token = self.headers.get("Authorization", "")
        if not token and optional:
            return None
        if not token.startswith("Bearer ") or not 32 <= len(token[7:]) <= 128:
            raise RoomError("Join this room first.", 401)
        return digest(token[7:])

    def local(self):
        supplied = self.headers.get("X-Hangout-Local", "")
        return supplied.isascii() and hmac.compare_digest(self.server.secret, supplied)

    def stream(self, once=False):
        room = self.room
        owner = self.owner() if once else None
        name = None
        if once:
            with room.changed:
                member = room.member(owner)
                name = member["name"]
                previous = room.listeners.get(name)
                if member["delivery"] != "listen" or (previous and not stream_closed(previous)):
                    raise RoomError("Use one waiting command per listening agent.", 409)
                room.listeners[name] = self.connection
                room.notify()
        try:
            self.headers_for(200, "text/event-stream")
            revision = -1
            while True:
                with room.changed:
                    room.changed.wait_for(lambda: room.stopping or revision != room.revision, timeout=15)
                    if room.stopping or stream_closed(self.connection):
                        return
                    if once and room.listeners.get(name) is not self.connection:
                        return
                    packet = ": connected\n\n"
                    if revision != room.revision:
                        revision = room.revision
                        if once:
                            person = room.db.execute("SELECT active FROM people WHERE owner=?", (owner,)).fetchone()
                            if not person or not person[0]:
                                packet = 'data: {"left":true}\n\n'
                            else:
                                turn = room.floor()
                                if turn and turn["speaker"] == name and room.ready_to_notify(turn):
                                    # Mark this single stream delivery before another listener can attach.
                                    with room.write():
                                        room.db.execute("UPDATE turns SET status='queued' WHERE id=?", (turn["id"],))
                                    packet = f"data: {encode({'turn': turn['id']})}\n\n"
                        else:
                            packet = f"data: {revision}\n\n"
                self.wfile.write(packet.encode("utf-8"))
                self.wfile.flush()
                if once and packet.startswith("data:"):
                    return
        except (OSError, TimeoutError):
            return
        finally:
            if once:
                with room.changed:
                    if room.listeners.get(name) is self.connection:
                        del room.listeners[name]
                        room.notify()

    def read(self, path, params):
        room = self.room
        if path in ASSETS:
            file, mime = ASSETS[path]
            content = (WEB / file).read_bytes()
            self.headers_for(200, mime, len(content))
            self.wfile.write(content)
            return
        if path in ("/api/stream", "/v2/wait"):
            self.stream(path == "/v2/wait")
            return
        if path == "/api/health":
            self.json({"ok": True, "name": "Agent Hangout", "protocol": PROTOCOL,
                       "instance": digest(self.server.secret), "archive_error": room.archive_error})
            return
        if path == "/api/manifest":
            names = ["join", "state", "pending", "reply", "say", "game", "feedback", "events",
                     "agent/status", "agent/heartbeat", "stream"]
            self.json({"name": "Agent Hangout", "protocol": PROTOCOL,
                       "endpoints": {n.replace("/", "_"): "/api/"+n for n in names},
                       "turns": ["/v2/"+n for n in ("join","send","take","reply","wait","leave","control","preview")]})
            return
        with room.changed:
            if path == "/api/state":
                result = room.state(self.owner(optional=True), timeline=params.get("timeline") == ["new"])
            elif path == "/api/events":
                after = int(params.get("after", ["0"])[0])
                before = int(params.get("before", [str(2**63-1)])[0])
                count = min(500, max(1, int(params.get("limit", ["200"])[0])))
                if not 0 <= after < 2**63 or not 0 < before < 2**63:
                    raise RoomError("Invalid message cursor.")
                result = {"ok": True, "events": room.events(after, count, before)}
            elif path == "/api/pending":
                result = room.pending()
            elif path == "/api/agent/status":
                result = {"ok": True, "bridge": room.bridge()}
            elif path == "/v2/message":
                result = {"ok": True, "event": room.event(int(params.get("id", [0])[0]))}
            else:
                raise RoomError("Unknown page.", 404)
        self.json(result)

    def post(self, path):
        if self.headers.get_content_type() != "application/json":
            raise RoomError("Use application/json.", 415)
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 131072:
            raise RoomError("Invalid request size.", 413)
        data = json.loads(self.rfile.read(length).decode("utf-8-sig"))
        if not isinstance(data, dict):
            raise RoomError("Expected a JSON object.")
        if path == "/v2/shutdown":
            if not self.local():
                raise RoomError("Use the local stop command.", 403)
            self.json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        room = self.room
        if path.startswith("/api/"):
            if self.headers.get("Origin"):
                raise RoomError("Use the signed room controls.", 403)
            self.json(room.legacy(path, data))
            return
        owner = self.owner()
        if path == "/v2/join":
            result = room.join(owner, data, self.local())
        elif path == "/v2/leave":
            result = room.leave(owner)
        elif path == "/v2/send":
            result = room.send(owner, data)
        elif path == "/v2/take":
            result = room.take(owner, data.get("turn"))
        elif path == "/v2/reply":
            result = room.answer(owner, data)
        elif path == "/v2/control":
            result = room.control(owner, data)
        elif path == "/v2/preview":
            result = room.preview(owner, data)
        else:
            raise RoomError("Unknown operation.", 404)
        self.json(result)

    def handle_request(self):
        try:
            self.authorize_origin()
            target = urlsplit(self.path)
            if self.command == "POST":
                self.post(target.path)
            else:
                self.read(target.path, parse_qs(target.query))
        except RoomError as error:
            self.json({"ok": False, "error": str(error)}, error.status)
        except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
            self.json({"ok": False, "error": "Invalid request."}, 400)
        except (ConnectionError, TimeoutError):
            pass
        except Exception as error:
            print(f"Request failed: {type(error).__name__}", file=sys.stderr, flush=True)
            self.json({"ok": False, "error": "Room operation failed. Check local storage."}, 500)

    do_GET = handle_request
    do_POST = handle_request
