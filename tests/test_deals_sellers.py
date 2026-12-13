"""Browsing Deals / Seller Information / Seller Finder のテスト"""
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


def _deal_body():
    return {
        "deals": {
            "dr": [{
                "asin": "B00M0QVG3W", "parentAsin": None,
                "title": "Canon <b>PowerShot</b> SX400", "rootCat": 502394,
                "categories": [502394], "image": [54, 49],
                "current": [4999, 4899, -1, 15230],
                "currentSince": [7663000, 7663000, 0, 7663000],
                "deltaLast": [-200, -100, 0, 500],
                "delta": [[-600, -500, 0, -1200]] * 4,
                "deltaPercent": [[-12, -9, 0, -7]] * 4,
                "avg": [[5599, 5399, 0, 16430]] * 4,
                "lastUpdate": 7663520, "creationDate": 7663400,
                "lightningEnd": 0, "warehouseCondition": 0,
                "warehouseConditionComment": None,
            }],
            "categoryIds": [502394],
            "categoryNames": ["Camera & Photo"],
            "categoryCount": [1],
        },
        "tokensLeft": 295, "refillRate": 5, "tokensConsumed": 5,
    }


class TestBrowsingDeals(unittest.TestCase):
    def _run(self, selection=None, *args, body=None, **kwargs):
        from keepa_cli import client

        selection = selection if selection is not None else {"priceTypes": [0]}
        return _client_case_run(client.browsing_deals, body or _deal_body(),
                                selection, *args, **kwargs)

    def test_domain_id_and_page_are_filled(self):
        _result, calls, wait = self._run({"priceTypes": [0]}, page=2, domain=1)
        endpoint, params, _extra = calls[0]
        self.assertEqual(endpoint, "deal")
        selection = json.loads(params["selection"])
        self.assertEqual(selection["domainId"], 1)
        self.assertEqual(selection["page"], 2)
        self.assertEqual(selection["priceTypes"], [0])
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=5, budget=mock.ANY)

    def test_parse_deal_prices_and_category_name(self):
        result, _calls, _wait = self._run({"priceTypes": [0]}, domain=1)
        item = result["items"][0]
        self.assertEqual(item["price"], 49.99)
        self.assertEqual(item["delta_percent"], -12)
        self.assertEqual(item["avg"], 55.99)
        self.assertEqual(item["root_category_name"], "Camera & Photo")
        self.assertEqual(result["categories"][0]["name"], "Camera & Photo")

    def test_sales_rank_price_type_keeps_integers(self):
        result, _calls, _wait = self._run({"priceTypes": [3]}, domain=1)
        self.assertEqual(result["items"][0]["price"], 15230)

    def test_page_falls_back_to_selection(self):
        _result, calls, _wait = self._run({"priceTypes": [0], "page": 3}, page=None)
        self.assertEqual(json.loads(calls[0][1]["selection"])["page"], 3)

    def test_date_range_is_normalized_to_int(self):
        _result, calls, _wait = self._run({"priceTypes": [0], "dateRange": "1"}, domain=1)
        self.assertEqual(json.loads(calls[0][1]["selection"])["dateRange"], 1)

    def test_page_past_the_ten_thousand_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"priceTypes": [0]}, page=67)

    def test_page_falls_back_to_selection(self):
        _result, calls, _wait = self._run({"priceTypes": [0], "page": 3}, page=None)
        self.assertEqual(json.loads(calls[0][1]["selection"])["page"], 3)

    def test_date_range_is_normalized_to_int(self):
        _result, calls, _wait = self._run({"priceTypes": [0], "dateRange": "1"}, domain=1)
        self.assertEqual(json.loads(calls[0][1]["selection"])["dateRange"], 1)

    def test_page_past_the_ten_thousand_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"priceTypes": [0]}, page=67)

    def test_price_types_is_required(self):
        with self.assertRaises(ValueError) as cm:
            self._run({})
        self.assertIn("priceTypes", str(cm.exception))

    def test_multiple_price_types_are_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"priceTypes": [0, 1]})

    def test_unknown_price_type_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"priceTypes": [4]})

    def test_invalid_date_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"priceTypes": [0], "dateRange": 5})

    def test_negative_page_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"priceTypes": [0]}, page=-1)

    def test_long_selection_is_sent_as_post(self):
        _result, calls, _wait = self._run(
            {"priceTypes": [0], "titleSearch": "x" * 2000}
        )
        _endpoint, params, extra = calls[0]
        self.assertIsNotNone(extra.get("post_body"))
        self.assertEqual(extra["post_body"]["priceTypes"], [0])
        # POST のときは長い selection を URL に載せない
        self.assertNotIn("selection", params)


