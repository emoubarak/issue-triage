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
        use_config(self)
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


if __name__ == "__main__":
    unittest.main()
