"""Graph Image API（/graphimage）のテスト。実際の画像取得はしない"""
import gzip
import io
import json
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from unittest import mock

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class _Resp:
    def __init__(self, body: bytes, encoding: str = "", content_type: str = "image/png"):
        self._body = body
        self.headers = Message()
        if encoding:
            self.headers["Content-Encoding"] = encoding
        self.headers["Content-Type"] = content_type

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(code: int, body: dict):
    raw = json.dumps(body).encode()
    headers = Message()
    headers["Content-Type"] = "application/json"
    return urllib.error.HTTPError(
        "https://api.keepa.com/graphimage", code, "error", headers, io.BytesIO(raw)
    )


class TestGraphImage(unittest.TestCase):
    def test_image_error_hides_key_in_http_and_json_responses(self):
        from keepa_cli import client

        key = "fake+graph/key"
        body = {"error": {"message": f"Rejected {key}",
                          "details": "key=fake%2Bgraph%2Fkey"}}
        for response in (_http_error(400, body),
                         _Resp(json.dumps(body).encode(), content_type="application/json")):
            with self.subTest(response_type=type(response).__name__):
                kwargs = ({"side_effect": response} if isinstance(response, Exception)
                          else {"return_value": response})
                with mock.patch.object(client.urllib.request, "urlopen", **kwargs):
                    with self.assertRaises(client.KeepaAPIError) as caught:
                        client._api_request_bytes("graphimage", {"key": key})
                self.assertNotIn(key, str(caught.exception))
                self.assertNotIn("fake%2Bgraph%2Fkey", caught.exception.details)

    def _run(self, *args, data=PNG, **kwargs):
        from keepa_cli import client

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "chart.png"
            with mock.patch.object(client, "_api_request_bytes", return_value=data) as req, \
                    mock.patch.object(client, "_get_api_key", return_value="k"), \
                    mock.patch.object(client, "get_token_status",
                                      return_value={"tokensLeft": 300, "refillRate": 5,
                                                    "refillIn": 0}), \
                    mock.patch.object(client, "_wait_for_tokens") as wait:
                result = client.graph_image(*args, output, **kwargs)
                written = output.read_bytes()
        return result, req, wait, written

    def test_saves_png_and_sends_basic_params(self):
        result, req, wait, written = self._run("b00m0qvg3w", domain=1)
        params = req.call_args[0][1]
        self.assertEqual(req.call_args[0][0], "graphimage")
        self.assertEqual(params["asin"], "B00M0QVG3W")
        self.assertEqual(params["domain"], 1)
        self.assertEqual(written, PNG)
        self.assertEqual(result["bytes"], len(PNG))
        self.assertEqual(result["asin"], "B00M0QVG3W")
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=1, budget=mock.ANY)

    def test_types_string_with_colors(self):
        _result, req, _wait, _written = self._run(
            "B00M0QVG3W", types="16,17:8888dd,#11:00ff00",
        )
        self.assertEqual(req.call_args[0][1]["types"], "16,17:8888dd,11:00ff00")

    def test_subranks_and_monthlysold(self):
        _result, req, _wait, _written = self._run(
            "B00M0QVG3W", subranks=1, monthlysold=True, range_=90, lw=2,
        )
        params = req.call_args[0][1]
        self.assertEqual(params["subranks"], 1)
        self.assertEqual(params["monthlysold"], 1)
        self.assertEqual(params["range"], 90)
        self.assertEqual(params["lw"], 2.0)

    def test_mixing_graph_types_is_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self._run("B00M0QVG3W", types="16,18")
        self.assertIn("混ぜられません", str(cm.exception))

    def test_unknown_type_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run("B00M0QVG3W", types="99")

    def test_bad_color_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run("B00M0QVG3W", types="16:xyz")

    def test_types_with_subranks_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run("B00M0QVG3W", types="16", subranks=1)

    def test_line_width_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run("B00M0QVG3W", lw=4)

    def test_width_below_minimum_is_raised(self):
        _result, req, _wait, _written = self._run("B00M0QVG3W", width=100, height=50)
        params = req.call_args[0][1]
        self.assertEqual(params["width"], 300)
        self.assertEqual(params["height"], 150)

    def test_title_and_legend_flags(self):
        _result, req, _wait, _written = self._run(
            "B00M0QVG3W", title=False, legend=True, yzoom=False,
        )
        params = req.call_args[0][1]
        self.assertEqual(params["title"], 0)
        self.assertEqual(params["legend"], 1)
        self.assertEqual(params["yzoom"], 0)

    def test_blank_asin_is_rejected(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.graph_image("  ", "x.png")


class TestApiRequestBytes(unittest.TestCase):
    def test_gzip_png_is_decompressed(self):
        from keepa_cli import client

        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(gzip.compress(PNG), "gzip")):
            self.assertEqual(client._api_request_bytes("graphimage", {"key": "k"}), PNG)

    def test_json_error_becomes_keepa_api_error(self):
        from keepa_cli import client

        body = {"error": {"message": "asin invalid"}, "tokensLeft": 3}
        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(json.dumps(body).encode(),
                                                  content_type="application/json")):
            with self.assertRaises(client.KeepaAPIError) as cm:
                client._api_request_bytes("graphimage", {"key": "k"})
        self.assertIn("asin invalid", str(cm.exception))
        self.assertEqual(cm.exception.tokens_left, 3)

    @mock.patch("keepa_cli.client.get_token_status",
                return_value={"tokensLeft": 200, "refillRate": 5, "refillIn": 0})
    def test_429_is_retried(self, _check):
        from keepa_cli import client

        body = {"error": {"message": "out of tokens"}, "tokensLeft": -3,
                "refillRate": 5, "refillIn": 1000, "tokensConsumed": 0}
        with mock.patch.object(client.urllib.request, "urlopen",
                               side_effect=[_http_error(429, body), _Resp(PNG)]), \
                mock.patch.object(client.time, "sleep") as sleep:
            self.assertEqual(client._api_request_bytes("graphimage", {"key": "k"}), PNG)
        sleep.assert_called_once()

    def test_non_png_non_json_is_reported(self):
        from keepa_cli import client

        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=_Resp(b"<html>", content_type="text/html")):
            with self.assertRaises(client.KeepaAPIError) as cm:
                client._api_request_bytes("graphimage", {"key": "k"})
        self.assertIn("PNG", str(cm.exception))


