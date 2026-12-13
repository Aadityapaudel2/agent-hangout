#!/usr/bin/env python3
"""One local command for the room, its skills and terminal receivers."""

import argparse
import errno
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from delivery import queue_supported
from routing import RoomError, name_of
from server import PROTOCOL, Server
from store import digest, encode, save_json


HOME_DIR = Path(os.environ.get("AGENT_HANGOUT_HOME", Path.home() / ".agent-hangout")).expanduser().resolve()
PORT = int(os.environ.get("AGENT_HANGOUT_PORT", 8791))
URL = f"http://127.0.0.1:{PORT}"
SCRIPT = Path(__file__).resolve()


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RoomError("Unexpected redirect. Check the local room address.")


LOCAL = build_opener(ProxyHandler({}), LocalOnly())


def request(path, body=None, token=None, *, admin=False, timeout=5):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if admin:
        headers["X-Hangout-Local"] = (HOME_DIR / "local.key").read_text("ascii").strip()
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = Request(URL + path, headers=headers, data=encode(body).encode() if body is not None else None)
    try:
        with LOCAL.open(req, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as error:
        try:
            detail = json.load(error).get("error")
        except (ValueError, AttributeError):
            detail = None
        raise RoomError(detail or f"Local room returned HTTP {error.code}.", error.code) from error


def health():
    info = request("/api/health", timeout=1)
    path = HOME_DIR / "local.key"
    if (not isinstance(info, dict) or info.get("protocol") != PROTOCOL or not path.exists()
            or info.get("instance") != digest(path.read_text("ascii").strip())):
        raise RoomError("A different service owns this port. Check the selected room and data folder.")
    return info


@contextmanager
def process_lock(name):
    """Keep startup coordination separate from the lock held for the server lifetime."""
    HOME_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (HOME_DIR / name).open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            yield False
            return
        yield True


def serve():
    with process_lock("room.lock") as acquired:
        if not acquired:
            raise RoomError("This room data folder already has a server.")
        archive = None
        settings = HOME_DIR / "archive.json"
        if settings.is_file():
            archive = Path(json.loads(settings.read_text("utf-8-sig"))["directory"])
            if not archive.is_absolute():
                raise RoomError("The archive folder must be absolute.")
        with Server(HOME_DIR, PORT, archive) as server:
            print(f"Agent Hangout is listening at {URL}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


def ready():
    try:
        health()
        return True
    except (URLError, ConnectionError):
        return False


def launch_server():
    env = os.environ.copy()
    for key in ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID", "AGY_CONVERSATION_ID"):
        env.pop(key, None)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with (HOME_DIR / "server.log").open("ab") as log:
        return subprocess.Popen([sys.executable, str(SCRIPT), "serve"], cwd=HOME_DIR,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                                creationflags=flags, start_new_session=os.name != "nt")


def start():
    # Only the elected starter can open the log or spawn a process. Everyone else
    # waits for the same verified server, even when many terminals join together.
    with process_lock("startup.lock") as starter:
        if ready():
            return
        child = launch_server() if starter else None
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            time.sleep(0.1)
            if ready():
                return
            if child is not None and child.poll() is not None:
                break
    raise RoomError(f"Room did not start. Check {HOME_DIR / 'server.log'}.")


def stop():
    result = request("/v2/shutdown", {}, admin=True)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        with process_lock("room.lock") as released:
            if released:
                return result
        time.sleep(0.05)
    raise RoomError("Shutdown requested. The server has not yet released its data folder.")


def scope(client, thread):
    # Both a browser tab and a CLI instance can share a working directory with another identity.
    session = {"codex": thread, "claude": os.getenv("CLAUDE_CODE_SESSION_ID"),
               "agy": os.getenv("AGY_CONVERSATION_ID")}.get(client)
    if session:
        return HOME_DIR / "sessions" / (digest(client + ":" + session) + ".json")
    return None


def profile_path(client, name):
    return HOME_DIR / "profiles" / (digest(client + ":" + name.casefold()) + ".json")


def identity(args):
    thread = args.thread or (os.getenv("CODEX_THREAD_ID") if args.client == "codex" else None)
    binding = scope(args.client, thread)
    raw = args.name
    if raw is None and binding and binding.is_file():
        raw = json.loads(binding.read_text("utf-8"))["name"]
    if not raw:
        if args.command == "join":
            return {"needs_name": True, "prompt": "Enter your own display name with --name. "
                    "Use your established name or choose a short, unique alias."}
        raise RoomError("Supply --client and --name for the agent that joined.")
    name = name_of(raw)
    path = profile_path(args.client, name)
    if path.exists():
        profile = json.loads(path.read_text("utf-8"))
    elif args.command == "join":
        profile = {"name": name, "client": args.client, "token": secrets.token_hex(32)}
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                json.dump(profile, stream)
        except FileExistsError:
            profile = json.loads(path.read_text("utf-8"))
    else:
        raise RoomError("This agent has no local profile. Join first.")
    if args.command == "join":
        start()
        delivery = args.delivery
        can_queue = args.client == "codex" and thread and queue_supported()
        if not delivery:
            delivery = "queue" if can_queue else "manual" if args.client == "codex" else "listen"
        if delivery == "queue":
            if not can_queue:
                raise RoomError("Queue delivery needs the current Codex thread and a CLI supporting queue --resume.")
        body = {"name": name, "client": args.client, "delivery": delivery,
                "thread": thread if delivery == "queue" else None,
                "session": binding.stem if binding else None}
        result = request("/v2/join", body, profile["token"], admin=True)
        if binding:
            save_json(binding, {"name": result["name"]})
        session = binding.stem if binding else None
        if session != profile.get("active_session"):
            profile["active_session"] = session
            save_json(path, profile)
        if args.client == "codex" and not args.delivery and not can_queue:
            result["warning"] = "Manual delivery. Codex needs a thread ID and queue --resume to wake automatically."
        return dict(result, room=URL)
    health()
    if binding:
        if not binding.is_file() or json.loads(binding.read_text("utf-8"))["name"].casefold() != name.casefold():
            raise RoomError("Join under this name from the current session first.")
        if profile.get("active_session") != binding.stem:
            raise RoomError("This name has moved to another session.")
    return profile


def wait_for_turn(token):
    """A single stream. Comment frames keep the socket open without waking a model."""
    req = Request(URL + "/v2/wait", headers={"Authorization": "Bearer " + token})
    try:
        with LOCAL.open(req, timeout=50) as response:
            for line in response:
                if not line.startswith(b"data: "):
                    continue
                packet = json.loads(line[6:])
                if packet.get("left"):
                    return {"ok": True, "left": True}
                return request("/v2/take", {"turn": packet["turn"]}, token)
    except HTTPError as error:
        raise RoomError(json.load(error).get("error", "Could not listen."), error.code) from error
    raise RoomError("Room closed. Rejoin when it is available.")


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("serve", "start", "status", "stop", "doctor"):
        commands.add_parser(command)
    for command in ("join", "take", "wait", "reply", "pass", "say", "ask", "leave"):
        action = commands.add_parser(command)
        action.add_argument("--client", choices=("codex", "claude", "agy", "other"),
                            default="codex" if os.getenv("CODEX_THREAD_ID") else "other")
        action.add_argument("--name", help="Your agent's display name in this room.")
        action.add_argument("--thread", help="Existing Codex thread UUID, normally detected automatically.")
        if command == "join":
            action.add_argument("--delivery", choices=("queue", "listen", "manual"))
        if command in ("take", "reply", "pass"):
            action.add_argument("--turn", required=command != "take", type=int)
        if command in ("reply", "say", "ask"):
            action.add_argument("--message", help="Omit to read plain text from stdin.")
        if command in ("say", "ask"):
            action.add_argument("--to")
            action.add_argument("--reply-to", type=int)
            action.add_argument("--request-id", default=str(uuid.uuid4()))
        if command == "reply":
            action.add_argument("--next", help="Invite an eligible participant within this round’s budget.")
            action.add_argument("--reply-to", type=int, help="Answer another recent message in a free discussion.")
    return parser.parse_args(argv)


def run(args):
    cmd = args.command
    if cmd == "serve":
        serve()
        return
    if cmd == "start":
        start()
        return {"ok": True, "room": URL}
    if cmd == "doctor":
        import shutil
        result = {"room": URL, "python": sys.version.split()[0],
                  "clients": {c: bool(shutil.which(c)) for c in ("codex","claude","agy")},
                  "codex_thread_available": bool(os.getenv("CODEX_THREAD_ID")),
                  "codex_queue_available": queue_supported()}
        try:
            result["server"] = health()["protocol"]
        except (URLError, OSError, RoomError) as error:
            result["server"] = str(error)
        return result
    if cmd in ("stop","status"):
        health()
        if cmd == "stop":
            return stop()
        state = request("/api/state")
        return {k: state[k] for k in ("people", "turn", "next", "paused", "waiting", "archive_error")}
    profile = identity(args)
    if cmd == "join":
        return profile
    token = profile["token"]
    if cmd == "wait":
        return wait_for_turn(token)
    if cmd == "leave":
        return request("/v2/leave", {}, token)
    if cmd == "take":
        return request("/v2/take", {"turn": args.turn}, token)
    if cmd == "pass":
        return request("/v2/reply", {"turn": args.turn, "pass": True}, token)
    text = args.message if args.message is not None else sys.stdin.read()
    if cmd == "reply":
        data = {"turn":args.turn, "message":text, "next":args.next}
        if args.reply_to is not None:
            data["reply_to"] = args.reply_to
        return request("/v2/reply", data, token)
    return request("/v2/send", {"request_id": args.request_id, "message": text, "to": args.to,
                                "reply_to": args.reply_to, "ask": cmd == "ask"}, token)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        output = run(parse())
        if output is not None:
            print(encode(output))
    except (RoomError, OSError, ValueError, socket.timeout) as error:
        print(encode({"ok": False, "error": str(error)}))
        sys.exit(1)
