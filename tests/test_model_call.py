"""Model calls: a server that rejects response_format must not lose the call, and JSON is read from loose answers."""
import io
import json
import unittest
import urllib.error
from unittest import mock

from common import use_config
import triage


class ModelCall(unittest.TestCase):
    def setUp(self):
        use_config(self, model={"url": "http://127.0.0.1:1/v1", "name": "test-model"})
        patch = mock.patch.object(triage, "_JSON_MODE", True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_400_on_response_format_is_sent_again_without_it(self):
        bodies = []

        def post(url, body, headers, timeout):
            bodies.append(json.loads(json.dumps(body)))
            if "response_format" in body:
                raise urllib.error.HTTPError(url, 400, '{"error":{"code":"response_format_not_supported"}}', {},
                                             io.BytesIO(b""))
            return {"choices": [{"finish_reason": "stop", "message": {"content": '{"verdict": "done"}'}}],
                    "model": "small", "usage": {"total_tokens": 7}}

        with mock.patch.object(triage.retry, "post_json", side_effect=post):
            verdict, _, model = triage.ask("system", "content")
            triage.ask("system", "content")       # the next call goes without it from the start
        self.assertEqual((verdict, model), ({"verdict": "done"}, "small"))
        self.assertEqual(["response_format" in b for b in bodies], [True, False, False])

    def test_json_inside_a_fence_or_prose(self):
        self.assertEqual(triage.read_json('```json\n{"verdict": "done"}\n```'), {"verdict": "done"})
        self.assertEqual(triage.read_json('Here: {"a": 1} and nothing else'), {"a": 1})
        with self.assertRaises(ValueError):
            triage.read_json("no json")


class Verdict(unittest.TestCase):
    def test_unknown_verdict_is_an_error_not_a_lost_issue(self):
        out = use_config(self, model={"url": "http://127.0.0.1:1/v1", "name": "test-model"})
        with mock.patch.object(triage, "build_dossier", return_value=({"title": "t"}, [], "dossier")), \
             mock.patch.object(triage, "ask", return_value=({"verdict": "Done"}, {}, "m")):
            res = triage._safe("o/a", str(out), 1, out)
        self.assertIn("unexpected verdict", res["error"])
        self.assertFalse((out / "1.json").exists())


class Clone(unittest.TestCase):
    def test_clone_without_origin_head_stops(self):
        with mock.patch.object(triage, "sh", side_effect=["", RuntimeError("unknown revision")]):
            with self.assertRaises(SystemExit) as stop:
                triage.fetch("/clone")
        self.assertIn("origin/HEAD", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
