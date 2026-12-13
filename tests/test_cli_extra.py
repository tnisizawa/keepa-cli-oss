"""CLI の引数処理・新サブコマンド（find / categories）・エラー終了コードのテスト"""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from keepa_cli.client import ProductReport


def _fake_product(asin="B001AAAAAA"):
    return {
        "asin": asin, "title": "テスト商品", "brand": None,
        "drops30": 0, "drops90": 0, "drops180": 0, "drops365": 0,
        "salesRank": None, "monthlySold": None, "soldPerNewSeller": None,
        "amazonPrice": None, "amazonSeller": False,
        "newPrice": None, "fbaPrice": None, "fbmPrice": None,
        "warehousePrice": None, "buyBoxPrice": None, "usedPrice": None,
        "countNew": 0, "countUsed": 0, "countReviews": 0, "rating": None,
        "avg30": None, "avg90": None, "avg180": None, "avg365": None,
        "listedSince": None, "listedSinceDate": None,
        "lastUpdate": None, "lastUpdateDate": None, "offersSuccessful": None,
        "productType": 0,
    }


class TestArgumentHandling(unittest.TestCase):
    @patch("keepa_cli.cli.fetch_product_report", return_value=ProductReport())
    def test_lowercase_asin_is_uppercased(self, mock_fetch):
        from keepa_cli.cli import main

        with redirect_stdout(io.StringIO()):
            main(["get", "b001aaaaaa"])
        self.assertEqual(mock_fetch.call_args[0][0], ["B001AAAAAA"])

    def test_json_only_does_not_become_an_asin(self):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            main(["--json"])
        self.assertNotEqual(cm.exception.code, 0)

    def test_stats_rejects_non_number_with_clear_message(self):
        from keepa_cli.cli import main

        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit):
            main(["get", "B001AAAAAA", "--stats", "abc"])
        self.assertIn("整数", err.getvalue())

    def test_offers_out_of_range_rejected(self):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["get", "B001AAAAAA", "--offers", "10"])

    def test_invalid_domain_rejected(self):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["get", "B001AAAAAA", "--domain", "7"])


class TestGetOutput(unittest.TestCase):
    @patch("keepa_cli.cli.fetch_product_report")
    def test_missing_asin_is_reported(self, mock_fetch):
        from keepa_cli.cli import main

        mock_fetch.return_value = ProductReport([_fake_product("B001AAAAAA")])
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["get", "B001AAAAAA", "B002BBBBBB"])
        self.assertEqual(code, 1)
        self.assertIn("Keepa から返らなかったASIN: B002BBBBBB", buf.getvalue())

    @patch("keepa_cli.cli.fetch_product_report")
    def test_json_reports_requested_and_returned(self, mock_fetch):
        from keepa_cli.cli import main

        mock_fetch.return_value = ProductReport([_fake_product("B001AAAAAA")])
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["get", "B001AAAAAA", "B002BBBBBB", "--json"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["asin_count"], 2)
        self.assertEqual(payload["returned_count"], 1)
        self.assertEqual(payload["missing_asins"], ["B002BBBBBB"])

    @patch("keepa_cli.cli.fetch_product_report", side_effect=__import__("keepa_cli.client", fromlist=["KeepaAPIError"]).KeepaAPIError("boom"))
    def test_api_error_exits_with_code_2(self, _fetch):
        from keepa_cli.cli import main

        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = main(["get", "B001AAAAAA"])
        self.assertEqual(code, 2)
        self.assertIn("Keepa API エラー", err.getvalue())


class TestTokenCommand(unittest.TestCase):
    @patch("keepa_cli.cli.get_token_status", return_value={"tokensLeft": 300, "refillRate": 5, "refillIn": 12000})
    def test_token_json(self, _token):
        from keepa_cli.cli import main

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["token", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload, {"tokens_left": 300, "refill_rate": 5, "refill_in": 12000})

    @patch("keepa_cli.cli.get_token_status", return_value={"tokensLeft": 300, "refillRate": 5, "refillIn": 12000})
    def test_token_human(self, _token):
        from keepa_cli.cli import main

        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["token"])
        self.assertIn("トークン残: 300", buf.getvalue())


class TestFindCommand(unittest.TestCase):
    @patch("keepa_cli.cli.product_finder")
    def test_find_passes_selection_page_and_per_page(self, mock_finder):
        from keepa_cli.cli import main

        mock_finder.return_value = {"asins": ["B001AAAAAA"], "total_results": 5981,
                                    "tokens_left": 100, "refill_rate": 5}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["find", "--selection", '{"rootCategory": 2127212051}',
                         "--page", "2", "--per-page", "500"])
        self.assertEqual(code, 0)
        selection = mock_finder.call_args[0][0]
        self.assertEqual(selection, {"rootCategory": 2127212051, "perPage": 500})
        self.assertEqual(mock_finder.call_args[1], {"page": 2, "domain": 5})
        out = buf.getvalue()
        self.assertIn("該当件数: 5,981件", out)
        self.assertIn("B001AAAAAA", out)

    @patch("keepa_cli.cli.product_finder")
    def test_find_json(self, mock_finder):
        from keepa_cli.cli import main

        mock_finder.return_value = {"asins": ["B001AAAAAA"], "total_results": 10,
                                    "tokens_left": 90, "refill_rate": 5}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["find", "--selection", "{\"monthlySold_gte\": 100}", "--json"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["asins"], ["B001AAAAAA"])
        self.assertEqual(payload["total_results"], 10)

    def test_selection_must_be_json_object(self):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["find", "--selection", "[1, 2]"])


class TestCategoriesCommand(unittest.TestCase):
    @patch("keepa_cli.cli.fetch_categories")
    def test_categories_lists_names(self, mock_cats):
        from keepa_cli.cli import main

        mock_cats.return_value = {
            2127212051: {"name": "ホビー", "parent": 1, "children": [],
                         "product_count": 12345, "is_browse_node": True},
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["categories", "2127212051", "--parents"])
        self.assertEqual(code, 0)
        self.assertIn("ホビー", buf.getvalue())
        self.assertIn("12,345", buf.getvalue())
        self.assertEqual(mock_cats.call_args[0][0], [2127212051])
        self.assertTrue(mock_cats.call_args[1]["parents"])

    @patch("keepa_cli.cli.fetch_categories")
    def test_root_lists_category_zero(self, mock_cats):
        from keepa_cli.cli import main

        mock_cats.return_value = {}
        with redirect_stdout(io.StringIO()):
            main(["categories", "--root"])
        self.assertEqual(mock_cats.call_args[0][0], [0])

    @patch("keepa_cli.cli.fetch_categories")
    def test_no_ids_is_usage_error(self, mock_cats):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()):
            code = main(["categories"])
        self.assertEqual(code, 2)
        mock_cats.assert_not_called()


if __name__ == "__main__":
    unittest.main()
