"""The optional adapters, run as the loop runs them: a command, its input, its exit code. No GPU, no model."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ADAPTERS = Path(__file__).resolve().parent.parent / "adapters"
CARD = '''#!/usr/bin/env python3
import json, os, sys
STATE = json.loads(os.environ["CARD"])
NAMES, SLOTS, PSI_PRESSURE = {"m": "slot"}, {"slot": {"pressure_gb": 4}}, 10
def available(): return STATE.get("free", True), "a game"
def observe(): return {"model": "m"}
def mem_gb(): return STATE.get("ram", 32)
def psi_full(): return 0
if __name__ == "__main__": print(json.dumps({"quiet_s": STATE.get("quiet")}))
'''


class Swap(BaseHTTPRequestHandler):
    """llama-swap with one loaded model."""
    status, slots, cmd = None, [], "launch model"

    def do_GET(self):
        body = {"/running": {"running": [{"state": "ready", "cmd": self.cmd, "proxy": self.server.url}]},
                "/status": self.status, "/slots": self.slots}.get(self.path)
        self.send_response(404 if body is None else 200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args):
        pass


class Adapters(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.dir = Path(self.folder.name)
        self.server = HTTPServer(("127.0.0.1", 0), Swap)
        self.server.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        Swap.status, Swap.slots = {"busy": False, "queued": 0}, []

    def run_(self, name, *args, given="", **env):
        base = {"PATH": os.environ["PATH"], "HOME": str(self.dir), "XDG_RUNTIME_DIR": str(self.dir)}
        r = subprocess.run([sys.executable, str(ADAPTERS / name), *args], input=given, capture_output=True, text=True,
                           cwd=self.dir, env={**base, **env}, timeout=30)
        return r.returncode, r.stdout + r.stderr

    def program(self, name, text):
        path = self.dir / name
        path.write_text(text)
        path.chmod(0o755)
        return str(path)

    def gate(self, when, *args, card=None):
        env = {} if card is None else {"EGPU": self.program("egpu", CARD), "CARD": json.dumps(card)}
        return self.run_("gpu_gate.py", when, "--llama-swap", self.server.url, *args, **env)

    def test_gate_without_an_arbiter_reads_the_models(self):
        self.assertEqual(self.gate("ready")[0], 0)
        Swap.status = {"busy": True, "queued": 0}
        self.assertEqual(self.gate("ready")[0], 1)
        self.assertEqual(self.gate("watch")[0], 0, "the loop's own request must not stop it")
        Swap.status = {"busy": True, "queued": 1}
        self.assertEqual(self.gate("watch")[0], 1)
        self.assertEqual(self.gate("watch", "--only", "^other")[0], 0)

    def test_gate_falls_back_to_slots(self):
        Swap.status, Swap.slots = None, [{"is_processing": True}, {"is_processing": True}]
        self.assertEqual(self.gate("watch")[0], 1)

    def test_gate_with_the_arbiter(self):
        self.assertEqual(self.gate("ready", card={"quiet": 500})[0], 0)
        self.assertIn("a game", self.gate("ready", card={"free": False})[1])
        self.assertIn("5 s ago", self.gate("ready", card={"quiet": 5})[1])
        self.assertEqual(self.gate("ready", "--calm", "2", card={"quiet": 5})[0], 0)
        self.assertIn("RAM low", self.gate("ready", card={"ram": 1})[1])

    def test_low_ram_stops_a_ticket_only_when_it_lasts(self):
        self.assertEqual(self.gate("watch", card={"ram": 1})[0], 0)
        mark = self.dir / "agent-loop-ram-low"
        since, now = (float(x) for x in mark.read_text().split())
        mark.write_text(f"{since - 20} {now}")
        self.assertEqual(self.gate("watch", card={"ram": 1})[0], 1)
        self.gate("watch", card={"ram": 32})
        self.assertFalse(mark.exists())

    def test_an_unreadable_arbiter_does_not_block(self):
        code, out = self.run_("gpu_gate.py", "ready", EGPU=self.program("broken", "raise OSError('no card')"))
        self.assertEqual((code, "no card" in out), (0, True))

    def test_routines_paused(self):
        state = self.dir / "state.json"
        state.write_text(json.dumps({"pauses": {"night": {}}}))
        env = {"ROUTINES_STATE": str(state)}
        self.assertEqual([self.run_("routines_paused.py", t, **env)[0] for t in ("night", "day")], [0, 1])
        state.write_text("{")
        self.assertEqual(self.run_("routines_paused.py", "night", **env)[0], 2)

    def test_opencode_reviewer(self):
        fake = self.program("opencode", '''#!/usr/bin/env python3
import json, os, sys
rules = json.load(open("opencode.json"))["permissions"]
assert rules[0] == {"action": "*", "resource": "*", "effect": "deny"} and "ANTHROPIC_API_KEY" not in os.environ
for word in ("verdict: ", sys.stdin.read()): print(json.dumps({"type": "text", "part": {"text": word}}))
''')
        env = {"OPENCODE": fake, "ANTHROPIC_API_KEY": "x"}
        self.assertEqual(self.run_("opencode_reviewer.py", "p/m", given="merge", **env), (0, "verdict: merge\n"))
        self.assertFalse((self.dir / "opencode.json").exists())
        silent = self.program("silent", "#!/bin/sh\nexit 0\n")
        self.assertEqual(self.run_("opencode_reviewer.py", "p/m", OPENCODE=silent)[0], 1)
        self.assertEqual(self.run_("opencode_reviewer.py")[0], 1)

    @unittest.skipUnless(shutil.which("bwrap"), "needs bubblewrap")
    def test_codex_agent(self):
        fake = self.program("codex", '''#!/usr/bin/env python3
import os, sys
assert "OPENAI_API_KEY" not in os.environ
print(sys.argv[sys.argv.index("-s") + 1], sys.argv[sys.argv.index("-m") + 1], sys.stdin.read())
''')
        # the sandbox hides /tmp: the fake program lives in the working folder
        env = {"CODEX": fake, "CODEX_HOME": str(self.dir), "OPENAI_API_KEY": "x", "XDG_RUNTIME_DIR": ""}
        self.assertEqual(self.run_("codex_agent.py", "review", "m", given="hi", **env), (0, "read-only m hi\n"))
        self.assertEqual(self.run_("codex_agent.py", "fix", "m", "low", given="hi", **env), (0, "workspace-write m hi\n"))
        self.assertEqual(self.run_("codex_agent.py", "other", "m", **env)[0], 1)

    @unittest.skipUnless(shutil.which("bwrap"), "needs bubblewrap")
    def test_grok_agent(self):
        fake = self.program("grok", '''#!/usr/bin/env python3
import os, sys
assert "XAI_API_KEY" not in os.environ and os.environ["GROK_CLAUDE_HOOKS_ENABLED"] == "0"
assert not os.listdir(os.path.expanduser("~/.claude")), "the owner's Claude folder is visible"
print("allow all" if "--always-approve" in sys.argv else "ask", open(sys.argv[sys.argv.index("--prompt-file") + 1]).read())
''')
        (self.dir / ".claude").mkdir()
        (self.dir / ".claude" / "CLAUDE.md").write_text("private")
        env = {"GROK": fake, "GROK_HOME": str(self.dir), "XAI_API_KEY": "x", "XDG_RUNTIME_DIR": ""}
        self.assertEqual(self.run_("grok_agent.py", "review", "m", given="hi", **env), (0, "ask hi\n"))
        self.assertEqual(self.run_("grok_agent.py", "fix", "m", "low", given="hi", **env), (0, "allow all hi\n"))
        out = self.program("out", "#!/bin/sh\necho 'Error: Not signed in.' >&2\nexit 1\n")
        code, said = self.run_("grok_agent.py", "review", "m", **{**env, "GROK": out})
        self.assertEqual((code, said.startswith("model unavailable")), (1, True))

    def test_agy_agent(self):
        fake = self.program("agy", '''#!/usr/bin/env python3
import json, os, sys
options = json.loads(sys.argv[sys.argv.index("--settings") + 1])
assert "command(*)" in options["permissions"]["deny"] and "--add-dir" not in sys.argv
assert options["trustedWorkspaces"] == [os.getcwd()] and os.path.exists(".agents/hooks.json")
text = json.loads(sys.stdin.read())["message"]["content"]
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": text.splitlines()[0]}}))
''')
        for mode in ("review", "fix"):
            self.assertEqual(self.run_("agy_agent.py", mode, "m", given="merge", AGY=fake), (0, "merge\n"))
        self.assertFalse((self.dir / ".agents").exists())
        failed = self.program("failed", "#!/bin/sh\necho 'Error: authentication required.' >&2\nexit 1\n")
        code, said = self.run_("agy_agent.py", "review", "m", AGY=failed)
        self.assertEqual((code, said.startswith("model unavailable")), (1, True))

    def test_agy_guard_keeps_the_tools_in_the_folder(self):
        root = self.dir / "repo"
        root.mkdir()
        (self.dir / "secret").write_text("x")
        (root / "link").symlink_to(self.dir / "secret")

        def allowed(mode, name, path):
            call = json.dumps({"toolCall": {"name": name, "args": {"Path": str(path)}}})
            code, said = self.run_("agy_agent.py", "guard", mode, str(root), given=call)
            return code == 0 and "decision" not in json.loads(said)

        self.assertTrue(allowed("review", "read_file", root / "a.py"))
        self.assertTrue(allowed("fix", "edit_file", root / "a.py"))
        for refused in (("review", "write_file", root / "a.py"), ("fix", "run_command", root),
                        ("fix", "read_file", self.dir / "secret"), ("fix", "read_file", root / "link"),
                        ("fix", "write_file", root / "../secret"), ("fix", "write_file", root / ".git/hooks/pre-commit")):
            self.assertFalse(allowed(*refused), refused)
        code, said = self.run_("agy_agent.py", "guard", "fix", str(root), given="not json")
        self.assertEqual((code, json.loads(said)["decision"]), (0, "deny"))


if __name__ == "__main__":
    unittest.main()
