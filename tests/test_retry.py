"""Error classes and on-the-spot retries. No real call: subprocess is simulated."""
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

import common  # noqa: F401
import retry


def result(code, stderr="", stdout=""):
    return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class Classes(unittest.TestCase):
    def test_transient(self):
        for e in [urllib.error.HTTPError("u", 502, "Bad Gateway", {}, None),
                  urllib.error.HTTPError("u", 429, "Too Many", {}, None),
                  urllib.error.URLError("reset"), TimeoutError(), ConnectionResetError(),
                  "HTTP 499: 499 (https://api.github.com/graphql)",
                  'Post "https://api.github.com/graphql": unexpected EOF',
                  "net/http: TLS handshake timeout", retry.Transient("gh issue view: cut"),
                  "error connecting to api.github.com", "context deadline exceeded", "http2: server sent GOAWAY",
                  "fatal: unable to access 'https://github.com/x/y/': Failed to connect to github.com port 443",
                  "The requested URL returned error: 502",
                  "invalid character '<' looking for beginning of value"]:
            self.assertTrue(retry.transient(e), e)

    def test_persistent(self):
        for e in [urllib.error.HTTPError("u", 400, "Bad", {}, None), urllib.error.HTTPError("u", 404, "No", {}, None),
                  ValueError("Expecting value: line 1 column 1 (char 0)"), KeyError("choices"),
                  "GraphQL: Could not resolve to an issue with the number of 999.",
                  "Could not resolve to an issue with the number of 502",
                  "error: patch failed: worker/entrypoint.sh:503",
                  "HTTP 404: Not Found (https://api.github.com/repos/x/y/pulls/1504)",
                  RuntimeError("tool did not start: timeout"), "HTTP 401: Bad credentials"]:
            self.assertFalse(retry.transient(e), e)


class Sh(unittest.TestCase):
    def run_sh(self, cmd, side_effect, check=False):
        with mock.patch("subprocess.run", side_effect=side_effect) as run, mock.patch("time.sleep"):
            try:
                out = retry.sh(cmd, check=check)
            finally:
                self.calls = run.call_count
        return out

    def test_gh_retried_then_succeeds(self):
        out = self.run_sh(["gh", "issue", "list"], [result(1, "HTTP 499: 499"), result(0, stdout="[]")])
        self.assertEqual((out, self.calls), ("[]", 2))

    def test_gh_cut_raises_transient_after_4_attempts(self):
        with self.assertRaises(retry.Transient):
            self.run_sh(["gh", "issue", "view", "9"], [result(1, "error connecting to api.github.com")] * 4, True)
        self.assertEqual(self.calls, 4)

    def test_gh_refusal_not_retried(self):
        with self.assertRaises(RuntimeError):
            self.run_sh(["gh", "issue", "view", "9"], [result(1, "GraphQL: Could not resolve to an issue")], True)
        self.assertEqual(self.calls, 1)

    def test_local_git_never_retried(self):
        self.run_sh(["git", "-C", "/x", "apply", "p"], [result(1, "timeout")])
        self.assertEqual(self.calls, 1)


if __name__ == "__main__":
    unittest.main()
