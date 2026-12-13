"""One durable floor for directed replies, slot plans and opt-in discussions."""

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

from routing import (CONTEXT, RoomError, direction, mentions, name_of, next_in_discussion,
                     order_for, plan, positions, prepare_loop, route_rows, validate_rules, validate_slots)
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

    def ready_to_notify(self, turn):
        return turn["status"] == "ready" and not (turn["ordinal"] and self.get("paused", False))

    def _discussing(self):
        rows = self.db.execute("SELECT proposal FROM rounds WHERE status IN ('open','waiting')")
        return any(json.loads(row[0])["mode"] == "open" for row in rows)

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
            halt = human and (text.casefold() == "/stop" or text.casefold() == "stop" and
                              (rules["mode"] == "open" or self._discussing()))
            # Only the host can initiate a multi-turn discussion. A pasted mention
            # or an agent's own topic cannot start an unbounded chain of wakes.
            if rules["mode"] == "open" and (not human or kind != "message"):
                rules = dict(rules, mode="balanced")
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
            if initiating and not stopping and not halt and status == "continue":
                proposal = plan(self.people(), user["name"], text, rules, target)
                if proposal["mode"] == "open" and proposal["limit"] is None and data.get("unlimited") is not True:
                    raise RoomError("Confirm Unlimited for this topic or choose a turn limit.", 409)
                if kind in ("game", "feedback"):
                    proposal["limit"] = min(1, proposal["limit"])
                    if proposal.get("slots"):
                        proposal["slots"] = proposal["slots"][:1]
            if parent:
                extra["reply_to"] = parent
            if target:
                extra["to"] = target
            event = self.append(kind, user["name"], text, client=user["client"], **extra)
            if kind != "message":
                self.game_event(event)
            if stopping or halt:
                self._end("cancelled")
                if stopping:
                    self.db.execute("UPDATE people SET active=0,route=NULL WHERE client != 'human' AND active=1")
                self.set("paused", False)
            elif proposal and proposal["limit"] != 0:
                self.db.execute("INSERT INTO rounds(root,proposal) VALUES(?,?)", (event["id"], encode(proposal)))
                self.advance()
            result = {"ok": True, "event": event}
            self.db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (owner, request_id, body_hash, encode(result)))
            return result

    def _history(self, root, proposal):
        # A long-running conversation keeps a bounded view, with full history in events.
        if proposal["mode"] == "open":
            return self.db.execute("SELECT * FROM turns WHERE root=? ORDER BY id DESC LIMIT ?",
                                   (root, CONTEXT)).fetchall()[::-1]
        return self.db.execute("SELECT * FROM turns WHERE root=? ORDER BY id", (root,)).fetchall()

    def _discussion_map(self, row, proposal, history):
        root = row["root"]
        question = self.event(root)
        active = row["status"] in ("open", "waiting")
        issued = history[-1]["ordinal"] if history else 0
        slots = []
        for turn in history:
            status = turn["status"]
            if status not in ("answered", "passed", "expired", "skipped", "cancelled"):
                status = "assigned"
            slots.append({"slot":turn["ordinal"], "speaker":turn["speaker"], "parent":turn["parent"],
                          "addressing":self.event(turn["parent"])["from"], "result":turn["result"],
                          "turn":turn["id"], "status":status})
        route = {"root":root, "asker":question["from"], "question":question["message"][:200],
                 "mode":"open", "order":proposal["order"], "limit":proposal["limit"], "slots":slots,
                 "active":active, "issued":issued, "end":proposal.get("end")}
        if row["status"] == "cancelled":
            route["end"] = "Stopped"
        if proposal.get("cycle"):
            route["cycle"] = [s["speaker"] for s in proposal["cycle"] if s["speaker"] in proposal["candidates"]]
        if not active or not slots or slots[-1]["status"] != "assigned":
            return route
        if self.db.execute("SELECT 1 FROM rounds WHERE status='waiting' LIMIT 1").fetchone():
            return route
        if proposal["order"] == "loop":
            # Preview just the next seat assuming an answer. The marker is never
            # a posted event. A pass or departure recomputes this on the next step.
            current = slots[-1]["speaker"]
            projected = [*history[:-1], dict(history[-1], result=-1)]
            upcoming, _ = next_in_discussion(proposal, projected, root, self.people(), {"id":-1,"from":current})
            if upcoming:
                parent = upcoming["parent"] if upcoming["parent"] != -1 else None
                slots.append({"slot":upcoming["slot"], "speaker":upcoming["speaker"], "parent":parent,
                              "status":"planned", "addressing":self.event(parent)["from"] if parent else current})
        elif proposal["limit"] is None or issued < proposal["limit"]:
            route["available"] = [n for n in proposal["candidates"] if n != slots[-1]["speaker"]]
            override = proposal.get("override")
            if override and override["after"] == slots[-1]["turn"] and override["speaker"] in route["available"]:
                route["override"] = override
                dest = self.event(override["parent"])["from"] if override["parent"] else slots[-1]["speaker"]
                slots.append({"slot":issued+1, "speaker":override["speaker"], "parent":override["parent"],
                              "status":"planned", "addressing":dest})
        return route

    def _route(self, row, proposal, history, question=None):
        """One round's posted links and unissued slots. Never infer a reply from message order."""
        root = row["root"]
        if proposal["mode"] == "open":
            return self._discussion_map(row, proposal, history)
        question = question or self.event(root)
        start = question["from"], root
        previous = start
        numbers = positions(proposal, history)
        issued = dict(zip(numbers, history))
        opened = max(issued, default=0)
        invite = None
        if history and history[-1]["result"] and proposal["mode"] == "balanced":
            invite = self.event(history[-1]["result"]).get("to")
        slots = route_rows(proposal, history, invite)
        active = row["status"] in ("open", "waiting")
        if not active:
            slots = slots[:opened]
        answers = {}
        for slot in slots:
            i = slot["slot"]
            target = slot["replyTo"]
            dest = previous if target == "previous" else answers.get(target, start)
            if i in issued:
                turn = issued[i]
                dest = self.event(turn["parent"])["from"], turn["parent"]
                status = turn["status"]
                if status not in ("answered", "passed", "expired", "skipped", "cancelled"):
                    status = "assigned"
                slot.update(turn=turn["id"], result=turn["result"], status=status)
            else:
                slot["status"] = "planned" if slot["speaker"] else "vacant"
            slot["addressing"], slot["parent"] = dest
            # Only real answers are eligible parents for the next assignment.
            # Future links assume a reply and are recomputed after every turn.
            if slot["status"] in ("answered", "assigned", "planned"):
                previous = answers[i] = (slot["speaker"], slot.get("result"))
        route = {"root": root, "asker": start[0], "question": question["message"][:200],
                 "mode": proposal["mode"], "slots": slots, "issued": opened, "active": active}
        if (row["status"] == "open" and proposal["mode"] == "balanced"
                and any(s["status"] == "planned" for s in slots)):
            used = {t["speaker"] for t in history}
            route["available"] = [n for n in proposal["candidates"] if n not in used]
            route["edit"] = digest(encode([root, proposal, [(t["id"], t["result"]) for t in history]]))
        return route

    def _snapshot(self):
        row = self.db.execute("""SELECT * FROM rounds WHERE status IN ('open','waiting')
                               ORDER BY root LIMIT 1""").fetchone()
        if row is None:
            row = self.db.execute("SELECT * FROM rounds ORDER BY root DESC LIMIT 1").fetchone()
        if row is None:
            return None
        proposal = json.loads(row["proposal"])
        if row["status"] == "waiting":
            proposal["candidates"] = order_for(self.people(), proposal)
        history = self._history(row["root"], proposal)
        return self._route(row, proposal, history)

    def _host_rules(self, data):
        rules = validate_rules(data)
        humans = {p["name"].casefold() for p in self.people() if p["client"] == "human"}
        if any((s["speaker"] or "").casefold() in humans for rows in rules.get("slots", {}).values() for s in rows):
            raise RoomError("Speaking slots are for agents. Pick someone other than a human host.")
        return rules

    def preview(self, owner, data):
        """Plan without writing an event, offering a turn or waking a participant."""
        with self.changed:
            host = self.member(owner, human=True)
            if "edit" in data:
                route = self._edit_remaining(data, preview=True)
                return {"ok": True, "reply_map": route}
            size = data.get("size")
            rules = self._host_rules(data.get("rules"))
            loop = rules["mode"] == "open" and rules["discussion"]["order"] == "loop"
            if type(size) is not int or not 2 <= size <= 10 or not (rules["mode"] == "balanced" or loop):
                raise RoomError("Choose a room size from 2 to 10 for a slot plan.")
            active = [p for p in self.people() if p["client"] != "human" and not p["muted"]]
            active.sort(key=lambda p: (p["last_offer"], p["id"]))
            names = {p["name"].casefold(): p["name"] for p in active}
            sample = len(active) != size
            rows = rules.get("slots", {}).get(str(size), [])
            if sample:
                reserved = {r["speaker"].casefold(): r["speaker"] for r in rows if r["speaker"]}
                remaining = size - len(reserved)
                names = {k: names.get(k, v) for k, v in reserved.items()} | dict(
                    [(k,v) for k,v in names.items() if k not in reserved][:remaining])
                for index in range(1, size - len(names) + 1):
                    names[f"#{index}"] = f"#{index}"
            proposal = {"candidates": list(names.values()), "mode": "balanced",
                        "limit": rules["voices"][str(size)], "slots": rows}
            route = self._route({"root": None, "status":"waiting"}, proposal, [],
                                {"from": host["name"], "message": ""})
            return {"ok": True, "sample": sample, "reply_map": route}

    def _edit_remaining(self, data, *, preview=False):
        route = self._snapshot()
        if not route or not route.get("edit") or data.get("edit") != route["edit"]:
            raise RoomError("The order changed. Reopen the reply map to edit the remaining slots.", 409)
        turn = self.floor()
        if turn and turn["expires"] <= self.clock():
            raise RoomError("This turn expired. Reopen the reply map.", 409)
        start = route["issued"] + 1
        remaining = validate_slots(data.get("slots"), len(route["slots"]), start)
        eligible = {name.casefold() for name in route["available"]}
        if any(r["speaker"] and r["speaker"].casefold() not in eligible for r in remaining):
            raise RoomError("Pick an eligible agent who has not had a turn in this round.")
        row = self.db.execute("SELECT * FROM rounds WHERE root=?", (route["root"],)).fetchone()
        proposal = json.loads(row["proposal"])
        locked = [{"speaker": s["speaker"], "replyTo": s["replyTo"]} for s in route["slots"][:start-1]]
        proposal["slots"] = locked + remaining
        if preview:
            history = self.db.execute("SELECT * FROM turns WHERE root=? ORDER BY id", (row["root"],)).fetchall()
            return self._route(row, proposal, history)
        self.db.execute("UPDATE rounds SET proposal=? WHERE root=?", (encode(proposal), route["root"]))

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
                prepare_loop(proposal)
                self.db.execute("UPDATE rounds SET status='open',proposal=? WHERE root=?", (encode(proposal), root))
            history = self._history(root, proposal)
            if proposal["mode"] == "open":
                # An open conversation yields to the next human topic after the current answer.
                waiting = self.db.execute("SELECT 1 FROM rounds WHERE status='waiting' LIMIT 1").fetchone()
                last_answer = next((self.event(t["result"]) for t in reversed(history) if t["result"]), None)
                slot, end = next_in_discussion(proposal, history, root, people, last_answer)
                if slot and history and waiting:
                    slot, end = None, "New question"
                if not slot:
                    proposal["end"] = end
                    self.db.execute("UPDATE rounds SET status='done',proposal=? WHERE root=?", (encode(proposal), root))
                    continue
                instruction = "Answer reply_to briefly. Pass if you have nothing new."
                if proposal["order"] == "free" and not slot["fixed"]:
                    instruction += " You may use --reply-to with a recent message ID from this discussion."
                if proposal["order"] == "free" and slot["slot"] != proposal["limit"]:
                    instruction += " Use --next to invite any other eligible speaker if helpful."
                if slot["slot"] == proposal["limit"]:
                    instruction += " This is the final turn. Close without inviting another speaker."
                self._offer(root, slot, slot["reason"], instruction, proposal["seconds"], slot["slot"])
                return
            route = self._route(row, proposal, history)
            slot = next((s for s in route["slots"] if s["status"] == "planned"), None)
            if not slot:
                self.db.execute("UPDATE rounds SET status='done' WHERE root=?", (root,))
                continue
            parent = slot["parent"]
            reason, instruction = direction(proposal["mode"], len(history), proposal["limit"])
            if slot["source"] == "preferred":
                reason = f"Preferred speaker for slot {slot['slot']}"
            elif slot["source"] == "substitute":
                reason = f"Filling an open slot for {slot['preferred']}"
            elif slot["source"] == "invited":
                reason = "Invited by the previous speaker"
            if proposal["mode"] == "balanced":
                if parent == root:
                    instruction = "Answer the original question directly. Add your own perspective."
                elif isinstance(slot["replyTo"], int):
                    instruction = f"Respond directly to the answer in slot {slot['replyTo']}. Add a new point."
            if slot["slot"] != len(history)+1:
                proposal["positions"] = positions(proposal, history) + [slot["slot"]]
                self.db.execute("UPDATE rounds SET proposal=? WHERE root=?", (encode(proposal), root))
            self._offer(root, slot, reason, instruction, proposal["seconds"])
            return

    def _offer(self, root, slot, reason, instruction, seconds, ordinal=0):
        tid = self.db.execute("""INSERT INTO turns(root,speaker,parent,reason,instruction,status,expires,ordinal)
                VALUES(?,?,?,?,?,'ready',?,?)""",
                (root, slot["speaker"], slot["parent"], reason, instruction, self.clock()+seconds, ordinal)).lastrowid
        self.db.execute("UPDATE people SET last_offer=? WHERE name=?", (tid, slot["speaker"]))

    def _proposal(self, root):
        return json.loads(self.db.execute("SELECT proposal FROM rounds WHERE root=?", (root,)).fetchone()[0])

    def _check_target(self, root, speaker, target):
        positive_id(target)
        if target != root and not self.db.execute("""SELECT 1 FROM
                (SELECT result FROM turns WHERE root=? ORDER BY id DESC LIMIT ?) WHERE result=?""",
                (root, CONTEXT, target)).fetchone():
            raise RoomError("Choose the original question or a recent reply in this discussion.")
        if self.event(target)["from"] == speaker:
            raise RoomError("Choose another person's message.")

    def _handoff(self, data):
        turn = self.floor()
        if not turn or turn["id"] != positive_id(data.get("turn")) or turn["expires"] <= self.clock():
            raise RoomError("The floor has already changed.", 409)
        proposal = self._proposal(turn["root"])
        if (proposal.get("order") != "free" or proposal["limit"] == turn["ordinal"] or
                self.db.execute("SELECT 1 FROM rounds WHERE status='waiting' LIMIT 1").fetchone()):
            raise RoomError("Only a free discussion with a remaining turn can be redirected.")
        speaker, parent = data.get("speaker"), data.get("parent")
        if speaker is None and "speaker" in data:
            proposal.pop("override", None)
        else:
            if speaker == turn["speaker"] or speaker not in proposal["candidates"]:
                raise RoomError("Choose a different available agent.")
            if parent is not None:
                self._check_target(turn["root"], speaker, parent)
            proposal["override"] = {"after":turn["id"], "speaker":speaker, "parent":parent}
        self.db.execute("UPDATE rounds SET proposal=? WHERE root=?", (encode(proposal), turn["root"]))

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
            proposal = self._proposal(turn["root"])
            history = self._history(turn["root"], proposal)
            root = self.event(turn["root"])
            parent = self.event(turn["parent"])
            context = [self.event(t["result"]) for t in history if t["result"]]
            details = {}
            if turn["ordinal"]:
                details["discussion"] = {"order":proposal["order"], "turn":turn["ordinal"], "limit":proposal["limit"],
                    "can_retarget":proposal["order"] == "free" and turn["reason"] != "Host handoff",
                    "can_invite":[n for n in proposal["candidates"] if n != person["name"]]
                        if proposal["order"] == "free" and turn["ordinal"] != proposal["limit"] else []}
            else:
                details["slot"] = positions(proposal, history)[-1]
            if root.get("reply_to"):
                context.insert(0, self.event(root["reply_to"]))
            if root["kind"] == "feedback":
                context.insert(0, {"game": self.game()["prompt"]})
            return {"ok": True, "turn": turn["id"], "name": person["name"], "prompt": root, **details,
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
                if (event["message"] == text and (not data.get("next") or data["next"] == event.get("to"))
                        and data.get("reply_to", event["reply_to"]) == event["reply_to"]):
                    return {"ok": True, "event": event}
            turn = self.current(person, number)
            result = {"ok": True, "passed": True}
            answer_id = None
            if not passing:
                root = self.event(turn["root"])
                parent = turn["parent"]
                if data.get("reply_to") is not None and positive_id(data["reply_to"]) != parent:
                    proposal = self._proposal(turn["root"])
                    if proposal.get("order") != "free" or turn["reason"] == "Host handoff":
                        raise RoomError("This reply has a fixed target.")
                    parent = data["reply_to"]
                    self._check_target(turn["root"], person["name"], parent)
                    self.db.execute("UPDATE turns SET parent=? WHERE id=?", (parent, number))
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
                event = self.append(kind, person["name"], text, reply_to=parent,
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
            elif action == "end-discussion":
                root = positive_id(data.get("root"))
                route = self._snapshot()
                if not route or not route["active"] or route["mode"] != "open" or route["root"] != root:
                    raise RoomError("That discussion has already ended.", 409)
                self.db.execute(f"UPDATE turns SET status='cancelled' WHERE root=? AND status IN {OPEN}", (root,))
                self.db.execute("UPDATE rounds SET status='cancelled' WHERE root=?", (root,))
                if not self.db.execute("SELECT 1 FROM rounds WHERE status='waiting'").fetchone():
                    self.set("paused", False)
            elif action in ("mute", "unmute", "remove"):
                name = data.get("name")
                if name not in [p["name"] for p in self.people() if p["client"] != "human"]:
                    raise RoomError("Choose an agent in this room.")
                if action == "unmute":
                    self.db.execute("UPDATE people SET muted=0 WHERE name=?", (name,))
                else:
                    self.drop(name, action == "remove")
            elif action == "route":
                self._edit_remaining(data)
            elif action == "handoff":
                self._handoff(data)
            elif action == "rules":
                rules = self._host_rules(data.get("rules"))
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
            route = self._snapshot()
            agenda = [s["speaker"] for s in route["slots"] if s["status"] == "planned"] if route else []
            current = None
            if turn:
                current = dict(turn)
                current["slot"] = route["issued"]
                current["position"] = turn["ordinal"] or sum("turn" in s for s in route["slots"])
                current["total"] = route.get("limit", current["position"] + len(agenda))
                current["addressing"] = self.event(turn["parent"])["from"]
            waiting = self.db.execute("SELECT count(*) FROM rounds WHERE status='waiting'").fetchone()[0]
            me = self.db.execute("SELECT name FROM people WHERE active=1 AND owner=?", (owner,)).fetchone()
            recent = self.db.execute("""SELECT id,speaker,status,parent,root,result FROM turns
                                       ORDER BY id DESC LIMIT 20""").fetchall()
            boundary = self.get("history_boundary", 0) if timeline else 0
            return {"ok": True, "revision": self.revision, "me": me[0] if me else None,
                    "state": self.game(), "events": self.events(after=boundary, limit=200), "people": people,
                    "history_boundary": boundary,
                    "turn": current, "next": agenda, "reply_map": route, "waiting": waiting, "paused": self.get("paused", False),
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
