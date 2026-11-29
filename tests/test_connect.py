"""接続できないときの扱い（Issue #35）の単体テスト。"""

import unittest
from unittest import mock

import requests

from aapstats.client import CONNECT_TIMEOUT, AapClient
from aapstats.config import Settings
from aapstats.errors import ApiError

from .test_p1 import GATEWAY_ROOT, FakeResponse


class ScriptedSession:
    """呼ばれるたびに、用意した結果（例外か応答）を順に返す。"""

    def __init__(self, results):
        self.results = list(results)
        self.headers = {}
        self.verify = True
        self.timeouts = []

    def get(self, url, params=None, timeout=None, **kw):
        self.timeouts.append(timeout)
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def client(results, **kw):
    c = AapClient(Settings(host="https://aap.example.com", token="t", **kw))
    session = ScriptedSession(results)
    c._session = lambda: session
    return c, session


class TestConnect(unittest.TestCase):
    @mock.patch("aapstats.client.time.sleep")
    def test_first_connect_timeout_fails_fast(self, sleep):
        c, _ = client([requests.exceptions.ConnectTimeout("timed out")])
        with self.assertRaises(ApiError) as cm:
            c.connect()
        self.assertIn("接続がタイムアウトしました（10 秒）", str(cm.exception))
        self.assertIn("https://aap.example.com", str(cm.exception))
        sleep.assert_not_called()

    @mock.patch("aapstats.client.time.sleep")
    def test_name_resolution_and_refused_messages(self, sleep):
        c, _ = client([requests.exceptions.ConnectionError("Failed to resolve: [Errno -2] Name or service not known")])
        with self.assertRaises(ApiError) as cm:
            c.connect()
        self.assertIn("名前解決", str(cm.exception))
        c, _ = client([requests.exceptions.ConnectionError("[Errno 111] Connection refused")])
        with self.assertRaises(ApiError) as cm:
            c.connect()
        self.assertIn("接続を拒否されました", str(cm.exception))
        sleep.assert_not_called()

    @mock.patch("aapstats.client.time.sleep")
    def test_manual_api_version_also_fails_fast_on_first_request(self, sleep):
        c, _ = client([requests.exceptions.ConnectTimeout("timed out")], api_version="gateway")
        c.connect()  # 問い合わせはしない
        with self.assertRaises(ApiError):
            c.count_resource("jobs")
        sleep.assert_not_called()

    @mock.patch("aapstats.client.time.sleep")
    def test_retry_after_first_success(self, sleep):
        ok = FakeResponse(200, {"count": 3, "results": []})
        c, _ = client([FakeResponse(200, GATEWAY_ROOT), requests.exceptions.ConnectionError("reset"), ok])
        c.connect()
        self.assertEqual(c.count_resource("jobs"), 3)
        self.assertEqual(sleep.call_count, 1)

    def test_timeout_is_split(self):
        c, session = client([FakeResponse(200, GATEWAY_ROOT)], timeout=60.0)
        c.connect()
        self.assertEqual(session.timeouts[0], (CONNECT_TIMEOUT, 60.0))
        c, session = client([FakeResponse(200, GATEWAY_ROOT)], timeout=3.0)
        c.connect()
        self.assertEqual(session.timeouts[0], (3.0, 3.0))  # --timeout が短いときはそれに合わせる


if __name__ == "__main__":
    unittest.main()
