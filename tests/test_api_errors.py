"""HTTP/Keepa エラー処理と再試行のテスト（ネットワークは叩かない）"""
import gzip
import io
import json
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from unittest import mock


class _Resp:
    def __init__(self, body: bytes, encoding: str = ""):
        self._body = body
        self.headers = Message()
        if encoding:
            self.headers["Content-Encoding"] = encoding

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(code: int, body: dict, encoding: str = ""):
    raw = json.dumps(body).encode()
    if encoding == "gzip":
        raw = gzip.compress(raw)
    headers = Message()
    if encoding:
        headers["Content-Encoding"] = encoding
    return urllib.error.HTTPError(
        "https://api.keepa.com/product", code, "error", headers, io.BytesIO(raw)
    )


class TestApiRequestErrors(unittest.TestCase):
    def test_cli_hides_plain_and_encoded_keys_in_http_error(self):
        from keepa_cli import cli, client

        key = "fake+secret/token"
        body = {"error": {"message": f"Rejected {key}",
                          "details": "key=fake%2Bsecret%2Ftoken"}, "tokensLeft": 12}
        stderr = io.StringIO()
        with mock.patch.object(client, "_get_api_key", return_value=key), \
                mock.patch.object(client.urllib.request, "urlopen",
                                  side_effect=_http_error(400, body)), \
                redirect_stderr(stderr):
            self.assertEqual(cli.main(["token"]), 2)

        self.assertIn("HTTP 400", stderr.getvalue())
        self.assertNotIn(key, stderr.getvalue())
        self.assertNotIn("fake%2Bsecret%2Ftoken", stderr.getvalue())

    def test_get_json_hides_key_in_partial_error(self):
        from keepa_cli import cli, client

        key = "mock-private-key"
        body = {"products": [{"asin": "B001AAAAAA", "title": key}],
                "error": {"message": f"Partial failure {key}"},
                "tokensLeft": 100, "refillRate": 5}
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(client, "_get_api_key", return_value=key), \
                mock.patch.object(client, "get_token_status",
                                  return_value={"tokensLeft": 100}), \
                mock.patch.object(client.urllib.request, "urlopen",
                                  return_value=_Resp(json.dumps(body).encode())), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(cli.main(["get", "B001AAAAAA", "--json"]), 1)

        result = json.loads(stdout.getvalue())
        self.assertEqual(result["items"][0]["title"], key)
        self.assertNotIn(key, str(result["errors"]))
        self.assertNotIn(key, stderr.getvalue())

    def test_partial_tracking_hides_keys_in_warning_and_return_value(self):
        from keepa_cli import client

        key = "mock-private-key"
        body = {"trackings": [{"asin": "B001AAAAAA"}], "tokensLeft": 100,
                "error": {"message": f"Partial failure {key}",
                          "details": {"reason": [key]}}}
        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(json.dumps(body).encode())), \
                self.assertLogs(client.logger, "WARNING") as logs:
            response = client._api_request("tracking", {"key": key})

        self.assertEqual(response["trackings"], body["trackings"])
        self.assertNotIn(key, str(response["error"]))
        self.assertNotIn(key, str(logs.output))

    def test_connection_retries_hide_key_in_exception_and_logs(self):
        from keepa_cli import client

        key = "mock-private-key"
        reason = ConnectionRefusedError(10061, f"Connection refused at key={key}")
        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError(reason)), \
                mock.patch.object(client.time, "sleep"), \
                self.assertLogs(client.logger, "WARNING") as logs:
            with self.assertRaises(client.KeepaAPIError) as caught:
                client._api_request("product", {"key": key}, retries=1)

        self.assertNotIn(key, str(caught.exception))
        self.assertNotIn(key, str(logs.output))
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_error_body_becomes_keepa_api_error(self):
        from keepa_cli import client

        body = {"error": {"type": "invalidParameter", "message": "asin invalid",
                          "details": "bad asin"}, "tokensLeft": 12, "refillIn": 0}
        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=_http_error(400, body)):
            with self.assertRaises(client.KeepaAPIError) as cm:
                client._api_request("product", {"key": "k", "asin": "B1"})

        err = cm.exception
        self.assertEqual(err.status, 400)
        self.assertEqual(err.error_type, "invalidParameter")
        self.assertEqual(err.tokens_left, 12)
        self.assertIn("HTTP 400", str(err))
        self.assertIn("asin invalid", str(err))

    @mock.patch("keepa_cli.client.get_token_status", return_value={"tokensLeft": 200})
    def test_429_waits_refill_in_and_retries(self, check):
        from keepa_cli import client

        body = {"error": {"message": "You are out of tokens."}, "tokensLeft": -3,
                "refillIn": 2000}
        ok = _Resp(json.dumps({"products": [], "tokensLeft": 10, "refillRate": 5}).encode())
        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=[_http_error(429, body), ok]), \
                mock.patch.object(client.time, "sleep") as sleep:
            result = client._api_request("product", {"key": "k"})

        self.assertEqual(result["tokensLeft"], 10)
        sleep.assert_called_once()
        check.assert_called_once()
        self.assertGreaterEqual(sleep.call_args[0][0], 3)

    @mock.patch("keepa_cli.client.get_token_status", return_value={"tokensLeft": 200})
    def test_429_gives_up_after_retries(self, check):
        from keepa_cli import client

        body = {"error": {"message": "You are out of tokens."}, "refillIn": 1000}
        errors = [_http_error(429, body) for _ in range(3)]
        with mock.patch.object(client.urllib.request, "urlopen", side_effect=errors), \
                mock.patch.object(client.time, "sleep"):
            with self.assertRaises(client.KeepaAPIError) as cm:
                client._api_request("product", {"key": "k"}, retries=2)
        self.assertEqual(cm.exception.status, 429)

    def test_connection_error_becomes_keepa_api_error(self):
        from keepa_cli import client

        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("timed out")), \
                mock.patch.object(client.time, "sleep"):
            with self.assertRaises(client.KeepaAPIError) as cm:
                client._api_request("token", {"key": "k"}, retries=1)
        self.assertIn("接続できません", str(cm.exception))

    @mock.patch("keepa_cli.client.get_token_status", return_value={"tokensLeft": 200})
    def test_429_waits_for_the_whole_batch(self, check):
        """refillIn だけでなく、必要なトークン数がたまるまで待つ"""
        from keepa_cli import client

        body = {"error": {"message": "You are out of tokens."}, "tokensLeft": 0,
                "refillRate": 60, "refillIn": 1000}
        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=[_http_error(429, body),
                                            _Resp(b'{"tokensLeft": 200}')]), \
                mock.patch.object(client.time, "sleep") as sleep:
            client._api_request("product", {"key": "k"}, tokens_needed=120, retries=1)
        # 初回補充まで1秒 + 追加1分 + 余裕1秒
        self.assertEqual(sleep.call_args[0][0], 62)
        check.assert_called_once()

    def test_non_json_error_body_is_reported(self):
        from keepa_cli import client

        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=_http_error(502, {})), \
                mock.patch.object(client, "_decode_response", side_effect=client.KeepaAPIError("x")), \
                mock.patch.object(client.time, "sleep"):
            with self.assertRaises(client.KeepaAPIError) as cm:
                client._api_request("product", {"key": "k"}, retries=0)
        self.assertIn("HTTP 502", str(cm.exception))

    def test_error_with_payload_preserves_both(self):
        """バッチの一部だけ失敗した場合、Keepa は payload と error を同時に返す"""
        from keepa_cli import client

        body = {"products": [{"asin": "B001AAAAAA"}],
                "error": {"message": "1 product could not be retrieved"},
                "tokensLeft": 5, "refillRate": 5}
        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(json.dumps(body).encode())):
            result = client._api_request("product", {"key": "k"})
        self.assertEqual(result["products"][0]["asin"], "B001AAAAAA")
        self.assertEqual(result["error"], body["error"])

    def test_error_without_payload_raises(self):
        from keepa_cli import client

        body = {"error": {"message": "invalid domain"}, "tokensLeft": 5}
        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(json.dumps(body).encode())):
            with self.assertRaises(client.KeepaAPIError):
                client._api_request("query", {"key": "k"})


