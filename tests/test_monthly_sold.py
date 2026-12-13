"""月間販売数（monthlySold）の取得と、新品出品者1人あたりの目安のテスト"""
import io
import unittest
from contextlib import redirect_stdout


def _product(monthly_sold, count_new):
    """Keepa の product オブジェクトの最小形（stats.current[11] が新品出品者数）"""
    current = [-1] * 20
    current[11] = count_new
    product = {"asin": "B001AAAAAA", "title": "テスト", "stats": {"current": current}}
    if monthly_sold is not None:
        product["monthlySold"] = monthly_sold
    return product


class TestParseMonthlySold(unittest.TestCase):
    def test_monthly_sold_is_read_from_product(self):
        from keepa_cli.client import _parse_product

        r = _parse_product(_product(400, 58))
        self.assertEqual(r["monthlySold"], 400)

    def test_sold_per_new_seller(self):
        from keepa_cli.client import _parse_product

        r = _parse_product(_product(400, 58))
        self.assertEqual(r["soldPerNewSeller"], 6.9)

    def test_missing_monthly_sold_is_none(self):
        """50点未満の商品は Keepa が値を持たない。0 や推測値にしない"""
        from keepa_cli.client import _parse_product

        r = _parse_product(_product(None, 44))
        self.assertIsNone(r["monthlySold"])
        self.assertIsNone(r["soldPerNewSeller"])

    def test_negative_monthly_sold_is_none(self):
        from keepa_cli.client import _parse_product

        r = _parse_product(_product(-1, 44))
        self.assertIsNone(r["monthlySold"])

    def test_zero_monthly_sold_is_none(self):
        """Keepa は「値なし」を 0 で返すことがある。0点と読ませない"""
        from keepa_cli.client import _parse_product

        r = _parse_product(_product(0, 44))
        self.assertIsNone(r["monthlySold"])
        self.assertIsNone(r["soldPerNewSeller"])

    def test_no_new_seller_gives_none_per_seller(self):
        """新品出品者が0人・不明のときは割れない"""
        from keepa_cli.client import _parse_product

        self.assertIsNone(_parse_product(_product(400, 0))["soldPerNewSeller"])
        self.assertIsNone(_parse_product(_product(400, -1))["soldPerNewSeller"])


class TestPrintMonthlySold(unittest.TestCase):
    def _print(self, product):
        from keepa_cli.client import _parse_product
        from keepa_cli.cli import _print_product

        buf = io.StringIO()
        with redirect_stdout(buf):
            _print_product(_parse_product(product))
        return buf.getvalue()

    def test_prints_monthly_sold_and_per_seller(self):
        out = self._print(_product(400, 58))
        self.assertIn("月間販売数: 400以上", out)
        self.assertIn("6.9", out)

    def test_prints_none_for_missing(self):
        out = self._print(_product(None, 44))
        self.assertIn("月間販売数: なし", out)


if __name__ == "__main__":
    unittest.main()
