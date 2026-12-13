"""Durable private room state and compatibility with pre-upgrade local archives."""

import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from routing import DEFAULTS, RoomError, validate_rules


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    try:
        os.replace(handle.name, path)
    finally:
        Path(handle.name).unlink(missing_ok=True)


TURN_TABLE = """CREATE TABLE IF NOT EXISTS turns(
    id INTEGER PRIMARY KEY, root INTEGER NOT NULL REFERENCES rounds(root),
    speaker TEXT NOT NULL, parent INTEGER NOT NULL REFERENCES events(id),
    reason TEXT NOT NULL, instruction TEXT NOT NULL, status TEXT NOT NULL,
    expires REAL NOT NULL, result INTEGER, warning TEXT,
    ordinal INTEGER NOT NULL DEFAULT 0,
    UNIQUE(root,speaker,ordinal)
)"""
ONE_FLOOR = """CREATE UNIQUE INDEX IF NOT EXISTS one_speaker ON turns((1))
    WHERE status IN ('ready','sending','queued','unconfirmed','received','failed')"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS people(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, folded TEXT NOT NULL UNIQUE,
    client TEXT NOT NULL, owner TEXT NOT NULL UNIQUE, delivery TEXT NOT NULL,
    route TEXT, active INTEGER DEFAULT 1, muted INTEGER DEFAULT 0,
    last_offer INTEGER DEFAULT 0, joined_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS single_route ON people(route)
    WHERE active=1 AND route IS NOT NULL;
CREATE TABLE IF NOT EXISTS rounds(
    root INTEGER PRIMARY KEY REFERENCES events(id), proposal TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting'
);
{TURN_TABLE};
{ONE_FLOOR};
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(
    owner TEXT, request_id TEXT, body_hash TEXT, result TEXT,
    PRIMARY KEY(owner, request_id)
);
"""