class TestPostRequests(unittest.TestCase):
    def test_post_body_is_sent_as_json(self):
        from keepa_cli import client

        captured = {}

        def fake_urlopen(req, timeout):
            captured["method"] = req.get_method()
            captured["body"] = req.data
            captured["type"] = req.headers.get("Content-type")
            return _Resp(b'{"trackings": [{"asin": "B001AAAAAA"}]}')

        with mock.patch.object(client.urllib.request, "urlopen", side_effect=fake_urlopen):
            body = client._api_request(
                "tracking", {"key": "k", "type": "add"},
                post_body=[{"asin": "B001AAAAAA"}],
            )

        self.assertEqual(captured["method"], "POST")
        self.assertEqual(json.loads(captured["body"]), [{"asin": "B001AAAAAA"}])
        self.assertIn("application/json", captured["type"])
        self.assertEqual(body["trackings"][0]["asin"], "B001AAAAAA")

    def test_get_has_no_body(self):
        from keepa_cli import client

        captured = {}

        def fake_urlopen(req, timeout):
            captured["method"] = req.get_method()
            captured["body"] = req.data
            return _Resp(b'{"tokensLeft": 1}')

        with mock.patch.object(client.urllib.request, "urlopen", side_effect=fake_urlopen):
            client._api_request("token", {"key": "k"})
        self.assertEqual(captured["method"], "GET")
        self.assertIsNone(captured["body"])

    def test_error_with_deals_payload_is_only_a_warning(self):
        """Browsing Deals など products 以外の payload でも、error だけでは止めない"""
        from keepa_cli import client

        body = {"deals": {"dr": []}, "error": {"message": "partial"},
                "tokensLeft": 5}
        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(json.dumps(body).encode())):
            result = client._api_request("deal", {"key": "k"})
        self.assertIn("deals", result)

    def test_error_with_lightning_deals_only_is_raised(self):
        from keepa_cli import client

        body = {"error": {"message": "no lightning deals"}, "tokensLeft": 5}
        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(json.dumps(body).encode())):
            with self.assertRaises(client.KeepaAPIError):
                client._api_request("lightningdeal", {"key": "k"})


