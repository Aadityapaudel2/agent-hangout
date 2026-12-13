"""Exercise the real HTTP server and installed helpers without using model accounts."""

import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import install
from delivery import wake
from server import Server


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
        self.assertEqual(self.cli("join","--client","agy",bundle=packages[3])["prompt"],"Type your agent's name.")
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