class TestDealsCommand(unittest.TestCase):
    @mock.patch("keepa_cli.cli.browsing_deals")
    def test_text_output_marks_discount(self, mock_deals):
        from keepa_cli.cli import main

        mock_deals.return_value = {
            "items": [{"asin": "B00M0QVG3W", "title": "Canon", "price": 49.99,
                       "delta_percent": -12, "avg": 55.99}],
            "count": 1, "page": 0, "categories": [], "tokens_left": 295,
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["deals", "--selection", '{"priceTypes": [0]}', "--domain", "1"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("B00M0QVG3W", out)
        self.assertIn("-12%", out)

    @mock.patch("keepa_cli.cli.browsing_deals")
    def test_json_output(self, mock_deals):
        from keepa_cli.cli import main

        mock_deals.return_value = {"items": [{"asin": "B00M0QVG3W"}], "count": 1,
                                   "page": 0, "categories": [], "tokens_left": 295}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["deals", "--selection", '{"priceTypes": [0]}', "--json"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["items"][0]["asin"], "B00M0QVG3W")


def _seller_body():
    return {
        "sellers": {
            "A2L77EE7U53NWQ": {
                "sellerId": "A2L77EE7U53NWQ", "sellerName": "Amazon Warehouse Deals",
                "businessName": "Amazon EU S.a r.l.",
                "address": ["38 avenue John F. Kennedy", "L-1855", "LU"],
                "tradeNumber": "HRB 123456", "vatID": "DE123456789",
                "phoneNumber": "800 1234 567", "email": "info@example.com",
                "businessType": "Unternehmen in Privatbesitz",
                "representative": "Max Mustermann",
                "hasFBA": True, "trackingSince": 2700145, "lastUpdate": 2711319,
                "lastRatingUpdate": 2711319,
                "ratingCount": [3, 10, 98, 321],
                "positiveRating": [96, 98, 98, 95],
                "negativeRating": [3, 1, 1, 3],
                "neutralRating": [1, 1, 1, 2],
                "totalStorefrontAsins": [2711319, 1200],
                "asinList": ["B00M0QVG3W", "B00M4KCH2A"],
                "asinListLastSeen": [2711319, 2711311],
            }
        },
        "tokensLeft": 299, "refillRate": 5, "tokensConsumed": 1,
    }


class TestSellerInfo(unittest.TestCase):
    def _run(self, *args, body=None, **kwargs):
        from keepa_cli import client

        return _client_case_run(client.seller_info, body or _seller_body(), *args, **kwargs)

    def test_comma_is_not_escaped_in_seller_ids(self):
        _result, calls, wait = self._run("A2L77EE7U53NWQ")
        _endpoint, params, extra = calls[0]
        self.assertEqual(params["seller"], "A2L77EE7U53NWQ")
        self.assertEqual(extra["safe"], ",")
        self.assertEqual(extra["tokens_needed"], 1)
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=1, budget=mock.ANY)

    def test_batch_dedupes_and_uppercases(self):
        _result, calls, _wait = self._run(["a2l77ee7u53nwq", "A2L77EE7U53NWQ",
                                          "A3EX3RPFGJNC29"])
        self.assertEqual(calls[0][1]["seller"], "A2L77EE7U53NWQ,A3EX3RPFGJNC29")

    def test_storefront_adds_nine_tokens_and_param(self):
        _result, calls, wait = self._run("A2L77EE7U53NWQ", storefront=True)
        self.assertEqual(calls[0][1]["storefront"], 1)
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=10, budget=mock.ANY)

    def test_storefront_with_batch_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run(["A2L77EE7U53NWQ", "A3EX3RPFGJNC29"], storefront=True)

    def test_more_than_hundred_sellers_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run([f"A{i:08d}" for i in range(101)])

    def test_parses_rating_arrays_and_storefront(self):
        result, _calls, _wait = self._run("A2L77EE7U53NWQ")
        seller = result["sellers"]["A2L77EE7U53NWQ"]
        self.assertEqual(seller["country"], "LU")
        self.assertEqual(seller["rating_count"], [3, 10, 98, 321])
        self.assertEqual(seller["positive_rating"][-1], 95)
        self.assertEqual(seller["storefront_asin_count"], 1200)
        self.assertEqual(seller["asins"], ["B00M0QVG3W", "B00M4KCH2A"])

    def test_missing_seller_is_reported(self):
        result, _calls, _wait = self._run(["A2L77EE7U53NWQ", "A9NOTFOUND99"])
        self.assertEqual(result["missing"], ["A9NOTFOUND99"])

    def test_empty_seller_list_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run([])


