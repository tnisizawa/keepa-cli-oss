"""stats.current の Price Type インデックス（FBA/FBM/Warehouse/BuyBox/評価）のテスト。

Keepa 公式仕様（Product Object の csv 配列の表）:
  7=NEW_FBM_SHIPPING, 9=WAREHOUSE, 10=NEW_FBA, 16=RATING(0-50), 17=COUNT_REVIEWS,
  18=BUY_BOX_SHIPPING
https://keepa.com/api-docs/product-object.html
"""
import unittest


def _product(current):
    return {
        "asin": "B001AAAAAA",
        "title": "テスト",
        "stats": {"current": current},
        "listedSince": 2705011,
        "lastUpdate": 7664520,
    }


class TestPriceTypeIndices(unittest.TestCase):
    def _parse(self, current, **kwargs):
        from keepa_cli.client import _parse_product

        return _parse_product(_product(current), **kwargs)

    def test_each_price_type_reads_its_own_index(self):
        current = [-1] * 19
        current[0] = 1000   # AMAZON
        current[1] = 1100   # NEW
        current[2] = 900    # USED
        current[7] = 1300   # NEW_FBM_SHIPPING
        current[9] = 1250   # WAREHOUSE
        current[10] = 1200  # NEW_FBA
        current[18] = 1400  # BUY_BOX_SHIPPING

        r = self._parse(current)
        self.assertEqual(r["amazonPrice"], 1000)
        self.assertEqual(r["newPrice"], 1100)
        self.assertEqual(r["usedPrice"], 900)
        self.assertEqual(r["fbmPrice"], 1300)
        self.assertEqual(r["warehousePrice"], 1250)
        self.assertEqual(r["fbaPrice"], 1200)
        self.assertEqual(r["buyBoxPrice"], 1400)

    def test_rating_is_tenths_of_a_star(self):
        current = [-1] * 19
        current[16] = 45  # RATING
        current[17] = 1234  # COUNT_REVIEWS

        r = self._parse(current)
        self.assertEqual(r["rating"], 4.5)
        self.assertEqual(r["countReviews"], 1234)

    def test_buy_box_index_is_not_rating(self):
        """以前は 16 を BuyBox、18 を評価として読んでいた（値が入れ替わる不具合）"""
        current = [-1] * 19
        current[16] = 48
        current[18] = 2222

        r = self._parse(current)
        self.assertEqual(r["rating"], 4.8)
        self.assertEqual(r["buyBoxPrice"], 2222)

    def test_missing_indices_are_none(self):
        r = self._parse([-1] * 4)  # 配列が短い
        self.assertIsNone(r["fbaPrice"])
        self.assertIsNone(r["buyBoxPrice"])
        self.assertIsNone(r["rating"])

    def test_non_jpy_domain_divides_by_100(self):
        current = [-1] * 19
        current[0] = 1999
        current[18] = 2550

        r = self._parse(current, divisor=100)
        self.assertEqual(r["amazonPrice"], 19.99)
        self.assertEqual(r["buyBoxPrice"], 25.5)

    def test_avg_arrays_use_same_indices(self):
        product = _product([-1] * 19)
        avg = [-1] * 19
        avg[0] = 1000
        avg[1] = 1100
        avg[18] = 1400
        product["stats"]["avg30"] = avg

        from keepa_cli.client import _parse_product

        r = _parse_product(product)
        self.assertEqual(r["avg30"], {"amazon": 1000, "new": 1100, "buyBox": 1400})


if __name__ == "__main__":
    unittest.main()
