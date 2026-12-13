"""カテゴリ情報（/category）のテスト。Keepa は叩かない"""
import unittest
from unittest import mock


def _body(ids):
    return {
        "categories": {
            str(i): {"name": f"c{i}", "parent": 1, "children": None,
                     "productCount": 5, "isBrowseNode": True}
            for i in ids
        },
        "tokensLeft": 100, "refillRate": 5,
    }


class TestFetchCategories(unittest.TestCase):
    def _run(self, ids):
        from keepa_cli import client

        calls = []

        def fake_request(endpoint, params, **kwargs):
            if endpoint == "token":
                return {"tokensLeft": 100, "refillRate": 5}
            calls.append((endpoint, params, kwargs))
            return _body(params["category"].split(","))

        with mock.patch.object(client, "_api_request", side_effect=fake_request), \
                mock.patch.object(client, "_get_api_key", return_value="k"), \
                mock.patch.object(client, "_wait_for_tokens") as wait:
            result = client.fetch_categories(ids)
        return result, calls, wait

    def test_normalizes_fields_with_int_keys(self):
        result, calls, _wait = self._run([2127212051])
        self.assertEqual(result, {2127212051: {
            "name": "c2127212051", "parent": 1, "children": [],
            "product_count": 5, "is_browse_node": True,
        }})
        endpoint, params, kwargs = calls[0]
        self.assertEqual(endpoint, "category")
        self.assertEqual(params["domain"], 5)
        # カンマを %2C にすると 405 になる
        self.assertEqual(kwargs["safe"], ",")

    def test_batches_by_ten_and_dedupes(self):
        ids = list(range(1, 13)) + [1, 2]
        result, calls, wait = self._run(ids)
        self.assertEqual([len(c[1]["category"].split(",")) for c in calls], [10, 2])
        self.assertEqual(len(result), 12)
        # 先頭の残量確認（1トークン）と、バッチ間の待ち（1トークン）
        self.assertEqual([c.kwargs.get("needed") for c in wait.call_args_list], [1, 1])

    def test_sends_parents_zero_by_default(self):
        _result, calls, _wait = self._run([1])
        self.assertEqual(calls[0][1]["parents"], "0")

    def test_parents_flag_sends_param_and_merges_ancestors(self):
        """`parents` は API の必須パラメータ。1 なら祖先カテゴリも同じ dict にマージする"""
        from keepa_cli import client

        calls = []

        def fake_request(endpoint, params, **kwargs):
            if endpoint == "token":
                return {"tokensLeft": 100, "refillRate": 5}
            calls.append((endpoint, params, kwargs))
            return {
                "categories": {"281052": {"name": "Digital Cameras", "parent": 502394,
                                          "children": None, "productCount": 10,
                                          "isBrowseNode": True}},
                "categoryParents": {"502394": {"name": "Camera & Photo", "parent": 0,
                                              "children": [], "productCount": 20,
                                              "isBrowseNode": True}},
                "tokensLeft": 100, "refillRate": 5,
            }

        with mock.patch.object(client, "_api_request", side_effect=fake_request), \
                mock.patch.object(client, "_get_api_key", return_value="k"), \
                mock.patch.object(client, "_wait_for_tokens"):
            result = client.fetch_categories([281052], parents=True)

        self.assertEqual(calls[0][1]["parents"], "1")
        self.assertEqual(result[281052]["name"], "Digital Cameras")
        self.assertEqual(result[502394]["name"], "Camera & Photo")

    def test_direct_category_is_not_overwritten_by_parent_entry(self):
        """categoryParents の要約で、直接取得した情報を上書きしない"""
        from keepa_cli import client

        def fake_request(endpoint, params, **kwargs):
            if endpoint == "token":
                return {"tokensLeft": 100, "refillRate": 5}
            return {
                "categories": {"1": {"name": "full", "parent": 0, "children": [2],
                                     "productCount": 99, "isBrowseNode": True}},
                "categoryParents": {"1": {"name": "abridged"}},
                "tokensLeft": 100, "refillRate": 5,
            }

        with mock.patch.object(client, "_api_request", side_effect=fake_request), \
                mock.patch.object(client, "_get_api_key", return_value="k"), \
                mock.patch.object(client, "_wait_for_tokens"):
            result = client.fetch_categories([1], parents=True)
        self.assertEqual(result[1]["name"], "full")
        self.assertEqual(result[1]["product_count"], 99)

    def test_safe_keeps_commas_in_query(self):
        from keepa_cli import client

        opened = []

        class _Resp:
            headers = {}

            def read(self):
                return b"{}"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout):
            opened.append(req.full_url)
            return _Resp()

        with mock.patch.object(client.urllib.request, "urlopen", side_effect=fake_urlopen):
            client._api_request("category", {"category": "1,2"}, safe=",")
            client._api_request("category", {"category": "1,2"})
        self.assertIn("category=1,2", opened[0])
        self.assertIn("category=1%2C2", opened[1])


if __name__ == "__main__":
    unittest.main()