class TestGraphCommand(unittest.TestCase):
    @mock.patch("keepa_cli.cli.graph_image")
    def test_default_output_name(self, mock_graph):
        from keepa_cli.cli import main

        mock_graph.return_value = {"asin": "B00M0QVG3W", "path": "B00M0QVG3W-graph.png",
                                   "bytes": 1234}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["graph", "B00M0QVG3W"])
        self.assertEqual(code, 0)
        self.assertEqual(mock_graph.call_args[0][1], "B00M0QVG3W-graph.png")
        self.assertIn("保存しました", buf.getvalue())

    @mock.patch("keepa_cli.cli.graph_image")
    def test_output_and_flags(self, mock_graph):
        from keepa_cli.cli import main

        mock_graph.return_value = {"asin": "B00M0QVG3W", "path": "out.png", "bytes": 10}
        with redirect_stdout(io.StringIO()):
            main(["graph", "B00M0QVG3W", "-o", "out.png", "--range", "31",
                  "--no-title", "--width", "800"])
        kwargs = mock_graph.call_args[1]
        self.assertEqual(mock_graph.call_args[0][1], "out.png")
        self.assertEqual(kwargs["range_"], 31)
        self.assertIs(kwargs["title"], False)
        self.assertEqual(kwargs["width"], 800)

    @mock.patch("keepa_cli.cli.graph_image")
    def test_json_output(self, mock_graph):
        from keepa_cli.cli import main

        mock_graph.return_value = {"asin": "B00M0QVG3W", "path": "out.png", "bytes": 10}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["graph", "B00M0QVG3W", "-o", "out.png", "--json"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["path"], "out.png")


if __name__ == "__main__":
    unittest.main()
