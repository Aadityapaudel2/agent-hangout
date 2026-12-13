"""One durable floor, a fair speaking order and one bounded round per human prompt."""

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

from routing import RoomError, direction, mentions, name_of, order_for, plan, validate_rules
from store import Store, digest, encode, now, save_json

OPEN = "('ready','sending','queued','unconfirmed','received','failed')"
CLIENTS = {"codex", "claude", "agy", "other", "human"}


def message_text(value, maximum=4000):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise RoomError(f"Use a message of 1–{maximum} characters.")
    return value.strip()


def positive_id(value):
    if type(value) is not int or not 0 < value < 2**63 - 1:
        raise RoomError("An exact positive message or turn ID is required.")
    return value


class Room(Store):
    def __init__(self, home, archive=None, clock=time.time):
        super().__init__(home, archive)
        self.clock = clock
        self.changed = threading.Condition(threading.RLock())
        self.revision = 0
        self.stopping = False
        self.listeners = {}
        self.archive_error = None
        with self.write():
            self.advance()

    def notify(self):
        self.revision += 1
        self.changed.notify_all()

    @contextmanager
    def write(self):
        with self.changed:
            before = self.db.total_changes
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                yield
            if self.db.total_changes != before:
                if not self.archive_error:
                    try:
                        self.mirror()
                    except (OSError, sqlite3.Error):
                        self.archive_error = "Archive sync paused. Check the archive, then restart to reconcile."
                self.notify()

    def people(self):
        rows = self.db.execute("""SELECT id,name,client,delivery,muted,last_offer FROM people
                                  WHERE active=1 ORDER BY id""")
        return [dict(r, listening=r["name"] in self.listeners) for r in rows]

    def member(self, owner, *, human=False):
        row = self.db.execute("SELECT * FROM people WHERE owner=? AND active=1", (owner,)).fetchone()
        if not row:
            raise RoomError("Join the room first.", 401)
        if human and row["client"] != "human":
            raise RoomError("Only a human host can change the room.", 403)
        return row

    def join(self, owner, data, local=False):
        name = name_of(data.get("name"))
        client = data.get("client", "human")
        delivery = data.get("delivery", "manual")
        if not isinstance(client, str) or client not in CLIENTS:
            raise RoomError("Unknown client.")
        if client != "human" and not local:
            raise RoomError("Use the installed skill to enroll a local agent.", 403)
        if delivery not in ("manual", "queue", "listen") or (client == "human" and delivery != "manual"):
            raise RoomError("Unsupported delivery method.")
        route = None
        if delivery == "queue":
            if client != "codex":
                raise RoomError("Only Codex can bind this queue.")
            try:
                route = str(uuid.UUID(str(data.get("thread", ""))))
            except ValueError as error:
                raise RoomError("A Codex thread UUID is required for queue delivery.") from error
        elif client != "human" and data.get("session"):
            route = client + ":" + digest(message_text(data["session"], 128))
        with self.write():
            old = self.db.execute("SELECT * FROM people WHERE folded=?", (name.casefold(),)).fetchone()
            if old and (old["owner"] != owner or old["client"] != client):
                raise RoomError("That name belongs to another participant. Choose a different name.", 409)
            if old and old["active"] and (old["route"], old["delivery"]) != (route, delivery):
                raise RoomError("This name is in use. Leave its original session or choose a different name.", 409)
            if old:
                name = old["name"]
            if not old or not old["active"]:
                try:
                    self.db.execute("""INSERT INTO people(name,folded,client,owner,delivery,route,joined_at)
                        VALUES(?,?,?,?,?,?,?) ON CONFLICT(folded) DO UPDATE SET
                        active=1, muted=0, delivery=excluded.delivery, route=excluded.route,
                        joined_at=excluded.joined_at""",
                        (name, name.casefold(), client, owner, delivery, route, now()))
                except sqlite3.IntegrityError as error:
                    raise RoomError("This session already has an identity in the room.", 409) from error
                self.append("join", name, "joined the room", client=client)
            return {"ok": True, "name": name, "delivery": delivery, "client": client}

    def floor(self):
        return self.db.execute(f"SELECT * FROM turns WHERE status IN {OPEN}").fetchone()

    def _end(self, status):
        self.db.execute(f"UPDATE turns SET status=? WHERE status IN {OPEN}", (status,))
        self.db.execute("UPDATE rounds SET status=? WHERE status IN ('waiting','open')", (status,))

    def drop(self, name, leave):
        if leave:
            self.db.execute("UPDATE people SET active=0,route=NULL WHERE name=?", (name,))
            self.append("leave", name, "left the room")
        else:
            self.db.execute("UPDATE people SET muted=1 WHERE name=?", (name,))
        for row in self.db.execute("SELECT * FROM rounds WHERE status IN ('waiting','open')").fetchall():
            proposal = json.loads(row["proposal"])
            proposal["candidates"] = [n for n in proposal["candidates"] if n != name]
            self.db.execute("UPDATE rounds SET proposal=? WHERE root=?", (encode(proposal), row["root"]))
        self.db.execute(f"UPDATE turns SET status='skipped' WHERE speaker=? AND status IN {OPEN}", (name,))
        self.advance()

    def leave(self, owner):
        with self.write():
            self.drop(self.member(owner)["name"], True)
        return {"ok": True}

    def send(self, owner, data):
        text = message_text(data.get("message"))
        request_id = message_text(data.get("request_id"), 96)
        body_hash = digest(json.dumps(data, sort_keys=True))
        with self.write():
            receipt = self.db.execute("SELECT * FROM receipts WHERE owner=? AND request_id=?",
                                      (owner, request_id)).fetchone()
            if receipt:
                if receipt["body_hash"] != body_hash:
                    raise RoomError("This request ID was used for another message.", 409)
                return json.loads(receipt["result"])
            user = self.member(owner)
            human = user["client"] == "human"
            kind = data.get("kind", "message")
            if kind not in ("message", "game", "feedback") or (not human and kind != "message"):
                raise RoomError("Unsupported message type.")
            target = data.get("to")
            parent = data.get("reply_to")
            if parent is not None:
                original = self.event(positive_id(parent))
                if not target and original["from"] != user["name"]:
                    target = original["from"]
            if target is not None and not isinstance(target, str):
                raise RoomError("Select a participant by name.")
            initiating = human or data.get("ask") is True
            if not human and (self.floor() or self.get("paused", False)):
                raise RoomError("Use reply for an assigned turn. Wait for a clear floor before a new topic.", 409)
            stopping = human and text.casefold() in ("exit", "-exit")
            rules = self.get("rules")
            proposal = None
            extra = {}
            status = "continue"
            if kind == "game":
                extra["meta"] = {"title": message_text(data.get("title", "New game"), 100)}
                self._end("cancelled")
            if kind == "feedback":
                status = data.get("status", "continue")
                if status not in ("continue", "win", "fail"):
                    raise RoomError("Choose continue, win or fail.")
                extra["meta"] = {"status": status}
                self._end("cancelled")
            if initiating and not stopping and status == "continue":
                proposal = plan(self.people(), user["name"], text, rules, target)
                if kind in ("game", "feedback"):
                    proposal["limit"] = min(1, proposal["limit"])
            if parent:
                extra["reply_to"] = parent
            if target:
                extra["to"] = target
            event = self.append(kind, user["name"], text, client=user["client"], **extra)
            if kind != "message":
                self.game_event(event)
            if stopping:
                self._end("cancelled")
                self.db.execute("UPDATE people SET active=0,route=NULL WHERE client != 'human' AND active=1")
                self.set("paused", False)
            elif proposal and proposal["limit"]:
                self.db.execute("INSERT INTO rounds(root,proposal) VALUES(?,?)", (event["id"], encode(proposal)))
                self.advance()
            result = {"ok": True, "event": event}
            self.db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (owner, request_id, body_hash, encode(result)))
            return result

    def advance(self):
        """Called under the write lock. Recompute fairness only when a new round starts."""
        turn = self.floor()
        if turn and turn["expires"] <= self.clock():
            self.db.execute("UPDATE turns SET status='expired' WHERE id=?", (turn["id"],))
        if self.floor() or self.get("paused", False):
            return
        while True:
            row = self.db.execute("""SELECT * FROM rounds WHERE status IN ('open','waiting')
                                     ORDER BY root LIMIT 1""").fetchone()
            if not row:
                return
            root = row["root"]
            proposal = json.loads(row["proposal"])
            people = self.people()
            if row["status"] == "waiting":
                proposal["candidates"] = order_for(people, proposal)
                self.db.execute("UPDATE rounds SET status='open',proposal=? WHERE root=?", (encode(proposal), root))
            history = self.db.execute("SELECT * FROM turns WHERE root=? ORDER BY id", (root,)).fetchall()
            used = {t["speaker"] for t in history}
            remaining = [n for n in proposal["candidates"] if n not in used]
            if len(history) >= proposal["limit"] or not remaining:
                self.db.execute("UPDATE rounds SET status='done' WHERE root=?", (root,))
                continue
            reason, instruction = direction(proposal["mode"], len(history), proposal["limit"])
            parent = root
            speaker = remaining[0]
            previous = next((t for t in reversed(history) if t["result"]), None)
            if previous and proposal["mode"] == "balanced":
                parent = previous["result"]
                addressed = self.event(parent).get("to")
                if addressed in remaining:
                    speaker = addressed
                    reason = "Invited by the previous speaker"
            tid = self.db.execute("""INSERT INTO turns(root,speaker,parent,reason,instruction,status,expires)
                    VALUES(?,?,?,?,?,'ready',?)""",
                    (root, speaker, parent, reason, instruction, self.clock()+proposal["seconds"])).lastrowid
            self.db.execute("UPDATE people SET last_offer=? WHERE name=?", (tid, speaker))
            return

    def current(self, member, turn_id):
        row = self.floor()
        if not row or row["id"] != positive_id(turn_id):
            raise RoomError("This turn is over. Stay quiet and discard any draft.", 409)
        if row["speaker"] != member["name"]:
            raise RoomError("It is another participant’s turn.", 403)
        if row["expires"] <= self.clock():
            raise RoomError("This turn has expired.", 409)
        return row

    def take(self, owner, turn_id=None):
        with self.write():
            person = self.member(owner)
            if turn_id is None:
                row = self.floor()
                if not row or row["speaker"] != person["name"]:
                    return {"ok": True, "turn": None}
                turn_id = row["id"]
            turn = self.current(person, turn_id)
            self.db.execute("UPDATE turns SET status='received',warning=NULL WHERE id=? AND status!='received'",
                            (turn["id"],))
            previous = self.db.execute("SELECT result FROM turns WHERE root=? AND result IS NOT NULL ORDER BY id",
                                       (turn["root"],)).fetchall()
            root = self.event(turn["root"])
            parent = self.event(turn["parent"])
            context = [self.event(r[0]) for r in previous]
            if root.get("reply_to"):
                context.insert(0, self.event(root["reply_to"]))
            if root["kind"] == "feedback":
                context.insert(0, {"game": self.game()["prompt"]})
            return {"ok": True, "turn": turn["id"], "name": person["name"], "prompt": root,
                    "reply_to": parent, "round": context, "instruction": turn["instruction"],
                    "expires": turn["expires"], "participants": [p["name"] for p in self.people()]}

    def answer(self, owner, data):
        number = positive_id(data.get("turn"))
        passing = data.get("pass") is True
        text = "" if passing else message_text(data.get("message"))
        with self.write():
            person = self.member(owner)
            existing = self.db.execute("SELECT * FROM turns WHERE id=? AND speaker=?",
                                       (number, person["name"])).fetchone()
            if existing and existing["status"] == "passed" and passing:
                return {"ok": True, "passed": True}
            if existing and existing["result"] and not passing:
                event = self.event(existing["result"])
                if event["message"] == text and (not data.get("next") or data["next"] == event.get("to")):
                    return {"ok": True, "event": event}
            turn = self.current(person, number)
            result = {"ok": True, "passed": True}
            answer_id = None
            if not passing:
                root = self.event(turn["root"])
                kind = "reply" if root["kind"] in ("game", "feedback") else "message"
                extra = {}
                following = data.get("next")
                if following:
                    if following == person["name"] or following not in [p["name"] for p in self.people()]:
                        raise RoomError("Choose another participant for the handoff.")
                    extra["to"] = following
                else:
                    named = mentions(text, self.people(), strict=False)
                    if named and named[0] not in (person["name"], "all", "everyone"):
                        extra["to"] = named[0]
                event = self.append(kind, person["name"], text, reply_to=turn["parent"],
                                    root=turn["root"], turn=number, client=person["client"], **extra)
                answer_id = event["id"]
                if kind == "reply":
                    self.game_event(event)
                result = {"ok": True, "event": event}
            self.db.execute("UPDATE turns SET status=?,result=? WHERE id=?",
                            ("passed" if passing else "answered", answer_id, number))
            self.advance()
            return result

    def control(self, owner, data):
        with self.write():
            self.member(owner, human=True)
            action = data.get("action")
            if action in ("pause", "resume"):
                self.set("paused", action == "pause")
            elif action in ("skip", "finish"):
                turn = self.floor()
                if not turn or turn["id"] != positive_id(data.get("turn")):
                    raise RoomError("The floor has already changed.", 409)
                self.db.execute("UPDATE turns SET status='skipped' WHERE id=?", (turn["id"],))
                if action == "finish":
                    self.db.execute("UPDATE rounds SET status='done' WHERE root=?", (turn["root"],))
            elif action == "stop":
                self._end("cancelled")
                self.set("paused", False)
            elif action in ("mute", "unmute", "remove"):
                name = data.get("name")
                if name not in [p["name"] for p in self.people() if p["client"] != "human"]:
                    raise RoomError("Choose an agent in this room.")
                if action == "unmute":
                    self.db.execute("UPDATE people SET muted=0 WHERE name=?", (name,))
                else:
                    self.drop(name, action == "remove")
            elif action == "rules":
                rules = validate_rules(data.get("rules"))
                save_json(self.rules_path, rules)
                self.set("rules", rules)
            else:
                raise RoomError("Unknown room control.")
            self.advance()
        return {"ok": True}

    def state(self, owner=None, *, timeline=False):
        with self.changed:
            people = self.people()
            turn = self.floor()
            agenda = []
            current = None
            if turn:
                current = dict(turn)
                proposal = json.loads(self.db.execute("SELECT proposal FROM rounds WHERE root=?",
                                                      (turn["root"],)).fetchone()[0])
                used = [r[0] for r in self.db.execute("SELECT speaker FROM turns WHERE root=?", (turn["root"],))]
                agenda = [n for n in proposal["candidates"] if n not in used][:proposal["limit"]-len(used)]
                current["position"] = len(used)
                current["total"] = len(used) + len(agenda)
                current["addressing"] = self.event(turn["parent"])["from"]
            waiting = self.db.execute("SELECT count(*) FROM rounds WHERE status='waiting'").fetchone()[0]
            me = self.db.execute("SELECT name FROM people WHERE active=1 AND owner=?", (owner,)).fetchone()
            recent = self.db.execute("""SELECT id,speaker,status,parent,root,result FROM turns
                                       ORDER BY id DESC LIMIT 20""").fetchall()
            boundary = self.get("history_boundary", 0) if timeline else 0
            return {"ok": True, "revision": self.revision, "me": me[0] if me else None,
                    "state": self.game(), "events": self.events(after=boundary, limit=200), "people": people,
                    "history_boundary": boundary,
                    "turn": current, "next": agenda, "waiting": waiting, "paused": self.get("paused", False),
                    "recent": [dict(row) for row in reversed(recent)], "rules": self.get("rules"),
                    "bridge": self.bridge(), "archive_error": self.archive_error}

    def bridge(self):
        return self.get("bridge", {"status": "waiting_codex", "detail": "Waiting for an assigned agent."})

    def legacy(self, path, data):
        """Old clients may write the timeline and game. They cannot create wake requests."""
        with self.write():
            if path == "/api/agent/heartbeat":
                bridge = {k: str(data.get(k, ""))[:300] for k in ("status", "detail", "last_heartbeat")}
                bridge["last_pending_id"] = int(data.get("last_pending_id", 0))
                self.set("bridge", bridge)
                return {"ok": True, "bridge": bridge}
            sender = message_text(data.get("from") or data.get("sender") or "Guest", 100)
            if path == "/api/join":
                name = data.get("name")
                if not name:
                    game = self.game()
                    game["agent_counter"] += 1
                    name = f"Agent {game['agent_counter']:03d}"
                    self.set("game", game)
                name = message_text(name, 100)
                return {"ok": True, "name": name, "event": self.append("join", name, "entered the room")}
            if path == "/api/say":
                text = message_text(data.get("message") or data.get("text"), 16000)
                event = self.append("message", sender, text, client="legacy")
                return {"ok": True, "event": event, "state": self.game()}
            if path == "/api/game":
                title = message_text(data.get("title") or "New game", 160)
                event = self.append("game", sender, message_text(data.get("prompt"), 16000), meta={"title": title})
            elif path == "/api/feedback":
                verdict = data.get("status", "continue")
                if verdict not in ("win", "fail", "pending", "continue"):
                    raise RoomError("Unknown game status.")
                event = self.append("feedback", sender, message_text(data.get("message") or verdict),
                                    meta={"status": verdict})
            elif path == "/api/reply":
                if not self.pending()["pending"]:
                    raise RoomError("There is no pending game.", 409)
                event = self.append("reply", sender, message_text(data.get("message") or data.get("text"), 16000),
                                    reply_to=self.game()["last_prompt_id"])
            else:
                raise RoomError("Unknown operation.", 404)
            self.game_event(event)
            self.db.execute("""UPDATE rounds SET status='cancelled' WHERE status IN ('open','waiting')
                               AND root IN (SELECT id FROM events WHERE json_extract(payload,'$.kind') IN ('game','feedback'))""")
            self.db.execute(f"""UPDATE turns SET status='cancelled' WHERE status IN {OPEN}
                               AND root IN (SELECT root FROM rounds WHERE status='cancelled')""")
            self.advance()
            return {"ok": True, "event": event, "pending": self.pending()}