class Store:
    def __init__(self, home, archive=None):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.archive = Path(archive) if archive else None
        self.db = sqlite3.connect(self.home / "room.sqlite3", check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.rules_path = self.home / "rules.json"
        try:
            self.db.executescript(SCHEMA)
            self._upgrade_turns()
            self.load()
        except BaseException:
            self.db.close()
            raise

    def _upgrade_turns(self):
        # Ordinary rounds still use zero and retain the once-per-agent constraint.
        # Open discussions need a separate ordinal for every offer, including passes.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            columns = [r["name"] for r in self.db.execute("PRAGMA table_info(turns)")]
            if "ordinal" not in columns:
                self.db.execute("ALTER TABLE turns RENAME TO previous_turns")
                self.db.execute(TURN_TABLE)
                self.db.execute("""INSERT INTO turns(id,root,speaker,parent,reason,instruction,status,expires,result,warning)
                    SELECT id,root,speaker,parent,reason,instruction,status,expires,result,warning FROM previous_turns""")
                self.db.execute("DROP TABLE previous_turns")
                self.db.execute(ONE_FLOOR)
            self.db.execute("CREATE INDEX IF NOT EXISTS turns_by_topic ON turns(root,id)")
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS discussion_order ON turns(root,ordinal) WHERE ordinal>0")

    def load(self):
        with self.db:
            if self.archive:
                self._import_archive()
                if self.get("history_boundary") is None:
                    self.set("history_boundary", self.get("mirrored", 0))
            if not self.rules_path.exists():
                save_json(self.rules_path, self.get("rules", DEFAULTS))
            rules = validate_rules(json.loads(self.rules_path.read_text("utf-8-sig")))
            self.set("rules", rules)
            # A restart must not silently resume an unattended loop.
            pending = self.db.execute("SELECT proposal FROM rounds WHERE status IN ('open','waiting')")
            if any(json.loads(row[0])["mode"] == "open" for row in pending):
                self.set("paused", True)
            # A dispatch interrupted during process shutdown may already have reached the client.
            self.db.execute("""UPDATE turns SET status='unconfirmed', warning='Delivery interrupted. Check the original session.'
                               WHERE status='sending'""")
        self.mirror()

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, encode(value)))

    def events(self, after=0, limit=100, before=None):
        rows = self.db.execute(
            "SELECT payload FROM events WHERE id>? AND id<? ORDER BY id DESC LIMIT ?",
            (after, before if before is not None else 2**63-1, limit),
        ).fetchall()
        return [json.loads(r[0]) for r in reversed(rows)]

    def event(self, number):
        row = self.db.execute("SELECT payload FROM events WHERE id=?", (number,)).fetchone()
        if not row:
            raise RoomError("That message could not be found.", 404)
        return json.loads(row[0])

    def append(self, kind, sender, message, **fields):
        event = {"ts": now(), "kind": kind, "from": sender, "message": message, **fields}
        number = self.db.execute("INSERT INTO events(payload) VALUES('')").lastrowid
        event["id"] = number
        self.db.execute("UPDATE events SET payload=? WHERE id=?", (encode(event), number))
        return event

    def game(self):
        game = {"version": 2, "room": "Agent Hangout", "status": "idle", "title": "",
                "prompt": "", "agent_counter": 0, "last_prompt_id": 0, "last_reply_id": 0}
        game.update(self.get("game", {}))
        game["last_event_id"] = self.db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
        return game

    def game_event(self, event):
        kind = event["kind"]
        game = self.game()
        if kind == "game":
            game.update(title=event["meta"]["title"], prompt=event["message"], status="pending")
        if kind == "feedback":
            verdict = event["meta"]["status"]
            game["status"] = "pending" if verdict == "continue" else verdict
        if kind in ("game", "feedback"):
            game["last_prompt_id"] = event["id"]
        if kind == "reply":
            game["last_reply_id"] = event["id"]
            if game["status"] not in ("win", "fail"):
                game["status"] = "waiting_feedback"
        self.set("game", game)

    def pending(self):
        game = self.game()
        prompt, reply = game["last_prompt_id"], game["last_reply_id"]
        return {"ok": True, "state": game, "pending": prompt > reply and game["status"] == "pending",
                "latest_prompt_id": prompt, "latest_reply_id": reply, "events": self.events(limit=50),
                "instruction": "Submit one game answer to /api/reply when a game is pending."}

    def _import_archive(self):
        """Import existing IDs verbatim. Never schedule historical messages as new prompts."""
        path = self.archive / "game_events.jsonl"
        previous = 0
        with path.open(encoding="utf-8-sig") as handle:
            for line in handle:
                if not line.strip():
                    continue
                event = json.loads(line)
                number = event["id"]
                if type(number) is not int or number <= previous:
                    raise RoomError("Archive event IDs must be strictly increasing.")
                row = self.db.execute("SELECT payload FROM events WHERE id=?", (number,)).fetchone()
                if row and json.loads(row[0]) != event:
                    raise RoomError(f"Conflicting archive at event {number}. The originals were preserved.")
                if not row:
                    self.db.execute("INSERT INTO events VALUES(?,?)", (number, encode(event)))
                previous = number
        if self.get("mirrored", 0) > previous:
            raise RoomError("Archive is shorter than its last confirmed copy. Check the selected folder.")
        if previous >= self.game()["last_event_id"]:
            state = json.loads((self.archive / "game_state.json").read_text("utf-8-sig"))
            if state.get("last_event_id", 0) > previous:
                raise RoomError("The game state is ahead of the archive.")
            if state.get("last_event_id", 0) == previous:
                self.set("game", state)
        self.set("mirrored", previous)

    def mirror(self):
        """Append only new events. A restart verifies and recovers any interrupted copy."""
        if not self.archive:
            return
        cursor = self.get("mirrored", 0)
        events = self.events(cursor, -1)
        if not events:
            return
        path = self.archive / "game_events.jsonl"
        with path.open("rb+") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell():
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    handle.write(b"\n")
            for event in events:
                handle.write((encode(event) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        save_json(self.archive / "game_state.json", self.game())
        with self.db:
            self.set("mirrored", events[-1]["id"])
