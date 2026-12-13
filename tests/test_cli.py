"""keepa_cli.cli のユニットテスト。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from keepa_cli.client import ProductReport


def _fake_product(asin: str) -> dict:
    return {
        "asin": asin,
        "title": "テスト商品",
        "brand": None,
        "drops30": 0,
        "drops90": 0,
        "drops180": 0,
        "drops365": 0,
        "salesRank": None,
        "amazonPrice": None,
        "amazonSeller": False,
        "newPrice": None,
        "fbaPrice": None,
        "fbmPrice": None,
        "buyBoxPrice": None,
        "usedPrice": None,
        "countNew": 0,
        "countUsed": 0,
        "countReviews": 0,
        "rating": None,
        "avg30": None,
        "avg90": None,
        "avg180": None,
        "avg365": None,
        "listedSince": None,
    }


class TestGetCommand(unittest.TestCase):
    @patch("keepa_cli.cli.fetch_product_report")
    def test_get_prints_products_and_returns_zero(self, mock_fetch):
        from keepa_cli.cli import main

        mock_fetch.return_value = ProductReport([_fake_product("B001AAAAAA"), _fake_product("B002BBBBBB")], tokens_left=100)

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["get", "B001AAAAAA", "B002BBBBBB"])

        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("B001AAAAAA", out)
        self.assertIn("B002BBBBBB", out)
        self.assertIn("トークン残", out)
        mock_fetch.assert_called_once_with(
            ["B001AAAAAA", "B002BBBBBB"], stats=365, rating=False,
            domain=5, offers=None,
        )

    @patch("keepa_cli.cli.fetch_product_report")
    def test_get_json_output(self, mock_fetch):
        from keepa_cli.cli import main

        mock_fetch.return_value = ProductReport([_fake_product("B001AAAAAA")], tokens_left=42)

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["get", "B001AAAAAA", "--json"])

        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["tokens_left"], 42)
        self.assertEqual(payload["items"][0]["asin"], "B001AAAAAA")

    @patch("keepa_cli.cli.fetch_product_report")
    def test_default_subcommand_is_get(self, mock_fetch):
        """ASIN を直接渡したとき get として扱う。"""
        from keepa_cli.cli import main

        mock_fetch.return_value = ProductReport([_fake_product("B001AAAAAA")], tokens_left=100)

        with redirect_stdout(io.StringIO()):
            code = main(["B001AAAAAA", "--rating", "--stats", "90"])

        self.assertEqual(code, 0)
        mock_fetch.assert_called_once_with(
            ["B001AAAAAA"], stats=90, rating=True, domain=5, offers=None
        )

    def test_invalid_asin_rejected(self):
        from keepa_cli.cli import main

        with self.assertRaises(SystemExit) as cm:
            main(["get", "invalid"])
        self.assertNotEqual(cm.exception.code, 0)


class TestTokenCommand(unittest.TestCase):
    @patch("keepa_cli.cli.get_token_status")
    def test_token_prints_status(self, mock_token):
        from keepa_cli.cli import main

        mock_token.return_value = {"tokensLeft": 300, "refillRate": 5, "refillIn": 0}

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["token"])

        self.assertEqual(code, 0)
        self.assertIn("300", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
