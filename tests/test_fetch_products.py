"""fetch_products / token 待ちのテスト（Keepa は叩かない）"""
import unittest
from unittest import mock

ASIN = "B000AAAAAA"


def _product(asin, *, amazon=1000):
    current = [-1] * 19
    current[0] = amazon
    return {"asin": asin, "title": "t", "stats": {"current": current}}


class TestFetchProducts(unittest.TestCase):
    def _run(self, asins, *, body_products=None, **kwargs):
        from keepa_cli import client

        calls = []

        def fake_request(endpoint, params, **kw):
            calls.append((endpoint, params, kw))
            if endpoint == "token":
                return {"tokensLeft": 500, "refillRate": 5, "refillIn": 0}
            products = body_products if body_products is not None else [
                _product(a) for a in params["asin"].split(",")
            ]
            return {"products": products, "tokensLeft": 490, "refillRate": 5,
                    "tokensConsumed": 1}

        with mock.patch.object(client, "_api_request", side_effect=fake_request), \
                mock.patch.object(client, "_get_api_key", return_value="k"), \
                mock.patch.object(client, "_wait_for_tokens"):
            result = client.fetch_products(asins, **kwargs)
        return result, calls

    def test_sends_literal_commas_and_expected_params(self):
        _result, calls = self._run([ASIN, "B000BBBBBB"])
        endpoint, params, kwargs = [c for c in calls if c[0] == "product"][0]
        self.assertEqual(endpoint, "product")
        self.assertEqual(params["asin"], f"{ASIN},B000BBBBBB")
        self.assertEqual(params["history"], "0")
        self.assertEqual(params["stats"], "365")
        self.assertEqual(params["rating"], "0")
        self.assertNotIn("offers", params)
        self.assertEqual(kwargs["safe"], ",")
        self.assertEqual(kwargs["tokens_needed"], 2)  # 2 ASIN × 1

    def test_offers_parameter_is_passed(self):
        _result, calls = self._run([ASIN], offers=20)
        _endpoint, params, _kwargs = [c for c in calls if c[0] == "product"][0]
        self.assertEqual(params["offers"], "20")

    def test_rating_flag(self):
        _result, calls = self._run([ASIN], rating=True)
        _endpoint, params, _kwargs = [c for c in calls if c[0] == "product"][0]
        self.assertEqual(params["rating"], "1")

    def test_offers_and_rating_both_count_toward_tokens(self):
        """offers 指定でも rating の最大+1/ASIN は別に加算される（公式仕様）"""
        _result, calls = self._run([ASIN], offers=20, rating=True)
        _endpoint, _params, kwargs = [c for c in calls if c[0] == "product"][0]
        self.assertEqual(kwargs["tokens_needed"], 6 * 2 + 1)  # 20件=2ページ×6 + rating 1

    def test_domain_is_passed_and_prices_scaled(self):
        result, calls = self._run([ASIN], domain=1, body_products=[_product(ASIN, amazon=1999)])
        _endpoint, params, _kwargs = [c for c in calls if c[0] == "product"][0]
        self.assertEqual(params["domain"], 1)
        self.assertEqual(result[0]["amazonPrice"], 19.99)

    def test_batches_by_batch_size(self):
        from keepa_cli import client

        asins = [f"B{i:09d}" for i in range(client.KEEPA_BATCH_SIZE + 5)]
        _result, calls = self._run(asins)
        product_calls = [c for c in calls if c[0] == "product"]
        self.assertEqual(len(product_calls), 2)
        self.assertEqual(len(product_calls[0][1]["asin"].split(",")), client.KEEPA_BATCH_SIZE)
        self.assertEqual(len(product_calls[1][1]["asin"].split(",")), 5)

    def test_missing_asins_are_simply_absent(self):
        """Keepa が返さなかった ASIN は結果に含まれない（トークンは消費される）"""
        result, _calls = self._run([ASIN, "B000MISSNG"], body_products=[_product(ASIN)])
        self.assertEqual([r["asin"] for r in result], [ASIN])

    def test_invalid_domain_raises(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.fetch_products([ASIN], domain=7)


class TestWaitForTokens(unittest.TestCase):
    def test_no_wait_when_enough(self):
        from keepa_cli import client

        with mock.patch.object(client.time, "sleep") as sleep:
            client._wait_for_tokens({"tokensLeft": 100, "refillRate": 5}, needed=50)
        sleep.assert_not_called()

    @mock.patch("keepa_cli.client.get_token_status", return_value={"tokensLeft": 100})
    def test_waits_for_needed_deficit(self, check):
        from keepa_cli import client

        with mock.patch.object(client.time, "sleep") as sleep:
            client._wait_for_tokens({"tokensLeft": 10, "refillRate": 5}, needed=30)  # 20トークン足りない = 4分
        self.assertEqual(sleep.call_args[0][0], 241)

    @mock.patch("keepa_cli.client.get_token_status", return_value={"tokensLeft": 100})
    def test_zero_refill_rate_rechecks_balance(self, check):
        from keepa_cli import client

        with mock.patch.object(client.time, "sleep") as sleep:
            client._wait_for_tokens({"tokensLeft": 0, "refillRate": 0}, needed=50)
        check.assert_called_once()
        self.assertEqual(sleep.call_args[0][0], 61)

    @mock.patch("keepa_cli.client.get_token_status", return_value={"tokensLeft": 5})
    def test_caps_long_waits(self, check):
        from keepa_cli import client

        with mock.patch.object(client.time, "sleep") as sleep, self.assertRaises(client.KeepaAPIError):
            client._wait_for_tokens({"tokensLeft": 0, "refillRate": 1}, needed=1000)  # 理論値1000分
        self.assertLessEqual(sleep.call_args[0][0], 300)


if __name__ == "__main__":
    unittest.main()
