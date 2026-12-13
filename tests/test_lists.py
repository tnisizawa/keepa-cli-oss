"""Best Sellers / Most Rated Sellers / Lightning Deals のテスト"""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock


def _client_case_run(fn, body, *args, **kwargs):
    from keepa_cli import client

    calls = []

    def fake_request(endpoint, params, **extra):
        if endpoint == "token":
            return {"tokensLeft": 300, "refillRate": 5}
        calls.append((endpoint, params, extra))
        return body

    with mock.patch.object(client, "_api_request", side_effect=fake_request), \
            mock.patch.object(client, "_get_api_key", return_value="k"), \
            mock.patch.object(client, "_wait_for_tokens") as wait:
        result = fn(*args, **kwargs)
    return result, calls, wait


class TestBestSellers(unittest.TestCase):
    def _run(self, *args, body=None, **kwargs):
        body = body if body is not None else {
            "bestSellersList": {"domainId": 1, "lastUpdate": 7663320,
                                "categoryId": 281052,
                                "asinList": ["B001AAAAAA", "B002BBBBBB"]},
            "tokensLeft": 250, "refillRate": 5, "tokensConsumed": 50,
        }
        return _client_case_run(self._fn(), body, *args, **kwargs)

    @staticmethod
    def _fn():
        from keepa_cli import client
        return client.best_sellers

    def test_sends_category_and_range(self):
        _result, calls, wait = self._run(281052, range_=90)
        endpoint, params, _extra = calls[0]
        self.assertEqual(endpoint, "bestsellers")
        self.assertEqual(params["category"], "281052")
        self.assertEqual(params["range"], 90)
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=50, budget=mock.ANY)

    def test_accepts_product_group_name(self):
        result, calls, _wait = self._run("Beauty")
        self.assertEqual(calls[0][1]["category"], "Beauty")
        self.assertEqual(result["category"], "Beauty")

    def test_product_group_without_category_id_in_response(self):
        result, _calls, _wait = self._run(
            "Beauty",
            body={"bestSellersList": {"asinList": ["B001AAAAAA"]},
                  "tokensLeft": 250, "refillRate": 5},
        )
        self.assertIsNone(result["category_id"])

    def test_month_year_are_passed_together(self):
        _result, calls, _wait = self._run(281052, month=6, year=2024)
        params = calls[0][1]
        self.assertEqual((params["month"], params["year"]), (6, 2024))

    def test_variations_and_sublist(self):
        _result, calls, _wait = self._run(281052, variations=1, sublist=True)
        params = calls[0][1]
        self.assertEqual(params["variations"], 1)
        self.assertEqual(params["sublist"], 1)

    def test_returns_asins_and_last_update(self):
        result, _calls, _wait = self._run(281052)
        self.assertEqual(result["asins"], ["B001AAAAAA", "B002BBBBBB"])
        self.assertEqual(result["category_id"], 281052)
        self.assertTrue(result["found"])
        self.assertTrue(result["last_update_date"].startswith("2025-07-"))

    def test_missing_list_is_not_found(self):
        result, _calls, _wait = self._run(281052, body={"tokensLeft": 300, "refillRate": 5})
        self.assertFalse(result["found"])
        self.assertEqual(result["asins"], [])

    def test_month_without_year_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run(281052, month=6)

    def test_range_with_month_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run(281052, range_=30, month=6, year=2024)

    def test_invalid_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run(281052, range_=45)

    def test_month_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run(281052, month=13, year=2024)

    def test_sublist_with_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run(281052, range_=30, sublist=True)

    def test_invalid_variations_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run(281052, variations=2)

    def test_blank_category_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run("   ")


