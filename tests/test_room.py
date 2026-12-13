import copy
import json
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
