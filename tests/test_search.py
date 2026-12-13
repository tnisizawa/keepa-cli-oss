"""Product Search（/search?type=product）と Category Search（type=category）のテスト"""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock


def _product(asin="B001AAAAAA", **overrides):
    product = {
        "asin": asin, "title": "テスト商品", "brand": "ブランド",
        "listedSince": 5925800, "lastUpdate": 7662540,
        "stats": {"current": [None, 1200, None, 5000, None, None, None, None,
                              None, None, None, 3, None, None, None, None,
                              45, 120, 1300]},
    }
    product.update(overrides)
    return product


def _body(**overrides):
    body = {"products": [_product()], "tokensLeft": 290, "refillRate": 5,
            "tokensConsumed": 10}
    body.update(overrides)
    return body


class _ClientCase(unittest.TestCase):
    def _run(self, fn, body=None, *args, **kwargs):
        from keepa_cli import client

        calls = []

        def fake_request(endpoint, params, **extra):
            if endpoint == "token":
                return {"tokensLeft": 300, "refillRate": 5}
            calls.append((endpoint, params, extra))
            return body if body is not None else _body()

        with mock.patch.object(client, "_api_request", side_effect=fake_request), \
                mock.patch.object(client, "_get_api_key", return_value="k"), \
                mock.patch.object(client, "_wait_for_tokens") as wait:
            result = fn(*args, **kwargs)
        return result, calls, wait


class TestProductSearch(_ClientCase):
    def test_sends_required_parameters(self):
        from keepa_cli import client

        _result, calls, _wait = self._run(client.product_search, None, "wireless mouse")
        endpoint, params, _extra = calls[0]
        self.assertEqual(endpoint, "search")
        self.assertEqual(params["type"], "product")
        self.assertEqual(params["term"], "wireless mouse")
        self.assertEqual(params["domain"], 5)
        self.assertEqual(params["stats"], 365)
        self.assertEqual(params["history"], "0")
        self.assertNotIn("asins-only", params)

    def test_asins_only_and_rating_flags(self):
        from keepa_cli import client

        body = {"asinList": ["B001AAAAAA"], "tokensLeft": 280, "refillRate": 5}
        _result, calls, _wait = self._run(
            client.product_search, body, "mouse", asins_only=True, rating=True,
        )
        params = calls[0][1]
        self.assertEqual(params["asins-only"], 1)
        self.assertEqual(params["rating"], 1)

    def test_returns_parsed_products_and_tokens(self):
        from keepa_cli import client

        result, _calls, wait = self._run(client.product_search, None, "mouse")
        self.assertEqual(result["products"][0]["asin"], "B001AAAAAA")
        # 日本は 1=1円
        self.assertEqual(result["products"][0]["newPrice"], 1200)
        self.assertEqual(result["products"][0]["rating"], 4.5)
        self.assertEqual(result["tokens_left"], 290)
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=10, budget=mock.ANY)

    def test_us_domain_divides_prices(self):
        from keepa_cli import client

        result, _calls, _wait = self._run(client.product_search, None, "mouse", domain=1)
        self.assertEqual(result["products"][0]["newPrice"], 12.0)

    def test_blank_term_is_rejected(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.product_search("   ")


class TestCategorySearch(_ClientCase):
    def test_sends_type_category_and_returns_int_keys(self):
        from keepa_cli import client

        body = {"categories": {"281052": {"name": "Digital Cameras", "parent": 502394,
                                          "children": None, "productCount": 148632,
                                          "isBrowseNode": True}},
                "tokensLeft": 299, "refillRate": 5}
        result, calls, wait = self._run(client.category_search, body, "camera")
        endpoint, params, _extra = calls[0]
        self.assertEqual(endpoint, "search")
        self.assertEqual(params["type"], "category")
        self.assertEqual(params["term"], "camera")
        self.assertEqual(result, {281052: {
            "name": "Digital Cameras", "parent": 502394, "children": [],
            "product_count": 148632, "is_browse_node": True,
        }})
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=1, budget=mock.ANY)

    def test_short_keyword_is_rejected(self):
        from keepa_cli import client

        with self.assertRaises(ValueError) as cm:
            client.category_search("tv stand")
        self.assertIn("3文字以上", str(cm.exception))

    def test_blank_term_is_rejected(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.category_search("")


class TestSearchCommands(unittest.TestCase):
    @mock.patch("keepa_cli.cli.product_search")
    def test_search_text_output(self, mock_search):
        from keepa_cli.cli import main

        mock_search.return_value = {
            "asins": ["B001AAAAAA"],
            "products": [{"asin": "B001AAAAAA", "title": "テスト商品", "newPrice": 1200,
                          "amazonPrice": None, "salesRank": 5000, "rating": 4.5,
                          "countReviews": 120}],
            "tokens_left": 290, "refill_rate": 5,
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["search", "マウス"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("B001AAAAAA", out)
        self.assertIn("¥1,200", out)
        self.assertIn("テスト商品", out)
        self.assertIn("トークン残: 290", out)

    @mock.patch("keepa_cli.cli.product_search")
    def test_search_json_and_asins_only(self, mock_search):
        from keepa_cli.cli import main

        mock_search.return_value = {"asins": ["B001AAAAAA", "B002BBBBBB"],
                                    "products": [], "tokens_left": 290, "refill_rate": 5}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["search", "マウス", "--asins-only", "--json"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["asins"], ["B001AAAAAA", "B002BBBBBB"])
        self.assertTrue(payload["asins_only"])
        self.assertEqual(mock_search.call_args[1]["asins_only"], True)

    @mock.patch("keepa_cli.cli.category_search")
    def test_search_categories_lists_names(self, mock_search):
        from keepa_cli.cli import main

        mock_search.return_value = {281052: {"name": "デジタルカメラ", "parent": 502394,
                                             "children": [], "product_count": 148632,
                                             "is_browse_node": True}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["search-categories", "camera"])
        self.assertEqual(code, 0)
        self.assertIn("281052", buf.getvalue())
        self.assertIn("デジタルカメラ", buf.getvalue())

    @mock.patch("keepa_cli.cli.category_search")
    def test_search_categories_empty_message(self, mock_search):
        from keepa_cli.cli import main

        mock_search.return_value = {}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["search-categories", "camera"])
        self.assertIn("該当なし", buf.getvalue())

    def test_short_keyword_exits_with_2(self):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()):
            code = main(["search-categories", "tv"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
