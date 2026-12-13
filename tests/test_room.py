import copy
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from room import Room
from routing import DEFAULTS, RoomError, validate_rules


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.now = 1000
        self.room = Room(self.home, clock=lambda: self.now)
        self.room.join("host", {"name": "Host"})

    def tearDown(self):
        self.room.db.close()
        self.temp.cleanup()

    def agents(self, count):
        for i in range(count):
            name = f"Agent {i+1}"
            self.room.join(name, {"name": name, "client": ["codex","claude","agy"][i%3]}, True)

    def ask(self, text="What do you think?", **fields):
        data = {"message": text, "request_id": str(uuid.uuid4()), **fields}
        return self.room.send("host", data)["event"]

    def speak(self, message="My view", **fields):
        turn = self.room.floor()
        self.assertIsNotNone(turn)
        return self.room.answer(turn["speaker"], {"turn": turn["id"], "message": message, **fields})

    def control(self, action, **fields):
        return self.room.control("host", {"action": action, **fields})

    def drain(self):
        participants = []
        while self.room.floor():
            participants.append(self.room.floor()["speaker"])
            self.speak()
            self.assertLessEqual(len(participants), 50)
        return participants

    def test_every_size_round_limits_fairness_and_reply_chain(self):
        for n in range(2, 11):
            with self.subTest(n=n):
                self.agents(n)
                budget = DEFAULTS["voices"][str(n)]
                speakers = []
                for _ in range(n):
                    parent = self.ask()["id"]
                    seen = set()
                    for position in range(1,budget+1):
                        state = self.room.state()
                        turn = state["turn"]
                        self.assertEqual(turn["position"], position)
                        self.assertEqual(turn["parent"], parent)
                        self.assertNotIn(turn["speaker"], seen)
                        self.assertEqual(len(state["next"]), budget-position)
                        who = turn["speaker"]
                        speakers.append(who)
                        seen.add(who)
                        answer = self.speak()["event"]
                        self.assertEqual(answer["reply_to"], parent)
                        parent = answer["id"]
                    self.assertIsNone(self.room.floor())
                self.assertEqual(set(speakers[:n]), {f"Agent {i+1}" for i in range(n)})
                self.assertTrue(all(speakers.count(s) == budget for s in set(speakers)))

    def discussion(self, turns=5, order="free"):
        rules = dict(self.room.get("rules"), mode="open", discussion={"order":order,"turns":turns})
        self.control("rules", rules=rules)
        return rules

    def test_open_free_branch_invitation_repeat_and_bound(self):
        self.agents(5)
        self.discussion()
        root = self.ask()["id"]
        opener = self.room.floor()
        self.assertEqual(opener["speaker"], "Agent 1")
        a = self.speak(next="Agent 4")["event"]
        self.assertEqual(a["reply_to"], root)
        self.assertEqual(self.room.floor()["speaker"], "Agent 4")
        b = self.speak("Back to @Agent 1.")["event"]
        self.assertEqual(self.room.floor()["speaker"], "Agent 1")
        c = self.speak(reply_to=root, next="Agent 3")["event"]
        self.assertEqual(c["reply_to"], root)
        d = self.speak(reply_to=a["id"])["event"]
        self.assertEqual(d["reply_to"], a["id"])
        last = self.room.floor()
        self.assertEqual(last["speaker"], "Agent 2")
        packet = self.room.take(last["speaker"])
        self.assertEqual(packet["reply_to"], d)
        self.assertEqual(packet["round"], [a,b,c,d])
        self.assertEqual(packet["discussion"]["can_invite"], [])
        self.assertEqual(packet["discussion"]["turn"], 5)
        self.speak(next="Agent 3")
        route = self.room.state()["reply_map"]
        self.assertEqual(route["end"], "Turn limit reached")
        self.assertEqual([s["parent"] for s in route["slots"]], [root,a["id"],root,a["id"],d["id"]])
        self.assertIsNone(self.room.floor())

    def test_manual_handoff_is_one_use_and_keeps_the_correct_parent(self):
        self.agents(4)
        self.discussion(6)
        other = self.ask("@Agent 4")["id"]
        self.speak()
        root = self.ask()["id"]
        first = self.speak()["event"]
        turn = self.room.floor()["id"]
        for speaker, parent in [("Agent 2",root),("Host",root),("Agent 1",first["id"]),("Agent 3",other)]:
            with self.assertRaises(RoomError):
                self.control("handoff",turn=turn,speaker=speaker,parent=parent)
        with self.assertRaises(RoomError):
            self.room.control("Agent 3", {"action":"handoff","turn":turn,"speaker":"Agent 4"})
        self.control("handoff",turn=turn,speaker="Agent 4",parent=first["id"])
        self.assertEqual(self.room.state()["next"], ["Agent 4"])
        self.speak(next="Agent 3")
        self.assertEqual(self.room.floor()["speaker"], "Agent 4")
        self.assertFalse(self.room.take("Agent 4")["discussion"]["can_retarget"])
        with self.assertRaises(RoomError):
            self.speak(reply_to=root)
        with self.assertRaises(RoomError):
            self.control("handoff",turn=turn,speaker=None)
        answer = self.speak(next="Agent 2")["event"]
        self.assertEqual(answer["reply_to"], first["id"])
        self.assertEqual(self.room.floor()["speaker"], "Agent 2")
        self.assertEqual(self.room.state()["next"], [])
        with self.assertRaises(RoomError):
            self.speak(reply_to=other)
        self.control("handoff",turn=self.room.floor()["id"],speaker="Agent 3")
        self.control("handoff",turn=self.room.floor()["id"],speaker=None)
        self.assertEqual(self.room.state()["next"], [])

    def test_repeat_slots_follow_the_same_lap_with_pass_and_departure(self):
        self.agents(8)
        self.slot_rules(8,[(1,"question"),(4,1),(8,1),(7,"previous")])
        self.discussion(10,"loop")
        prompt = self.ask()["id"]
        self.assertEqual(self.room.floor()["speaker"],"Agent 1")
        self.speak(**{"pass": True})
        self.assertEqual(self.room.floor()["parent"],prompt)
        self.speak(next="Agent 6")
        self.assertEqual(self.room.floor()["speaker"],"Agent 8")
        self.assertEqual(self.room.floor()["parent"],prompt)
        self.speak()
        self.speak()
        a = self.speak()["event"]
        self.assertEqual(a["reply_to"],prompt)
        self.speak()
        self.assertEqual(self.room.floor()["parent"],a["id"])
        self.room.leave("Agent 7")
        self.assertEqual(self.drain(),["Agent 8","Agent 1","Agent 4","Agent 8"])
        self.assertEqual(self.room.state()["reply_map"]["issued"],10)

    def test_discussion_limit_one_ten_and_custom_with_pause_and_host_interrupt(self):
        self.agents(3)
        for limit in (1,10,23):
            self.discussion(limit)
            self.ask()
            speakers = self.drain()
            self.assertEqual(len(speakers),limit)
            self.assertTrue(all(a!=b for a,b in zip(speakers,speakers[1:])))
        self.ask()
        self.control("pause")
        self.speak()
        self.assertIsNone(self.room.floor())
        self.assertTrue(self.room.state()["reply_map"]["active"])
        self.control("resume")
        self.assertEqual(self.room.state()["turn"]["position"],2)
        follow = self.ask("@Agent 2, one more.")["id"]
        self.speak()
        self.assertEqual(self.room.floor()["root"],follow)
        self.assertEqual(self.drain(),["Agent 2"])

    def test_two_through_ten_linked_laps_use_actual_answers(self):
        for size in range(2,11):
            with self.subTest(size=size):
                self.agents(size)
                rules = self.slot_rules(size,[(i, "previous" if i > 1 else "question") for i in range(1,size+1)])
                options = {"turns":2*size+1, "order":"loop", "linkLaps":True}
                self.control("rules",rules=dict(rules,mode="open",discussion=options))
                parent = self.ask()["id"]
                for i in range(2*size+1):
                    turn = self.room.floor()
                    self.assertEqual(turn["speaker"], f"Agent {1+i%size}")
                    self.assertEqual(turn["parent"],parent)
                    state = self.room.state()
                    if i < 2*size:
                        self.assertEqual(state["next"],[f"Agent {1+(i+1)%size}"])
                        self.assertEqual(state["reply_map"]["slots"][-1]["addressing"],turn["speaker"])
                    else:
                        self.assertEqual(state["next"],[])
                    parent = self.speak()["event"]["id"]
                self.assertIsNone(self.room.floor())

    def test_unlimited_is_human_opt_in_has_bounded_context_and_stops(self):
        self.agents(3)
        self.discussion(None)
        with self.assertRaises(RoomError):
            self.ask()
        self.assertIsNone(self.room.floor())
        self.room.send("Agent 2",{"message":"Agent topic","request_id":"a","ask":True,"unlimited":True})
        self.assertEqual(len(self.drain()),2)
        root = self.ask(unlimited=True)["id"]
        self.assertIsNone(self.room.state()["turn"]["total"])
        oldest = self.speak()["event"]
        for i in range(39):
            self.speak(str(i))
        current = self.room.floor()
        who = current["speaker"]
        self.assertEqual(current["ordinal"],41)
        packet = self.room.take(who)
        self.assertLessEqual(len(packet["round"]),12)
        self.assertLessEqual(len(self.room.state()["reply_map"]["slots"]),12)
        self.assertEqual(packet["prompt"]["id"],root)
        with self.assertRaises(RoomError):
            self.speak(reply_to=oldest["id"])
        self.control("end-discussion",root=root)
        with self.assertRaises(RoomError):
            self.room.answer(who,{"turn":current["id"],"message":"Too late"})
        self.assertIsNone(self.room.floor())
        self.ask(unlimited=True)
        with self.assertRaises(RoomError):
            self.control("end-discussion",root=root)
        self.ask("stop")
        self.assertIsNone(self.room.floor())
        self.assertEqual(len(self.room.people()),4)
        self.ask("@all")
        self.assertEqual(len(self.drain()),3)

    def test_unanswered_topics_never_keep_waking_agents(self):
        self.agents(3)
        for mode in ("free","loop"):
            self.discussion(None,mode)
            self.ask(unlimited=True)
            self.speak(**{"pass":True})
            self.control("skip",turn=self.room.floor()["id"])
            self.now += 181
            with self.room.write():
                self.room.advance()
            self.assertIsNone(self.room.floor())
            self.assertEqual(self.room.state()["reply_map"]["end"],"No more replies")
        self.ask(unlimited=True)
        self.control("mute",name="Agent 1")
        self.control("mute",name="Agent 2")
        if self.room.floor():
            self.speak()
        self.assertIsNone(self.room.floor())
        with self.assertRaises(RoomError):
            self.ask(unlimited=True)

    def test_restarted_discussion_needs_resume_and_rejects_malformed_rules(self):
        self.agents(3)
        rules = self.discussion(None)
        for bad in [None,{},{"order":"bad","turns":5},{"order":"free","turns":True},
                    {"order":"free","turns":-1},{"order":"loop","turns":10001},{"order":"loop","turns":"5"}]:
            with self.assertRaises(RoomError):
                self.control("rules",rules=dict(rules,discussion=bad))
        self.ask(unlimited=True)
        self.speak()
        self.room.db.close()
        self.room = Room(self.home,clock=lambda:self.now)
        self.assertTrue(self.room.get("paused"))
        self.assertFalse(self.room.ready_to_notify(self.room.floor()))
        self.speak()
        self.assertIsNone(self.room.floor())
        self.control("resume")
        self.assertEqual(self.room.floor()["ordinal"],3)

    def test_upgrade_existing_database_preserves_old_turns_and_single_floor(self):
        self.agents(2)
        self.ask()
        self.speak()
        original = dict(self.room.floor())
        del original["ordinal"]
        original_events = self.room.events()
        self.room.db.close()
        db = sqlite3.connect(self.home/"room.sqlite3")
        db.executescript("""ALTER TABLE turns RENAME TO original;
            CREATE TABLE turns(id INTEGER PRIMARY KEY,root INTEGER,speaker TEXT,parent INTEGER,
            reason TEXT,instruction TEXT,status TEXT,expires REAL,result INTEGER,warning TEXT,UNIQUE(root,speaker));
            INSERT INTO turns SELECT id,root,speaker,parent,reason,instruction,status,expires,result,warning FROM original;
            DROP TABLE original;
            CREATE UNIQUE INDEX one_speaker ON turns((1)) WHERE status='ready';""")
        db.close()
        self.room = Room(self.home,clock=lambda:self.now)
        self.assertEqual(dict(self.room.floor()),dict(original,ordinal=0))
        self.assertEqual(self.room.events(),original_events)
        self.assertEqual(self.room.db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
        self.assertEqual(self.room.db.execute("PRAGMA foreign_key_check").fetchall(),[])
        self.speak()
        self.discussion(5)
        self.ask()
        self.assertEqual(len(self.drain()),5)

    def test_direct_typo_and_unicode(self):
        self.agents(10)
        self.ask("@Agent 10, please answer.")
        self.assertEqual(self.drain(), ["Agent 10"])
        self.ask("@agent 2 and @Agent 3 and @Agent 2")
        self.assertEqual(self.drain(), ["Agent 2","Agent 3"])
        with self.assertRaises(RoomError):
            self.ask("@Absent, why?")
        self.assertIsNone(self.room.floor())
        self.room.join("晴天", {"name":"晴天","client":"other"}, True)
        self.ask("@晴天 こんにちは")
        self.assertEqual(self.drain(), ["晴天"])
        self.room.join("second", {"name":"Second host"})
        self.ask("@Second host")
        self.assertIsNone(self.room.floor())

    def slot_rules(self, count, rows):
        rules = copy.deepcopy(DEFAULTS)
        rules["voices"][str(count)] = len(rows)
        rules["slots"] = {str(count): [
            {"speaker": f"Agent {n}" if isinstance(n, int) else n, "replyTo": target}
            for n, target in rows
        ]}
        self.control("rules", rules=rules)
        return rules

    def test_slot_plans_for_every_size_preview_matches_real_assignments(self):
        for size in range(2, 11):
            self.agents(size)
            self.slot_rules(size, [(size-i, "question" if i == 0 else (i+1)//2) for i in range(size)])
            question = self.ask()
            answers = [question]
            initial = self.room.state()["reply_map"]
            self.assertEqual(len(initial["slots"]), size)
            for i, planned in enumerate(initial["slots"]):
                who = f"Agent {size-i}"
                parent = answers[(i+1)//2]
                current = self.room.state()
                self.assertEqual(planned["speaker"], who)
                self.assertEqual(planned["addressing"], parent["from"])
                self.assertEqual(current["turn"]["addressing"], parent["from"])
                self.assertEqual(current["turn"]["slot"], i+1)
                self.assertEqual(current["next"], [f"Agent {j}" for j in range(size-i-1,0,-1)])
                taken = self.room.take(who)
                self.assertEqual(taken["reply_to"], parent)
                self.assertEqual(taken["prompt"], question)
                answer = self.speak()["event"]
                self.assertEqual(answer["reply_to"], parent["id"])
                answers.append(answer)
            self.assertIsNone(self.room.floor())
            finished = self.room.state()["reply_map"]
            self.assertFalse(finished["active"])
            self.assertEqual([s["result"] for s in finished["slots"]], [a["id"] for a in answers[1:]])

    def test_previews_never_write_or_wake_and_live_edits_are_not_saved_until_confirmed(self):
        self.agents(5)
        rules = self.slot_rules(5, [(None, "question"), (4, 1), (1, "question")])
        before = self.room.db.total_changes
        result = self.room.preview("host", {"size":5, "rules":rules})
        sample = self.room.preview("host", {"size":10, "rules":rules})
        self.assertTrue(sample["sample"])
        self.assertFalse(result["sample"])
        with self.assertRaises(RoomError):
            self.room.preview("Agent 2", {"size":5, "rules":rules})
        self.assertIsNone(self.room.floor())
        self.assertEqual(self.room.db.total_changes, before)
        self.ask()
        state = self.room.state()
        for actual, planned in zip(state["reply_map"]["slots"],result["reply_map"]["slots"]):
            self.assertEqual(actual["speaker"],planned["speaker"])
            self.assertEqual(actual["addressing"],planned["addressing"])
        before = self.room.db.total_changes
        test = self.room.preview("host", {"edit":state["reply_map"]["edit"], "slots":[
            {"speaker":"Agent 3","replyTo":"question"},{"speaker":"Agent 4","replyTo":2}]})
        self.assertEqual(test["reply_map"]["slots"][2]["addressing"], "Agent 3")
        self.assertEqual(self.room.state(),state)
        self.assertEqual(self.room.db.total_changes,before)

    def test_reserve_later_preference_and_honor_explicit_audience(self):
        self.agents(5)
        self.slot_rules(5, [(None, "question"), ("aGENT 1", 1), (None, "previous")])
        self.ask()
        self.assertEqual(self.room.floor()["speaker"], "Agent 2")
        self.speak(next="Agent 5")
        self.assertEqual(self.drain(), ["Agent 1", "Agent 3"])
        q = self.ask("@agent 5 @AGENT 4, compare.")
        self.assertNotIn("edit", self.room.state()["reply_map"])
        self.assertEqual(self.drain(), ["Agent 5", "Agent 4"])
        self.assertEqual([s["parent"] for s in self.room.state()["reply_map"]["slots"]], [q["id"]]*2)
        self.ask("@all")
        self.assertTrue(all(s["addressing"]=="Host" for s in self.room.state()["reply_map"]["slots"]))
        self.assertEqual(len(self.drain()), 5)

    def test_slot_fallback_and_gaps_after_departure(self):
        self.agents(5)
        self.slot_rules(5, [(2,"question"),(1,1),(3,2),(4,"previous"),(5,3)])
        q = self.ask()
        self.room.leave("Agent 1")
        self.speak()
        self.assertEqual(self.room.state()["turn"]["slot"], 3)
        self.assertEqual(self.room.take("Agent 3")["reply_to"], q)
        self.room.answer("Agent 3", {"turn": self.room.floor()["id"], "pass": True})
        self.assertEqual(self.room.take("Agent 4")["reply_to"]["from"], "Agent 2")
        self.speak()
        self.assertEqual(self.room.take("Agent 5")["reply_to"], q)
        self.speak()
        steps = self.room.state()["reply_map"]["slots"]
        self.assertEqual([s["status"] for s in steps], ["answered","vacant","passed","answered","answered"])
        self.assertEqual([s["slot"] for s in steps], [1,2,3,4,5])

    def test_edit_remaining_keeps_current_turn_rejects_stale_and_does_not_persist(self):
        self.agents(5)
        self.slot_rules(5, [(1,"question"), (2,"previous"), (3,"previous")])
        self.ask()
        self.ask("Another question")
        state = self.room.state()
        original = state["reply_map"]["edit"]
        override = [{"speaker":"Agent 5","replyTo":"question"},{"speaker":"Agent 4","replyTo":1}]
        def edit(rows, key=original):
            self.control("route", edit=key, slots=rows)
        with self.assertRaises(RoomError):
            self.room.control("Agent 1", {"action":"route", "edit":original, "slots":override})
        for invalid in [[], override[:1], [dict(override[0],speaker="Agent 1"),override[1]],
                        [dict(override[0],speaker="Missing"),override[1]],
                        [dict(override[0],replyTo=2),override[1]]]:
            with self.assertRaises(RoomError):
                edit(invalid)
        edit(override)
        self.assertEqual(self.room.state()["turn"], state["turn"])
        self.assertEqual(self.room.state()["next"], ["Agent 5","Agent 4"])
        with self.assertRaises(RoomError):
            edit(override)
        current = self.room.state()["reply_map"]["edit"]
        self.speak()
        with self.assertRaises(RoomError):
            edit(override, current)
        self.assertEqual(self.room.take("Agent 5")["reply_to"]["from"], "Host")
        self.speak()
        self.assertEqual(self.room.take("Agent 4")["reply_to"]["from"], "Agent 1")
        self.speak()
        self.assertEqual(self.drain(), ["Agent 1","Agent 2","Agent 3"])

    def test_slot_rules_persist_and_reject_bad_references(self):
        self.agents(5)
        rules = self.slot_rules(5, [(5,"question"),("Missing",1),(1,"previous")])
        self.room.db.close()
        self.room = Room(self.home,clock=lambda:self.now)
        self.assertEqual(self.room.get("rules"), rules)
        self.ask()
        self.assertEqual(self.drain(), ["Agent 5","Agent 2","Agent 1"])
        for slots in (None, {"1":[]}, {"5":[]}, {"5":[1,2,3]}):
            with self.assertRaises(RoomError):
                validate_rules(dict(rules,slots=slots))
        for bad in ({"replyTo":True}, {"replyTo":2}, {"replyTo":4}, {"replyTo":0}, {"replyTo":{}},
                    {"speaker":"AGENT 5"}, {"speaker":"@bad"}, {"other":1}):
            copy_rules = copy.deepcopy(rules)
            copy_rules["slots"]["5"][1].update(bad)
            with self.assertRaises(RoomError):
                self.control("rules",rules=copy_rules)
        self.assertEqual(self.room.get("rules"), rules)

    def test_two_instances_of_the_same_client_stay_separate(self):
        data = {"client":"claude", "name":"Oak", "delivery":"listen", "session":"one"}
        self.room.join("oak", data, True)
        with self.assertRaises(RoomError):
            self.room.join("oak", dict(data,session="two"), True)
        with self.assertRaises(RoomError):
            self.room.join("elm", dict(data,name="Elm"), True)
        self.room.join("elm", dict(data,name="Elm",session="two"), True)
        self.ask("@Elm")
        with self.assertRaises(RoomError):
            self.room.take("oak", 1)
        self.room.answer("elm",{"turn":1, "message":"Here."})
        self.assertIsNone(self.room.floor())
        public = json.dumps(self.room.state())
        self.assertNotIn('"owner":',public)
        self.assertNotIn('"route":',public)

    def test_waiting_topics_keep_their_original_rules_and_eligible_names(self):
        self.agents(6)
        self.ask("One", to="Agent 1")
        self.ask("Two")
        self.control("rules", rules=dict(DEFAULTS,mode="direct",seconds=30))
        self.agents(7)
        self.speak()
        self.assertEqual(self.room.floor()["expires"],self.now+DEFAULTS["seconds"])
        self.assertEqual(self.drain(),["Agent 2","Agent 3","Agent 4","Agent 5"])
        self.ask("New, direct only")
        self.assertIsNone(self.room.floor())

    def test_passed_opener_and_oversize_roster(self):
        self.agents(12)
        prompt = self.ask()
        self.room.answer("Agent 1", {"turn":1,"pass":True})
        self.assertEqual(self.room.floor()["parent"],prompt["id"])
        self.assertEqual(self.drain(),["Agent 2","Agent 3","Agent 4","Agent 5"])
        self.ask("@everyone, answer once.")
        self.assertEqual(len(set(self.drain())),12)

    def test_reply_to_quote_is_direct_and_all_is_bounded(self):
        self.agents(6)
        self.ask(to="Agent 1")
        answer = self.speak()["event"]
        self.ask("Follow up",reply_to=answer["id"])
        self.assertEqual(self.drain(), ["Agent 1"])
        root = self.ask("@all describe your point")
        for _ in range(6):
            self.assertEqual(self.room.floor()["parent"],root["id"])
            self.speak("@Agent 1 another round?")
        self.assertIsNone(self.room.floor())

    def test_handoff_uses_existing_budget_and_no_repeats(self):
        self.agents(7)
        self.ask()
        self.speak("One", next="Agent 7")
        self.assertEqual(self.room.floor()["speaker"],"Agent 7")
        self.speak("@Agent 1, you already answered.")
        self.assertEqual(self.drain(), ["Agent 2","Agent 3"])
        self.assertIsNone(self.room.floor())

    def test_agent_initiated_topic_and_announcement(self):
        self.agents(3)
        self.room.send("Agent 1", {"message":"An announcement","request_id":"1"})
        self.assertIsNone(self.room.floor())
        self.room.send("Agent 1", {"message":"A thought?","request_id":"2","ask":True})
        with self.assertRaises(RoomError):
            self.room.send("Agent 2", {"message":"interrupt","request_id":"3","ask":True})
        self.assertEqual(self.drain(), ["Agent 2","Agent 3"])

    def test_pause_skip_timeout_stop_and_late_reply(self):
        self.agents(4)
        self.ask()
        first = self.room.floor()
        self.control("pause")
        self.control("skip", turn=first["id"])
        self.assertIsNone(self.room.floor())
        self.ask("Another topic")
        self.assertEqual(self.room.state()["waiting"], 1)
        self.control("resume")
        self.now += 200
        with self.room.write():
            self.room.advance()
        self.assertEqual(self.room.floor()["speaker"], "Agent 3")
        with self.assertRaises(RoomError):
            self.room.answer("Agent 1", {"turn":first["id"], "message":"late"})
        self.control("stop")
        self.assertIsNone(self.room.floor())
        self.assertEqual(self.room.state()["waiting"],0)
        self.assertEqual([r["status"] for r in self.room.state()["recent"]], ["skipped","expired","cancelled"])

    def test_late_arrival_departure_mute_and_exit(self):
        self.agents(3)
        self.ask()
        self.agents(4)
        self.room.leave("Agent 1")
        self.control("mute",name="Agent 2")
        self.assertEqual(self.drain(), ["Agent 3"])
        self.ask("@all")
        self.assertEqual(set(self.drain()), {"Agent 3","Agent 4"})
        self.control("unmute",name="Agent 2")
        self.ask()
        self.ask("-exit")
        self.assertIsNone(self.room.floor())
        self.assertEqual([p["name"] for p in self.room.people()],["Host"])

    def test_duplicate_identity_and_route(self):
        thread = str(uuid.uuid4())
        data = {"name":"Ibis","client":"codex","delivery":"queue","thread":thread}
        self.room.join("private",data,True)
        self.room.join("private",data,True)
        self.assertEqual(len(self.room.events()),2)
        with self.assertRaises(RoomError):
            self.room.join("imposter",dict(data,name="IBIS"),True)
        with self.assertRaises(RoomError):
            self.room.join("other",dict(data,name="Another"),True)
        with self.assertRaises(RoomError):
            self.room.join("unknown",dict(data,thread="invalid"),True)
        with self.assertRaises(RoomError):
            self.room.control("private",{"action":"stop"})
        self.assertNotIn(thread,json.dumps(self.room.state()))
        self.assertNotIn("private",json.dumps(self.room.state()))

    def test_concurrent_prompts_and_idempotent_answers(self):
        self.agents(2)
        barrier = threading.Barrier(8)
        def send(i):
            barrier.wait()
            return self.ask("A",request_id="same" if i < 4 else str(i),to="Agent 1")["id"]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(send, range(8)))
        self.assertEqual(len(set(results)),5)
        self.assertEqual(self.room.state()["waiting"],4)
        with self.assertRaises(RoomError):
            self.ask("changed",request_id="same")
        t = self.room.floor()["id"]
        with self.assertRaises(RoomError):
            self.room.answer("Agent 2",{"turn":t,"message":"wrong agent"})
        def reply(_):
            return self.room.answer("Agent 1",{"turn":t,"message":"once"})["event"]["id"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(len(set(pool.map(reply,range(6)))),1)
        self.assertEqual(self.drain(), ["Agent 1"]*4)
        self.assertEqual(sum(e["message"]=="once" for e in self.room.events()),1)

    def test_direct_and_custom_modes_and_invalid_import(self):
        self.agents(10)
        rules = copy.deepcopy(DEFAULTS)
        rules["voices"]["10"] = 2
        self.control("rules",rules=rules)
        self.ask()
        self.assertEqual(len(self.drain()),2)
        self.assertEqual(json.loads((self.home/"rules.json").read_text()),rules)
        rules["mode"] = "direct"
        self.control("rules",rules=rules)
        self.ask()
        self.assertIsNone(self.room.floor())
        self.ask("@Agent 4?")
        self.assertEqual(self.drain(),["Agent 4"])
        rules["mode"] = "everyone"
        self.control("rules",rules=rules)
        self.ask()
        self.assertEqual(len(self.drain()),10)
        for broken in (None,{},dict(rules,seconds=4),dict(rules,mode="unknown"),
                       dict(rules,voices={"2":3}),dict(rules,run="anything")):
            with self.assertRaises(RoomError):
                validate_rules(broken)
        self.assertEqual(self.room.get("rules"),rules)

    def test_restart_recovers_a_dispatch_without_a_second_wake(self):
        self.agents(2)
        self.ask()
        with self.room.write():
            self.room.db.execute("UPDATE turns SET status='sending'")
        self.room.db.close()
        self.room = Room(self.home,clock=lambda:self.now)
        self.assertEqual(self.room.floor()["status"], "unconfirmed")
        self.assertEqual(self.room.take("Agent 1",1)["turn"],1)
        self.speak()
        self.assertEqual(self.drain(), ["Agent 2"])

    def test_old_clients_never_invoke_the_dispatcher(self):
        self.agents(2)
        for path, data in [("join",{}),("say",{"from":"Guest","message":"@all"}),
                           ("game",{"prompt":"Question?"}),("reply",{"message":"yes"}),
                           ("feedback",{"status":"win"})]:
            self.room.legacy("/api/"+path,data)
            self.assertIsNone(self.room.floor())
        self.assertEqual(self.room.game()["status"],"win")
        self.assertFalse(self.room.pending()["pending"])

    def test_archive_migration_replay_and_conflict(self):
        archive = self.home / "old"
        archive.mkdir()
        original = b'{"id":1,"kind":"message","from":"Old","message":"old topic"}\n'
        events = archive / "game_events.jsonl"
        events.write_bytes(original)
        (archive / "game_state.json").write_text('{"last_event_id":1,"status":"waiting_feedback"}')
        restored = Room(self.home/"restored",archive)
        self.assertEqual(restored.state(timeline=True)["events"],[])
        self.assertEqual(restored.state(timeline=True)["history_boundary"],1)
        self.assertEqual(restored.game()["status"],"waiting_feedback")
        self.assertIsNone(restored.floor())
        self.assertEqual(events.read_bytes(),original)
        restored.join("one",{"name":"New"})
        restored.db.close()
        self.assertTrue(events.read_bytes().startswith(original))
        restored = Room(self.home/"restored",archive)
        self.assertEqual(len(restored.events()),2)
        self.assertEqual([e["id"] for e in restored.state(timeline=True)["events"]],[2])
        restored.db.close()
        self.assertEqual(len(events.read_text().splitlines()),2)
        events.write_bytes(original.replace(b"old topic", b"conflict"))
        with self.assertRaises(RoomError):
            Room(self.home/"restored",archive)

    def test_archive_without_final_newline(self):
        archive = self.home/"log"
        archive.mkdir()
        events = archive/"game_events.jsonl"
        event = '{"id":1,"from":"Guest","message":"Hello","kind":"message"}'
        events.write_bytes(event.encode())
        (archive/"game_state.json").write_text('{"last_event_id":1}')
        restored = Room(self.home/"log-test",archive)
        try:
            self.assertEqual(events.read_bytes(),event.encode())
            restored.join("person",{"name":"Second"})
            self.assertEqual([json.loads(s)["id"] for s in events.read_text().splitlines()],[1,2])
        finally:
            restored.db.close()


if __name__ == "__main__":
    unittest.main()
