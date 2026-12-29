"""Keep-alive session pinning for osrecovery.apple.com (avoids HTTP 403 when POST hits another backend node)."""
import unittest
from unittest import mock

from p1401 import apple


class FakeResp:
    def __init__(self, status=200, reason="OK", headers=None, body=b"", will_close=False):
        self.status = status
        self.reason = reason
        self._headers = list(headers or [])
        self._body = body
        self.will_close = will_close

    def getheaders(self):
        return list(self._headers)

    def read(self, n=-1):
        return self._body


class FakeConn:
    def __init__(self, responses, log):
        self._responses = list(responses)
        self._log = log
        self.closed = False

    def request(self, method, path, body=None, headers=None):
        self._log.append((method, path, body, dict(headers or {})))

    def getresponse(self):
        return self._responses.pop(0)

    def close(self):
        self.closed = True


class RecoveryKeepAlive(unittest.TestCase):
    def test_get_and_post_share_one_keepalive_connection(self):
        log = []
        payload = (b"AP: 093-10615\nAU: http://oscdn.apple.com/a/BaseSystem.dmg\nAH: AA\nAT: tk\n"
                   b"CU: http://oscdn.apple.com/a/BaseSystem.chunklist\nCH: BB\nCT: ctk\n")
        conn = FakeConn([
            FakeResp(200, "OK", [("Set-Cookie", "session=abc~123; Path=/; HttpOnly")], b""),
            FakeResp(200, "OK", [], payload),
        ], log)

        with mock.patch.object(apple.http.client, "HTTPSConnection", lambda host, timeout=0, context=None: conn):
            got = apple._recovery_keepalive({"cid": "1", "sn": "0", "bid": "Mac-X", "k": "2", "fg": "3", "os": "latest"},
                                            scheme="https")
        self.assertEqual(got, payload)
        self.assertTrue(conn.closed)
        self.assertEqual([x[0] for x in log], ["GET", "POST"])
        self.assertEqual(log[0][3]["Connection"], "keep-alive")
        self.assertEqual(log[1][3]["Cookie"], "session=abc~123")
        self.assertEqual(log[1][3]["Connection"], "close")

    def test_refuses_when_server_closes_after_session_get(self):
        log = []
        conn = FakeConn([
            FakeResp(200, "OK", [("Set-Cookie", "session=abc~123; Path=/")], b"", will_close=True),
        ], log)
        with mock.patch.object(apple.http.client, "HTTPSConnection", lambda host, timeout=0, context=None: conn):
            with self.assertRaisesRegex(apple.AppleError, "closed"):
                apple._recovery_keepalive({"bid": "Mac-X"}, scheme="https")
        self.assertTrue(conn.closed)
        self.assertEqual(len(log), 1)

    def test_falls_back_to_http_then_open_when_keepalive_fails(self):
        seen = []

        def fake_ka(post, scheme="https"):
            seen.append(scheme)
            if scheme == "https":
                raise apple.AppleError("https cut")
            return b"AP: ok"

        with mock.patch.object(apple, "_has_http_proxy", lambda: False), \
                mock.patch.object(apple, "_recovery_keepalive", fake_ka):
            self.assertEqual(apple._recovery_post({"bid": "Mac-X"}), b"AP: ok")
        self.assertEqual(seen, ["https", "http"])

        seen.clear()
        with mock.patch.object(apple, "_has_http_proxy", lambda: False), \
                mock.patch.object(apple, "_recovery_keepalive", side_effect=apple.AppleError("fail")), \
                mock.patch.object(apple, "session", lambda: "session=s"), \
                mock.patch.object(apple, "_open", lambda *a, **k: FakeResp(body=b"from-open")):
            self.assertEqual(apple._recovery_post({"bid": "Mac-X"}), b"from-open")

    def test_supplied_session_or_http_proxy_uses_open(self):
        called = []

        with mock.patch.object(apple, "_recovery_keepalive", lambda *a, **k: called.append("ka")), \
                mock.patch.object(apple, "_open", lambda *a, **k: called.append("open") or FakeResp(body=b"ok")):
            self.assertEqual(apple._recovery_post({"bid": "Mac-X"}, sess="session=given"), b"ok")
        self.assertEqual(called, ["open"])

        called.clear()
        with mock.patch.object(apple, "_has_http_proxy", lambda: True), \
                mock.patch.object(apple, "_recovery_keepalive", lambda *a, **k: called.append("ka")), \
                mock.patch.object(apple, "session", lambda: "session=s"), \
                mock.patch.object(apple, "_open", lambda *a, **k: called.append("open") or FakeResp(body=b"ok")):
            self.assertEqual(apple._recovery_post({"bid": "Mac-X"}), b"ok")
        self.assertEqual(called, ["open"])

    def test_has_http_proxy_ignores_unrelated_env_proxies(self):
        with mock.patch.object(apple.urllib.request, "getproxies", lambda: {"ag_ls": "http://127.0.0.1:53129"}):
            self.assertFalse(apple._has_http_proxy())
        with mock.patch.object(apple.urllib.request, "getproxies", lambda: {"https": "http://127.0.0.1:8080"}):
            self.assertTrue(apple._has_http_proxy())

    def test_image_info_retries_with_fresh_keepalive_when_supplied_session_gets_403(self):
        calls = []
        payload = (b"AP: 093-10615\nAU: http://oscdn.apple.com/a/BaseSystem.dmg\nAH: AA\nAT: tk\n"
                   b"CU: http://oscdn.apple.com/a/BaseSystem.chunklist\nCH: BB\nCT: ctk\n")

        def fake_post(post, sess=None):
            calls.append(sess)
            if sess is not None:
                raise apple.AppleError("HTTP Error 403: Forbidden")
            return payload

        with mock.patch.object(apple, "_recovery_post", fake_post), mock.patch.object(apple.time, "sleep", lambda s: None):
            info = apple.image_info(24, sess="session=stale")
        self.assertEqual(calls, ["session=stale", None])
        self.assertEqual(info["product"], "093-10615")


if __name__ == "__main__":
    unittest.main()
