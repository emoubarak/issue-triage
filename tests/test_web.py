import json
import socket
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from loop import web


class WebUITest(unittest.TestCase):
    def setUp(self):
        self._old_demo = web.DEMO
        web.DEMO = True
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.port = self.srv.server_address[1]
        self.t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.t.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        web.DEMO = self._old_demo

    def test_index_and_status_demo(self):
        html = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/").read().decode("utf-8")
        self.assertIn("Agent Loop", html)
        self.assertIn("Models &amp; Guardrails", html)
        data = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/status").read().decode("utf-8"))
        self.assertTrue(data["demo"])
        self.assertGreaterEqual(len(data["prs"]), 1)
        self.assertIn("demo/web-shop", data["repos"])

    def test_post_endpoints_demo(self):
        for ep, payload in (("/api/repo", {"repo": "demo/web-shop", "mode": "pr-only"}),
                            ("/api/chains", {"fix_chain": "local:local-model"}),
                            ("/api/retry", {"key": "demo/mobile-app#29"})):
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}{ep}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            res = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
            self.assertTrue(res["ok"])


if __name__ == "__main__":
    unittest.main()
