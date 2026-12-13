"""実際の CLI 入口から通信の境界まで。外部通信と待機はすべて置き換える。"""
import gzip
import io
import json
import runpy
import sys
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, patch

from keepa_cli import client

A, B = "B001AAAAAA", "B002BBBBBB"
BALANCE = {"tokensLeft": 500, "refillRate": 5, "refillIn": 2000}


def response(**fields):
    reply = MagicMock()
    reply.__enter__.return_value = reply
    reply.headers = {}
    reply.read.return_value = json.dumps({**BALANCE, **fields}).encode()
    return reply


class TestRecovery(unittest.TestCase):
    def setUp(self):
        for name, target, kwargs in [
            ("send", "urllib.request.urlopen", {}),
            ("sleep", "time.sleep", {}),
            ("key", "keepa_cli.client._get_api_key", {"return_value": "dummy"}),
        ]:
            p = patch(target, **kwargs)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["keepa_cli", *args]), \
                redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            runpy.run_module("keepa_cli", run_name="__main__")
        return cm.exception.code, out.getvalue(), err.getvalue()

    def get_json(self, *args):
        code, out, _ = self.invoke("get", *args, "--json")
        return code, json.loads(out)

    def test_read_failure_not_replayed(self):
        for endpoint in ("product", "query", "category"):
            with self.subTest(endpoint=endpoint):
                reply = response()
                reply.read.side_effect = TimeoutError()
                self.send.reset_mock()
                self.send.return_value = reply
                with self.assertRaises(client.KeepaAPIError):
                    client._api_request(endpoint, {})
                self.send.assert_called_once()

    def test_server_error_not_replayed(self):
        self.send.side_effect = urllib.error.HTTPError(
            "https://example.invalid/", 503, "Unavailable", {}, io.BytesIO(b"{}"))
        with self.assertRaises(client.KeepaAPIError) as cm:
            client._api_request("product", {})
        self.assertEqual(cm.exception.status, 503)
        self.send.assert_called_once()

    def test_429_shares_wait_budget_with_initial_check(self):
        exhausted = json.dumps({"tokensLeft": 0, "refillRate": 1, "refillIn": 60000}).encode()
        rejected = urllib.error.HTTPError(
            "https://example.invalid/", 429, "Too Many Requests", {}, io.BytesIO(exhausted))
        self.send.side_effect = [
            response(tokensLeft=0, refillRate=1, refillIn=60000), response(tokensLeft=5),
            rejected, response(tokensLeft=0),
        ]
        ids = [f"B{i:09d}" for i in range(4)]
        code, data = self.get_json(*ids)
        self.assertEqual(code, 2)
        self.assertEqual(data["unprocessed_asins"], ids)
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual(sum(c.args[0] for c in self.sleep.call_args_list), 300)

    def test_429_with_consumption_is_not_replayed(self):
        error = urllib.error.HTTPError(
            "https://example.invalid/", 429, "Too Many Requests", {},
            io.BytesIO(b'{"tokensConsumed": 1}'))
        self.send.side_effect = [response(), error]
        code, data = self.get_json(A)
        self.assertEqual(code, 2)
        self.assertEqual(data["unconfirmed_asins"], [A])
        self.assertEqual(self.send.call_count, 2)

    def test_token_429_does_not_request_token_recursively(self):
        self.send.side_effect = urllib.error.HTTPError(
            "https://example.invalid/", 429, "Too Many Requests", {}, io.BytesIO(b"{}"))
        code, _, _ = self.invoke("token")
        self.assertEqual(code, 2)
        self.send.assert_called_once()

    def test_no_post_fetch_lookup_and_custom_average(self):
        self.send.side_effect = [response(tokensLeft=1), response(
            tokensLeft=0, products=[{"asin": A, "stats": {"avg": [770], "avg30": [900]}}])]
        code, data = self.get_json(A, "--stats", "7")
        self.assertEqual(code, 0)
        self.assertEqual(data["tokens_left"], 0)
        self.assertEqual(data["stats_days"], 7)
        self.assertEqual(data["items"][0]["avg"]["amazon"], 770)
        self.assertEqual(data["items"][0]["avg30"]["amazon"], 900)
        self.sleep.assert_not_called()

    def test_offers_failure_hides_stale_price(self):
        raw = {"asin": A, "offersSuccessful": False, "stats": {"current": [-1] * 10 + [1234]}}
        self.send.side_effect = [response(), response(products=[raw])]
        code, out, err = self.invoke(A, "--offers", "20")
        self.assertEqual(code, 1)
        self.assertNotIn("1,234", out)
        self.assertIn("更新失敗", out + err)

    def test_no_offers_is_success(self):
        self.send.side_effect = [response(), response(products=[{"asin": A, "offersSuccessful": True}])]
        code, data = self.get_json(A, "--offers", "20")
        self.assertEqual(code, 0)
        self.assertEqual(data["offers_failed_asins"], [])

    def test_offers_failed_json_retains_other_prices(self):
        raw = {"asin": A, "offersSuccessful": False, "stats": {"current": [100] * 19}}
        self.send.side_effect = [response(), response(products=[raw])]
        code, data = self.get_json(A, "--offers", "20")
        self.assertEqual(code, 1)
        self.assertEqual(data["offers_failed_asins"], [A])
        self.assertEqual(data["items"][0]["amazonPrice"], 100)
        for key in ("fbaPrice", "fbmPrice", "warehousePrice", "buyBoxPrice"):
            self.assertIsNone(data["items"][0][key])

    def test_empty_response_is_failure(self):
        self.send.side_effect = [response(), response(products=[])]
        code, data = self.get_json(A)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing_asins"], [A])

    def test_missing_and_invalid_are_distinct(self):
        self.send.side_effect = [response(), response(products=[{"asin": A, "productType": 4}])]
        code, data = self.get_json(A, B)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing_asins"], [B])
        self.assertEqual(data["invalid_asins"], [A])
        self.assertEqual(data["returned_count"], 0)

    def test_error_with_payload_retains_product(self):
        self.send.side_effect = [response(), response(products=[{"asin": A}], error={"message": "partial"})]
        code, data = self.get_json(A)
        self.assertEqual(code, 1)
        self.assertEqual(data["items"][0]["asin"], A)
        self.assertTrue(data["errors"])

    def test_later_timeout_keeps_items_and_separates_unsent(self):
        ids = [f"B{i:09d}" for i in range(41)]
        batch = [{"asin": a} for a in ids[:20]]
        self.send.side_effect = [response(), response(products=batch), TimeoutError()]
        code, data = self.get_json(*ids)
        self.assertEqual(code, 1)
        self.assertEqual(data["returned_count"], 20)
        self.assertEqual(data["unconfirmed_asins"], ids[20:40])
        self.assertEqual(data["unprocessed_asins"], ids[40:])
        self.assertEqual(data["missing_asins"], [])
        self.assertEqual(self.send.call_count, 3)

    def test_deduplicate_across_batches(self):
        ids = [f"B{i:09d}" for i in range(20)]
        self.send.side_effect = [response(), response(products=[{"asin": a} for a in ids])]
        code, data = self.get_json(*ids, ids[0].lower())
        self.assertEqual(code, 0)
        self.assertEqual(data["asin_count"], 21)
        self.assertEqual(data["returned_count"], 20)
        self.assertEqual(self.send.call_count, 2)

    def test_recheck_after_refill(self):
        self.send.side_effect = [response(tokensLeft=0, refillIn=49000), response(tokensLeft=1),
                                 response(products=[{"asin": A}])]
        code, _ = self.get_json(A)
        self.assertEqual(code, 0)
        self.assertIn("/token?", self.send.call_args_list[1].args[0].full_url)
        self.assertGreaterEqual(self.sleep.call_args.args[0], 49)

    def test_insufficient_after_wait_never_sends(self):
        self.send.return_value = response(tokensLeft=1)
        code, data = self.get_json(A, B, "--offers", "100")
        self.assertEqual(code, 2)
        self.assertEqual(data["unprocessed_asins"], [A, B])
        self.assertLessEqual(sum(c.args[0] for c in self.sleep.call_args_list), 300)
        self.assertTrue(all("/token?" in c.args[0].full_url for c in self.send.call_args_list))

    def test_direct_category_wins_across_batches(self):
        self.send.side_effect = [
            response(), response(categories={}, categoryParents={"11": {"name": "summary"}}),
            response(categories={"11": {"name": "full", "productCount": 123}}),
        ]
        result = client.fetch_categories(list(range(1, 12)), parents=True)
        self.assertEqual(result[11]["product_count"], 123)

    def test_truncated_gzip(self):
        reply = response()
        reply.headers = {"Content-Encoding": "gzip"}
        reply.read.return_value = gzip.compress(b"{}")[:-5]
        self.send.return_value = reply
        code, _, err = self.invoke("token")
        self.assertEqual(code, 2)
        self.assertIn("Keepa API", err)

    def test_malformed_payload_does_not_hide_good_products(self):
        self.send.side_effect = [response(), response(products=[
            {"asin": A}, {"asin": B, "stats": {"current": "bad"}},
        ])]
        code, data = self.get_json(A, B)
        self.assertEqual(code, 1)
        self.assertEqual(data["unconfirmed_asins"], [B])
        self.assertEqual(data["items"][0]["asin"], A)

    def test_bad_paging_rejected_before_network(self):
        # page×perPage は 10,000 まで許される（ちょうど 10,000 は可）。
        for bad in ({"perPage": None}, {"page": False}, {"page": 1.5},
                    {"page": 11, "perPage": 1000}, {"perPage": "100"}):
            with self.subTest(bad=bad):
                code, _, _ = self.invoke("find", "--selection", json.dumps(bad))
                self.assertEqual(code, 2)
        self.send.assert_not_called()
