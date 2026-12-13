"""Live tests for Keepa's data endpoints and read-only tracking operations.

Set KEEPA_LIVE_TESTS=1 and configure KEEPA_API_KEY (environment or .env).
Run: python -m unittest discover -s tests -p test_live_keepa.py -v
"""

import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from keepa_cli import client


ASIN = "B00M0QVG3W"
US = 1
ELECTRONICS = 172282
DIGITAL_CAMERAS = 502394
SELLER = "A2L77EE7U53NWQ"


@unittest.skipUnless(os.getenv("KEEPA_LIVE_TESTS") == "1", "Set KEEPA_LIVE_TESTS=1")
class LiveKeepaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Allow for both 50-token lists and the documented costs of the other queries.
        remaining = client.get_token_status()["tokensLeft"]
        if remaining < 160:
            raise unittest.SkipTest(f"Need 160 available tokens; found {remaining}")

    def test_token(self):
        self.assertGreaterEqual(client.get_token_status()["tokensLeft"], 0)

    def test_product(self):
        products = client.fetch_products([ASIN], domain=US)
        self.assertEqual([product["asin"] for product in products], [ASIN])

    def test_product_search(self):
        result = client.product_search("camera", domain=US, asins_only=True)
        self.assertTrue(result["asins"])

    def test_product_finder(self):
        result = client.product_finder({"rootCategory": ELECTRONICS}, domain=US)
        self.assertTrue(result["asins"])

    def test_deals(self):
        result = client.browsing_deals(
            {"priceTypes": [0], "includeCategories": [ELECTRONICS]},
            domain=US,
            use_post=True,
        )
        self.assertIsInstance(result["items"], list)

    def test_best_sellers(self):
        self.assertTrue(client.best_sellers(DIGITAL_CAMERAS, domain=US)["asins"])

    def test_category_lookup(self):
        self.assertIn(ELECTRONICS, client.fetch_categories([ELECTRONICS], domain=US))

    def test_category_search(self):
        self.assertTrue(client.category_search("camera", domain=US))

    def test_seller_info(self):
        self.assertIn(SELLER, client.seller_info(SELLER, domain=US)["sellers"])

    def test_seller_finder(self):
        self.assertTrue(client.seller_finder({"hasFBA": True}, domain=US)["seller_ids"])

    def test_top_sellers(self):
        self.assertTrue(client.most_rated_sellers(domain=US)["seller_ids"])

    def test_lightning_deal_for_asin(self):
        result = client.lightning_deals(ASIN, domain=US)
        self.assertIsInstance(result["items"], list)

    def test_graph_image(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "graph.png"
            client.graph_image(ASIN, path, domain=US)
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_tracking_list(self):
        self.assertIsInstance(client.tracking_list(per_page=1)["trackings"], list)

    def test_tracking_get(self):
        trackings = client.tracking_list(per_page=1)["trackings"]
        if not trackings:
            self.skipTest("No existing tracking in the default list")
        asin = trackings[0]["asin"]
        self.assertTrue(any(row["asin"] == asin for row in client.tracking_get(asin)["trackings"]))

    def test_tracking_list_names(self):
        self.assertIsInstance(client.tracking_list_names()["names"], list)

    def test_tracking_notifications(self):
        since = datetime.now(timezone.utc) - timedelta(hours=1)
        result = client.tracking_notifications(since=since.isoformat(), read_only=True)
        self.assertIsInstance(result["notifications"], list)