class TestNoRetryAfterSend(unittest.TestCase):
    """トークン消費のある API なので、送信後の失敗（タイムアウト等）は再送しない"""

    def test_read_timeout_is_not_retried(self):
        from keepa_cli import client

        calls = []

        def fake_urlopen(req, timeout):
            calls.append(req)
            raise OSError("timed out")

        with mock.patch.object(client.urllib.request, "urlopen", side_effect=fake_urlopen), \
                mock.patch.object(client.time, "sleep") as sleep:
            with self.assertRaises(client.KeepaAPIError) as cm:
                client._api_request("product", {"key": "k"}, retries=2)

        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()
        self.assertIn("自動再送しません", str(cm.exception))

    def test_url_error_timeout_is_not_retried(self):
        from keepa_cli import client

        urls = []

        def fake_urlopen(req, timeout):
            urls.append(req.full_url)
            raise urllib.error.URLError("timed out")

        with mock.patch.object(client.urllib.request, "urlopen", side_effect=fake_urlopen), \
                mock.patch.object(client.time, "sleep") as sleep:
            with self.assertRaises(client.KeepaAPIError):
                client._api_request("product", {"key": "k"}, retries=2)
        self.assertEqual(len(urls), 1)
        sleep.assert_not_called()

    def test_connection_refused_is_retried(self):
        from keepa_cli import client

        reason = ConnectionRefusedError(111, "Connection refused")
        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=[urllib.error.URLError(reason),
                                            _Resp(b'{"tokensLeft": 1}')]), \
                mock.patch.object(client.time, "sleep"):
            result = client._api_request("token", {"key": "k"}, retries=1)
        self.assertEqual(result["tokensLeft"], 1)

    def test_http_500_is_retried(self):
        from keepa_cli import client

        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=[_http_error(500, {"error": {"message": "oops"}}),
                                            _Resp(b'{"tokensLeft": 2}')]), \
                mock.patch.object(client.time, "sleep"):
            result = client._api_request("token", {"key": "k"}, retries=1)
        self.assertEqual(result["tokensLeft"], 2)


class TestCompression(unittest.TestCase):
    def test_gzip_response_is_decoded(self):
        from keepa_cli import client

        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(gzip.compress(b'{"a": 1}'), "gzip")):
            self.assertEqual(client._api_request("token", {"key": "k"}), {"a": 1})

    def test_deflate_response_is_decoded(self):
        from keepa_cli import client
        import zlib

        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(zlib.compress(b'{"a": 2}'), "deflate")):
            self.assertEqual(client._api_request("token", {"key": "k"}), {"a": 2})

    def test_encoding_header_case_insensitive(self):
        from keepa_cli import client

        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(gzip.compress(b'{"a": 3}'), "GZIP")):
            self.assertEqual(client._api_request("token", {"key": "k"}), {"a": 3})


if __name__ == "__main__":
    unittest.main()