class TestBestSellersCommand(unittest.TestCase):
    @mock.patch("keepa_cli.cli.best_sellers")
    def test_lists_asins_with_limit(self, mock_best):
        from keepa_cli.cli import main

        mock_best.return_value = {
            "category": "281052", "category_id": 281052, "found": True,
            "asins": ["B001AAAAAA", "B002BBBBBB", "B003CCCCCC"],
            "total_count": 3, "last_update": 7663320,
            "last_update_date": "2025-07-27T00:00:00+00:00", "tokens_left": 250,
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["bestsellers", "281052", "--limit", "2"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("B001AAAAAA", out)
        self.assertIn("B002BBBBBB", out)
        self.assertNotIn("B003CCCCCC", out)
        self.assertIn("残り 1件", out)

    @mock.patch("keepa_cli.cli.best_sellers")
    def test_json_output(self, mock_best):
        from keepa_cli.cli import main

        mock_best.return_value = {
            "category": "Beauty", "category_id": None, "found": True,
            "asins": ["B001AAAAAA"], "total_count": 1, "last_update": None,
            "last_update_date": None, "tokens_left": 250,
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["bestsellers", "Beauty", "--json"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["asins"], ["B001AAAAAA"])
        self.assertEqual(payload["category"], "Beauty")

    @mock.patch("keepa_cli.cli.best_sellers")
    def test_missing_list_message(self, mock_best):
        from keepa_cli.cli import main

        mock_best.return_value = {
            "category": "999999", "category_id": 999999, "found": False,
            "asins": [], "total_count": 0, "last_update": None,
            "last_update_date": None, "tokens_left": 300,
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["bestsellers", "999999"])
        self.assertIn("見つかりませんでした", buf.getvalue())


class TestMostRatedSellers(unittest.TestCase):
    def test_sends_topseller_and_returns_ids(self):
        from keepa_cli import client

        body = {"sellerIdList": ["A1PA6795UKMFR9", "A2L77EE7U53NWQ"],
                "tokensLeft": 250, "refillRate": 5, "tokensConsumed": 50}
        result, calls, wait = _client_case_run(client.most_rated_sellers, body)
        endpoint, params, _extra = calls[0]
        self.assertEqual(endpoint, "topseller")
        self.assertEqual(params["domain"], 5)
        self.assertEqual(result["seller_ids"], ["A1PA6795UKMFR9", "A2L77EE7U53NWQ"])
        self.assertEqual(result["count"], 2)
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=50, budget=mock.ANY)

    def test_empty_body_returns_empty_list(self):
        from keepa_cli import client

        result, _calls, _wait = _client_case_run(
            client.most_rated_sellers, {"tokensLeft": 250, "refillRate": 5}
        )
        self.assertEqual(result["seller_ids"], [])

    @mock.patch("keepa_cli.cli.most_rated_sellers")
    def test_command_shows_numbered_list(self, mock_top):
        from keepa_cli.cli import main

        mock_top.return_value = {"seller_ids": ["A1PA6795UKMFR9"], "count": 1,
                                 "tokens_left": 250}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["topsellers"])
        self.assertIn("1. A1PA6795UKMFR9", buf.getvalue())


def _lightning_body():
    return {
        "lightningDeals": [{
            "domainId": 1, "lastUpdate": 7663523, "asin": "B00M0QVG3W",
            "title": "Canon PowerShot", "sellerId": "A2L77EE7U53NWQ",
            "sellerName": "Amazon Warehouse Deals", "dealId": "76fbc441",
            "dealPrice": 6999, "currentPrice": 9999, "isPrimeEligible": True,
            "isFulfilledByAmazon": True, "rating": 45, "totalReviews": 1834,
            "dealState": "AVAILABLE", "startTime": 7663200, "endTime": 7663620,
            "percentClaimed": 37, "percentOff": 30,
            "variation": [{"dimension": "Color", "value": "Black"}],
        }],
        "tokensLeft": 4495, "refillRate": 5, "tokensConsumed": 1,
    }


class TestLightningDeals(unittest.TestCase):
    def test_asin_request_costs_one_token(self):
        from keepa_cli import client

        result, calls, wait = _client_case_run(
            client.lightning_deals, _lightning_body(), "b00m0qvg3w", domain=1,
        )
        endpoint, params, _extra = calls[0]
        self.assertEqual(endpoint, "lightningdeal")
        self.assertEqual(params["asin"], "B00M0QVG3W")
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=1, budget=mock.ANY)
        item = result["items"][0]
        self.assertEqual(item["deal_price"], 69.99)
        self.assertEqual(item["current_price"], 99.99)
        self.assertEqual(item["rating"], 4.5)
        self.assertEqual(item["variation"], [{"dimension": "Color", "value": "Black"}])

    def test_state_filter_is_passed(self):
        from keepa_cli import client

        _result, calls, _wait = _client_case_run(
            client.lightning_deals, _lightning_body(), "B00M0QVG3W", state="AVAILABLE",
        )
        self.assertEqual(calls[0][1]["state"], "AVAILABLE")

    def test_full_list_requires_confirmation(self):
        from keepa_cli import client

        with self.assertRaises(ValueError) as cm:
            client.lightning_deals()
        self.assertIn("500", str(cm.exception))

    def test_full_list_with_confirmation_does_not_wait_for_tokens(self):
        from keepa_cli import client

        calls = []

        def fake_request(endpoint, params, **extra):
            if endpoint == "token":
                return {"tokensLeft": 100, "refillRate": 5}
            calls.append((endpoint, params))
            return _lightning_body()

        with mock.patch.object(client, "_api_request", side_effect=fake_request), \
                mock.patch.object(client, "_get_api_key", return_value="k"), \
                mock.patch.object(client, "_wait_for_tokens") as wait, \
                mock.patch.object(client.logger, "warning") as warn:
            client.lightning_deals(confirm_full_list=True)

        wait.assert_not_called()  # 500トークンを5分待つようなことはしない
        warn.assert_called_once()  # 残量不足は警告する
        self.assertNotIn("asin", calls[0][1])

    def test_invalid_state_is_rejected(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.lightning_deals("B00M0QVG3W", state="CHEAP")

    def test_whitespace_asin_is_not_treated_as_full_list(self):
        """空白だけの ASIN が全件（500トークン）扱いにならないこと"""
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.lightning_deals("   ")


class TestLightningCommand(unittest.TestCase):
    @mock.patch("keepa_cli.cli.lightning_deals")
    def test_asin_text_output(self, mock_lightning):
        from keepa_cli.cli import main

        mock_lightning.return_value = {
            "asin": "B00M0QVG3W", "count": 1, "tokens_left": 4494,
            "items": [{"asin": "B00M0QVG3W", "title": "Canon", "deal_price": 69.99,
                       "percent_off": 30, "deal_state": "AVAILABLE",
                       "end_time_iso": "2025-07-27T01:00:00+00:00"}],
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["lightning", "B00M0QVG3W", "--domain", "1"])
        self.assertEqual(code, 0)
        self.assertIn("B00M0QVG3W", buf.getvalue())
        self.assertIn("30% OFF", buf.getvalue())

    @mock.patch("keepa_cli.cli.lightning_deals")
    def test_all_without_yes_is_refused(self, mock_lightning):
        from keepa_cli.cli import main

        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["lightning", "--all"])
        self.assertEqual(code, 2)
        self.assertIn("500", err.getvalue())
        mock_lightning.assert_not_called()

    @mock.patch("keepa_cli.cli.lightning_deals")
    def test_neither_asin_nor_all_is_usage_error(self, mock_lightning):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()):
            code = main(["lightning"])
        self.assertEqual(code, 2)
        mock_lightning.assert_not_called()

    @mock.patch("keepa_cli.cli.lightning_deals")
    def test_asin_with_all_is_usage_error(self, mock_lightning):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()):
            code = main(["lightning", "B00M0QVG3W", "--all", "--yes"])
        self.assertEqual(code, 2)
        mock_lightning.assert_not_called()

    @mock.patch("keepa_cli.cli.lightning_deals")
    def test_all_with_yes_passes_confirmation(self, mock_lightning):
        from keepa_cli.cli import main

        mock_lightning.return_value = {"asin": None, "count": 0, "items": [],
                                       "tokens_left": 4000}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["lightning", "--all", "--yes"])
        self.assertEqual(code, 0)
        self.assertTrue(mock_lightning.call_args[1]["confirm_full_list"])


if __name__ == "__main__":
    unittest.main()
