"""Exercise the real HTTP server and installed helpers without using model accounts."""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import install
from delivery import wake
from server import Server


class StartupTests(unittest.TestCase):
    def test_ten_first_joins_share_one_server_and_log(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = {**os.environ, "AGENT_HANGOUT_HOME": directory,
                   "AGENT_HANGOUT_PORT": str(port), "PYTHONUTF8": "1"}
            command = [sys.executable, str(ROOT / "scripts/hangout.py")]
            gate = threading.Barrier(10)

            def cli(*args):
                result = subprocess.run([*command, *args], env=env, cwd=data,
                                        capture_output=True, text=True, timeout=35)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                return json.loads(result.stdout)

            def join(i):
                gate.wait(timeout=10)
                return cli("join", "--client", "other", "--name", f"Member {i}", "--delivery", "manual")

            try:
                with ThreadPoolExecutor(max_workers=10) as pool:
                    joined = list(pool.map(join, range(10)))
                self.assertEqual(len({item["name"] for item in joined}), 10)
                self.assertEqual(len(cli("status")["people"]), 10)
                log = (data / "server.log").read_text("utf-8").splitlines()
                self.assertEqual(log, [f"Agent Hangout is listening at http://127.0.0.1:{port}"])
            finally:
                if (data / "local.key").exists():
                    cli("stop")


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.data = self.home / ".agent-hangout"
        self.calls = []
        self.woken = threading.Event()
        self.host = secrets.token_hex(32)
        self.client = build_opener(ProxyHandler({}))

        def send(route, turn):
            self.calls.append((route,turn))
            self.woken.set()
            return "queued", None

        self.server = Server(self.data, 0, send=send)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval":.05})
        self.thread.start()
        self.api("/v2/join", {"name":"Host"})

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(5)
        self.server.server_close()
        self.temp.cleanup()

    def api(self,path,body=None,**extra):
        headers = {"Content-Type":"application/json", "Authorization":"Bearer "+self.host, **extra}
        data = json.dumps(body).encode() if body is not None else None
        with self.client.open(Request(self.url+path, data, headers),timeout=5) as response:
            return json.load(response)

    def ask(self, message):
        return self.api("/v2/send", {"message":message,"request_id":str(uuid.uuid4())})

    def cli(self, *args, bundle=ROOT, thread=None, wait=False):
        env = {**os.environ, "AGENT_HANGOUT_HOME":str(self.data),
               "AGENT_HANGOUT_PORT":str(self.server.server_port), "PYTHONUTF8":"1"}
        for key in ("CODEX_THREAD_ID","CLAUDE_CODE_SESSION_ID","AGY_CONVERSATION_ID"):
            env.pop(key,None)
        if thread:
            env["CODEX_THREAD_ID"] = thread
        cmd = [sys.executable,str(bundle/"scripts"/"hangout.py"),*args]
        proc = subprocess.Popen(cmd, cwd=self.home, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8")
        if wait:
            return proc
        return self.collect(proc)

    def collect(self, proc):
        try:
            stdout,stderr = proc.communicate(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            self.fail("CLI did not return.")
        self.assertEqual(proc.returncode,0,stderr+stdout)
        return json.loads(stdout)

    def ready(self, name):
        room = self.server.room
        with room.changed:
            self.assertTrue(room.changed.wait_for(lambda:name in room.listeners, timeout=8))

    def test_three_clients_one_shot_stream_and_zero_idle_wakes(self):
        packages = install.install(self.home, ["codex","claude","agy"])
        self.assertEqual(len(packages),4)
        for package in packages:
            self.assertTrue(install.identical(package))
        unnamed = self.cli("join","--client","agy",bundle=packages[3])
        self.assertTrue(unnamed["needs_name"])
        self.assertIn("--name",unnamed["prompt"])
        self.assertEqual(len(self.api("/api/state")["people"]),1)
        for client, name, bundle in [("claude","Oak",packages[2]),("agy","Elm",packages[3])]:
            self.cli("join","--client",client,"--name",name,bundle=bundle)
        listeners = []
        try:
            for client, name, bundle in [("claude","Oak",packages[2]),("agy","Elm",packages[3])]:
                listeners.append(self.cli("wait","--client",client,"--name",name,bundle=bundle,wait=True))
                self.ready(name)
            self.assertFalse(self.woken.wait(.1))
            self.assertTrue(all(p.poll() is None for p in listeners))
            self.ask("Tell me something new.")
            oak = self.collect(listeners[0])
            self.assertIsNone(listeners[1].poll())
            self.cli("reply","--client","claude","--name","Oak","--turn",str(oak["turn"]),
                     "--message","Try this.","--next","Elm",bundle=packages[2])
            elm = self.collect(listeners[1])
            self.assertEqual(elm["reply_to"]["message"],"Try this.")
            self.cli("pass","--client","agy","--name","Elm","--turn",str(elm["turn"]),bundle=packages[3])
            self.assertIsNone(self.api("/api/state")["turn"])
            self.assertEqual(self.calls,[])
        finally:
            for proc in listeners:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_installed_free_discussion_retargets_one_turn_and_reuses_the_same_participants(self):
        packages = install.install(self.home, ["codex","claude","agy"])
        agents = [("claude","Oak",packages[2]),("agy","Elm",packages[3]),("codex","Ash",packages[1])]
        def command(n, cmd, *args):
            client, name, path = agents[n]
            return self.cli(cmd,"--client",client,"--name",name,*args,bundle=path)
        for i in range(3):
            command(i,"join","--delivery","manual")
        rules = self.api("/api/state")["rules"]
        preview = self.api("/v2/preview",{"rules":rules, "size":3})
        self.assertEqual([s["speaker"] for s in preview["reply_map"]["slots"]],["Oak","Elm","Ash"])
        self.assertIsNone(self.api("/api/state")["turn"])
        self.api("/v2/control",{"action":"rules","rules":dict(rules,mode="open",discussion={"order":"free","turns":4})})
        root = self.ask("Choose a story.")["event"]
        ids = []
        for index, who in enumerate([0,2,1,0]):
            packet = command(who,"take")
            self.assertEqual(packet["discussion"]["turn"],index+1)
            extra = ["--next","Ash"] if index==0 else ["--reply-to",str(ids[0])] if index==2 else []
            reply = command(who,"reply","--message",f"Idea {index}","--turn",str(packet["turn"]),*extra)
            ids.append(reply["event"]["id"])
        state = self.api("/api/state")
        self.assertIsNone(state["turn"])
        self.assertEqual([s["parent"] for s in state["reply_map"]["slots"]],[root["id"],ids[0],ids[0],ids[2]])
        self.assertFalse(self.calls)

    def test_open_discussion_one_wake_per_offer_and_no_wakes_after_stop(self):
        ids = [str(uuid.uuid4()),str(uuid.uuid4())]
        for name,thread in zip(("Sun","Moon"),ids):
            self.server.room.join("owner-"+name,dict(name=name,client="codex",delivery="queue",thread=thread),True)
        rules = self.api("/api/state")["rules"]
        self.api("/v2/control",{"action":"rules","rules":dict(rules,mode="open",discussion={"order":"free","turns":10})})
        root = self.ask("Listen to each other.")["event"]["id"]
        for i in range(6):
            self.assertTrue(self.woken.wait(2))
            self.woken.clear()
            self.assertEqual(self.calls[-1],(ids[i%2],i+1))
            if i==5:
                self.api("/v2/control",{"action":"end-discussion","root":root})
            else:
                speaker = ("Sun","Moon")[i%2]
                data = {"turn":i+1,"message":"Brief reply"}
                self.server.room.answer("owner-"+speaker,data)
                self.server.room.answer("owner-"+speaker,data)
        self.assertIsNone(self.api("/api/state")["turn"])
        self.assertFalse(self.woken.wait(.1))
        self.assertEqual(len(self.calls),6)

    def test_queue_only_selected_thread_no_duplicate_or_idle_dispatch(self):
        ids = [str(uuid.uuid4()),str(uuid.uuid4())]
        for name,thread in zip(("Sun","Moon"),ids):
            self.server.room.join("owner-"+name,dict(name=name,client="codex",delivery="queue",thread=thread),True)
        self.assertFalse(self.woken.wait(.1))
        self.ask("@Moon what's next?")
        self.assertTrue(self.woken.wait(2))
        self.assertEqual(self.calls,[(ids[1],1)])
        for _ in range(4):
            state = self.api("/api/state")
            self.assertNotIn(ids[1],json.dumps(state))
        self.server.room.answer("owner-Moon",{"turn":1,"message":"Here."})
        self.woken.clear()
        self.assertFalse(self.woken.wait(.1))
        self.assertEqual(len(self.calls),1)

    def test_exit_wakes_a_waiter_without_a_model_request(self):
        self.cli("join","--client","other","--name","Fern")
        waiter = self.cli("wait","--client","other","--name","Fern",wait=True)
        self.ready("Fern")
        self.ask("exit")
        self.assertTrue(self.collect(waiter)["left"])
        self.assertEqual(self.calls,[])

    def test_queue_warning_success_and_failure_receipts(self):
        with patch("delivery.codex_command",return_value=["codex"]), patch("delivery.subprocess.run") as call:
            for code,stderr,expected in [(0,"","queued"),(0,"warning: resume failed","unconfirmed"),(1,"no","failed")]:
                call.return_value = subprocess.CompletedProcess([],code,"",stderr)
                result = wake("thread",7)
                self.assertEqual(result[0],expected)
                args = call.call_args.args[0]
                self.assertEqual(args[:5],["codex","queue","--thread","thread","--message"])
                self.assertIn("turn 7",args[5])
                self.assertEqual(args[-1],"--resume")
                self.assertNotIn("shell",call.call_args.kwargs)

    def test_agent_chooses_name_then_reuses_it_in_its_own_session(self):
        thread = str(uuid.uuid4())
        args = ["join", "--client", "codex", "--delivery", "manual"]
        self.assertTrue(self.cli(*args, thread=thread)["needs_name"])
        chosen = self.cli(*args, "--name", "Nova 青", thread=thread)
        self.assertEqual(chosen["name"], "Nova 青")
        self.assertEqual(self.cli(*args, thread=thread)["name"], "Nova 青")
        self.assertTrue(self.cli(*args, thread=str(uuid.uuid4()))["needs_name"])
        self.assertEqual([p["name"] for p in self.api("/api/state")["people"]], ["Host", "Nova 青"])
        self.ask("@Nova 青, your turn.")
        turn = self.cli("take", "--client", "codex", thread=thread)
        self.assertEqual(turn["name"], "Nova 青")
        self.cli("pass", "--client", "codex", "--turn", str(turn["turn"]), thread=thread)
        self.assertIsNone(self.api("/api/state")["turn"])
        self.assertFalse(self.calls)

    def test_codex_without_thread_prefers_manual_to_polling(self):
        join = self.cli("join","--client","codex","--name","Sky")
        self.assertEqual(join["delivery"],"manual")
        self.assertIn("warning",join)
        self.ask("@Sky, a question")
        turn = self.cli("take","--client","codex","--name","Sky")
        self.assertEqual(turn["name"],"Sky")
        self.assertEqual(self.calls,[])
        self.cli("pass","--client","codex","--name","Sky","--turn",str(turn["turn"]))

    def test_listener_exclusion_and_turn_recovery(self):
        self.cli("join","--client","agy","--name","Mint")
        watcher = self.cli("wait","--client","agy","--name","Mint",wait=True)
        try:
            self.ready("Mint")
            second = self.cli("wait","--client","agy","--name","Mint",wait=True)
            out,_ = second.communicate(timeout=10)
            self.assertEqual(second.returncode,1)
            self.assertIn("one waiting",json.loads(out)["error"])
            self.ask("@Mint, a question")
            assignment = self.collect(watcher)
            retry = self.cli("take","--client","agy","--name","Mint")
            self.assertEqual(assignment["turn"],retry["turn"])
            self.assertEqual(len(self.api("/api/state")["recent"]),1)
        finally:
            if watcher.poll() is None:
                watcher.kill()
                watcher.communicate()

    def test_receiver_disconnect_before_assignment_does_not_lose_a_turn(self):
        self.cli("join","--client","claude","--name","Mint")
        watcher = self.cli("wait","--client","claude","--name","Mint",wait=True)
        try:
            self.ready("Mint")
        finally:
            watcher.kill()
            watcher.communicate()
        self.ask("@Mint, still there?")
        room = self.server.room
        with room.changed:
            self.assertTrue(room.changed.wait_for(lambda:"Mint" not in room.listeners, timeout=5))
            self.assertEqual(room.floor()["status"],"ready")
        response = self.cli("wait","--client","claude","--name","Mint")
        self.assertEqual(response["name"],"Mint")
        self.assertEqual(len(self.api("/api/state")["recent"]),1)
        self.assertEqual(self.calls,[])

    def test_cross_origin_and_untrusted_enrollment(self):
        for path,body,headers in [("/v2/join",{"client":"codex","name":"New"},{}),
                                  ("/v2/shutdown",{},{}),
                                  ("/v2/send",{"message":"hello"},{"Origin":"https://outside.invalid"}),
                                  ("/api/health",None,{"Host":"outside.invalid"}),
                                  ("/api/state",None,{"Sec-Fetch-Site":"cross-site"})]:
            with self.subTest(path=path):
                with self.assertRaises(HTTPError) as blocked:
                    self.api(path,body,**headers)
                self.assertEqual(blocked.exception.code,403)
        self.assertEqual(self.calls,[])

    def test_upgrade_is_idempotent_and_backs_up_previous_skill(self):
        dest = self.home/".codex/skills/agent-hangout"
        dest.mkdir(parents=True)
        (dest / "SKILL.md").write_text("previous",encoding="utf-8")
        with self.assertRaises(ValueError):
            install.install(self.home, ["codex"])
        self.assertFalse((self.data/"app").exists())
        self.assertEqual(install.install(self.home, ["codex"], True)[1],dest)
        install.install(self.home, ["codex"])
        backups = list((self.data / "backups").glob("*/agent-hangout/SKILL.md"))
        self.assertEqual(len(backups),1)
        self.assertEqual(backups[0].read_text(),"previous")


if __name__ == "__main__":
    unittest.main()
