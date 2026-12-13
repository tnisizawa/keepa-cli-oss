"""Product Finder（/query）のテスト。Keepa は叩かない"""
import json
import unittest
from unittest import mock


class TestProductFinder(unittest.TestCase):
    def _run(self, selection, body=None):
        from keepa_cli import client

        calls = []

        def fake_request(endpoint, params, **kwargs):
            calls.append((endpoint, params))
            if endpoint == "token":
                return {"tokensLeft": 200, "refillRate": 5}
            return body or {"asinList": ["B001", "B002"], "tokensLeft": 180, "refillRate": 5}

        with mock.patch.object(client, "_api_request", side_effect=fake_request), \
                mock.patch.object(client, "_get_api_key", return_value="k"), \
                mock.patch.object(client, "_wait_for_tokens") as wait:
            result = client.product_finder(selection)
        return result, calls, wait

    def test_sends_selection_with_default_per_page(self):
        result, calls, _wait = self._run({"rootCategory": 2127212051})
        endpoint, params = calls[-1]
        self.assertEqual(endpoint, "query")
        self.assertEqual(params["domain"], 5)
        self.assertEqual(json.loads(params["selection"]),
                         {"rootCategory": 2127212051, "perPage": 1000})

    def test_keeps_given_per_page(self):
        _result, calls, _wait = self._run({"perPage": 50})
        self.assertEqual(json.loads(calls[-1][1]["selection"])["perPage"], 50)

    def test_returns_asins_and_tokens(self):
        result, _calls, _wait = self._run(
            {}, body={"asinList": ["B001", "B002"], "totalResults": 5981,
                      "tokensLeft": 180, "refillRate": 5})
        self.assertEqual(result, {"asins": ["B001", "B002"], "total_results": 5981,
                                  "tokens_left": 180, "refill_rate": 5})

    def test_missing_asin_list_is_empty(self):
        result, _calls, _wait = self._run({}, body={"tokensLeft": 1, "refillRate": 5})
        self.assertEqual(result["asins"], [])

    def test_missing_total_results_is_none(self):
        result, _calls, _wait = self._run({}, body={"asinList": [], "tokensLeft": 1, "refillRate": 5})
        self.assertIsNone(result["total_results"])

    def test_waits_for_tokens_before_query(self):
        _result, _calls, wait = self._run({})
        wait.assert_called_once_with({"tokensLeft": 200, "refillRate": 5, "refillIn": 0}, needed=20)  # 10 + 1000/100

    def test_page_is_added_to_selection(self):
        from keepa_cli import client

        calls = []

        def fake_request(endpoint, params, **kwargs):
            calls.append((endpoint, params))
            if endpoint == "token":
                return {"tokensLeft": 200, "refillRate": 5}
            return {"asinList": [], "tokensLeft": 180, "refillRate": 5}

        with mock.patch.object(client, "_api_request", side_effect=fake_request), \
                mock.patch.object(client, "_get_api_key", return_value="k"), \
                mock.patch.object(client, "_wait_for_tokens"):
            client.product_finder({"perPage": 50}, page=3)
        self.assertEqual(json.loads(calls[-1][1]["selection"]), {"perPage": 50, "page": 3})

    def test_per_page_below_api_minimum_is_rejected(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.product_finder({"perPage": 20})

    def test_per_page_above_maximum_is_rejected_even_on_page_zero(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.product_finder({"perPage": 20000})

    def test_negative_page_is_rejected(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.product_finder({"perPage": 50}, page=-1)

    def test_page_past_ten_thousand_is_rejected(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.product_finder({"perPage": 1000}, page=11)


if __name__ == "__main__":
    unittest.main()