class TestSellerCommand(unittest.TestCase):
    @mock.patch("keepa_cli.cli.seller_info")
    def test_prints_seller_details(self, mock_info):
        from keepa_cli.cli import main

        mock_info.return_value = {
            "sellers": {"A2L77EE7U53NWQ": {
                "seller_id": "A2L77EE7U53NWQ", "seller_name": "Amazon Warehouse Deals",
                "business_name": "Amazon EU", "address": ["a", "b", "LU"],
                "has_fba": True, "rating_count": [3, 10, 98, 321],
                "positive_rating": [96, 98, 98, 95], "storefront_asin_count": 1200,
                "asins": ["B00M0QVG3W"], "tracking_since_date": None,
                "last_update_date": None, "storefront_last_update_date": None,
            }},
            "requested": ["A2L77EE7U53NWQ"], "missing": [], "tokens_left": 299,
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["seller", "A2L77EE7U53NWQ"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("Amazon Warehouse Deals", out)
        self.assertIn("評価数", out)
        self.assertIn("B00M0QVG3W", out)

    @mock.patch("keepa_cli.cli.seller_info")
    def test_json_output(self, mock_info):
        from keepa_cli.cli import main

        mock_info.return_value = {"sellers": {}, "requested": ["A2L77EE7U53NWQ"],
                                  "missing": ["A2L77EE7U53NWQ"], "tokens_left": 300}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["seller", "A2L77EE7U53NWQ", "--json"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["missing"], ["A2L77EE7U53NWQ"])

    def test_invalid_seller_id_is_rejected(self):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                main(["seller", "bad id!"])


class TestSellerFinder(unittest.TestCase):
    def _run(self, selection, **kwargs):
        from keepa_cli import client

        body = {"sellerIdList": ["A1PA6795UKMFR9"], "totalResults": 45,
                "tokensLeft": 240, "refillRate": 5}
        return _client_case_run(client.seller_finder, body, selection, **kwargs)

    def test_sends_selection_and_returns_ids(self):
        result, calls, wait = self._run({"addressCountry": ["cn"]})
        endpoint, params, _extra = calls[0]
        self.assertEqual(endpoint, "sellerquery")
        selection = json.loads(params["selection"])
        self.assertEqual(selection["addressCountry"], ["cn"])
        self.assertNotIn("perPage", selection)  # 既定は API 任せ（50）
        self.assertEqual(result["seller_ids"], ["A1PA6795UKMFR9"])
        self.assertEqual(result["total_results"], 45)
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=11, budget=mock.ANY)  # 10 + 100/100

    def test_page_and_per_page(self):
        _result, calls, wait = self._run(
            {"hasFBA": True, "perPage": 200}, page=1,
        )
        selection = json.loads(calls[0][1]["selection"])
        self.assertEqual((selection["perPage"], selection["page"]), (200, 1))
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=12, budget=mock.ANY)

    def test_query_without_filter_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({})

    def test_paging_only_query_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"perPage": 100, "sort": [["currentRatingCount", "desc"]]})

    def test_per_page_below_minimum_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"hasFBA": True, "perPage": 20})

    def test_page_past_ten_thousand_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"hasFBA": True, "perPage": 500}, page=21)

    def test_sort_with_more_than_three_entries_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"hasFBA": True,
                       "sort": [["currentRatingCount", "desc"], ["currentRating", "asc"],
                                ["ratingCount90", "desc"], ["trackedSince", "asc"]]})

    def test_long_selection_uses_post(self):
        _result, calls, _wait = self._run({"sellerName": "x" * 2000})
        self.assertIsNotNone(calls[0][2].get("post_body"))
        self.assertNotIn("selection", calls[0][1])

    @mock.patch("keepa_cli.cli.seller_finder")
    def test_command_lists_ids(self, mock_finder):
        from keepa_cli.cli import main

        mock_finder.return_value = {"seller_ids": ["A1PA6795UKMFR9"], "total_results": 45,
                                    "tokens_left": 240, "refill_rate": 5}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["sellers", "--selection", '{"hasFBA": true}'])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("該当出品者: 45件", out)
        self.assertIn("A1PA6795UKMFR9", out)

    @mock.patch("keepa_cli.cli.seller_finder")
    def test_per_page_option_goes_into_selection(self, mock_finder):
        from keepa_cli.cli import main

        mock_finder.return_value = {"seller_ids": [], "total_results": 0,
                                    "tokens_left": 240, "refill_rate": 5}
        with redirect_stdout(io.StringIO()):
            main(["sellers", "--selection", '{"hasFBA": true}', "--per-page", "500"])
        self.assertEqual(mock_finder.call_args[0][0]["perPage"], 500)


if __name__ == "__main__":
    unittest.main()
