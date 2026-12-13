"""Tracking API（/tracking）のテスト。Keepa は叩かない"""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from unittest import mock

OFFSET = 21_564_000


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


def _tracking_body():
    return {
        "trackings": [{
            "asin": "B00M0QVG3W", "createDate": 7663520, "isActive": True,
            "ttl": 0, "expireNotify": False, "mainDomainId": 3,
            "updateInterval": 1, "metaData": "customer-42",
            "trackingListName": None,
            "thresholdValues": [{"thresholdValueCSV": [7663520, 4999], "domain": 3,
                                 "csvType": 0, "isDrop": True}],
            "notifyIf": [{"domain": 3, "csvType": 0, "notifyIfType": 1}],
            "notificationType": [False, False, False, False, False, True, False],
            "notificationCSV": None, "individualNotificationInterval": -1,
        }],
        "tokensLeft": 4994, "refillRate": 5, "tokensConsumed": 1,
        "tokenFlowReduction": 30.6,
    }


class TestTrackingAdd(unittest.TestCase):
    def _run(self, trackings, **kwargs):
        return _client_case_run(__import__("keepa_cli.client", fromlist=["x"]).tracking_add,
                                _tracking_body(), trackings, **kwargs)

    def test_posts_array_with_defaults(self):
        result, calls, wait = self._run({"asin": "b00m0qvg3w"})
        endpoint, params, extra = calls[0]
        self.assertEqual(endpoint, "tracking")
        self.assertEqual(params["type"], "add")
        body = extra["post_body"]
        self.assertIsInstance(body, list)
        self.assertEqual(body[0]["asin"], "B00M0QVG3W")
        self.assertEqual(body[0]["mainDomainId"], 5)  # 既定のロケール
        self.assertEqual(body[0]["notificationType"],
                         [False, False, False, False, False, True, False])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["trackings"][0]["asin"], "B00M0QVG3W")
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=1, budget=mock.ANY)

    def test_batch_add_counts_tokens(self):
        _result, calls, wait = self._run([{"asin": "B00M0QVG3W"}, {"asin": "B002BBBBBB"}])
        self.assertEqual(len(calls[0][2]["post_body"]), 2)
        wait.assert_called_once_with({"tokensLeft": 300, "refillRate": 5, "refillIn": 0}, needed=2, budget=mock.ANY)

    def test_list_name_is_passed(self):
        _result, calls, _wait = self._run({"asin": "B00M0QVG3W"}, list_name="watch")
        self.assertEqual(calls[0][1]["list"], "watch")

    def test_partial_batch_error_is_returned(self):
        """バッチの一部失敗は error に失敗 ASIN が入る（公式仕様）。成功分は残す"""
        body = _tracking_body()
        body["error"] = {"message": "B002BBBBBB"}
        result, _calls, _wait = _client_case_run(
            __import__("keepa_cli.client", fromlist=["x"]).tracking_add, body,
            [{"asin": "B00M0QVG3W"}, {"asin": "B002BBBBBB"}],
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["requested_count"], 2)
        self.assertIn("B002BBBBBB", result["error"])

    def test_invalid_asin_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "SHORT"})

    def test_update_interval_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W", "updateInterval": 25})

    def test_notification_type_length_is_checked(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W", "notificationType": [True]})

    def test_threshold_requires_value_and_csv_type(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W", "thresholdValues": [{"domain": 5}]})

    def test_notify_if_type_is_checked(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W",
                       "notifyIf": [{"domain": 5, "csvType": 0, "notifyIfType": 5}]})

    def test_invalid_domain_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W", "mainDomainId": 7})

    def test_main_domain_zero_is_not_replaced_silently(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W", "mainDomainId": 0})

    def test_long_meta_data_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W", "metaData": "x" * 501})

    def test_threshold_requires_domain_and_is_drop(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W",
                       "thresholdValues": [{"thresholdValue": 100, "csvType": 0}]})

    def test_long_list_name_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run({"asin": "B00M0QVG3W"}, list_name="x" * 65)

    def test_empty_batch_is_rejected(self):
        with self.assertRaises(ValueError):
            self._run([])


class TestTrackingOperations(unittest.TestCase):
    def test_remove_sends_asin(self):
        from keepa_cli import client

        body = {"tokensLeft": 4994, "refillRate": 5, "tokenFlowReduction": 30.6}
        result, calls, _wait = _client_case_run(client.tracking_remove, body, "b00m0qvg3w")
        self.assertEqual(calls[0][1]["type"], "remove")
        self.assertEqual(calls[0][1]["asin"], "B00M0QVG3W")
        self.assertEqual(result["asin"], "B00M0QVG3W")

    def test_remove_all(self):
        from keepa_cli import client

        _result, calls, _wait = _client_case_run(
            client.tracking_remove_all, {"tokensLeft": 4994, "refillRate": 5},
        )
        self.assertEqual(calls[0][1]["type"], "removeAll")
        self.assertNotIn("asin", calls[0][1])

    def test_get_returns_parsed_tracking(self):
        from keepa_cli import client

        result, calls, _wait = _client_case_run(
            client.tracking_get, _tracking_body(), "B00M0QVG3W",
        )
        self.assertEqual(calls[0][1]["type"], "get")
        tracking = result["trackings"][0]
        self.assertEqual(tracking["update_interval"], 1)
        self.assertEqual(tracking["meta_data"], "customer-42")
        self.assertTrue(tracking["create_date"].startswith("2025-07-"))

    def test_list_asins_only(self):
        from keepa_cli import client

        body = {"asinList": ["B00M0QVG3W", "B0F3GWXLTS"], "tokensLeft": 4998,
                "refillRate": 5}
        result, calls, _wait = _client_case_run(client.tracking_list, body, asins_only=True)
        self.assertEqual(calls[0][1]["asins-only"], 1)
        self.assertEqual(result["asins"], ["B00M0QVG3W", "B0F3GWXLTS"])
        self.assertIsNone(result["trackings"])

    def test_list_with_paging(self):
        from keepa_cli import client

        _result, calls, _wait = _client_case_run(
            client.tracking_list, _tracking_body(), page=1, per_page=100,
        )
        self.assertEqual(calls[0][1]["page"], 1)
        self.assertEqual(calls[0][1]["perPage"], 100)

    def test_list_per_page_limit_is_checked(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.tracking_list(per_page=200000)

    def test_notifications_convert_iso_to_keepa_minutes(self):
        from keepa_cli import client

        body = {"notifications": [{"asin": "B00M0QVG3W", "title": "t", "domainId": 3,
                                   "csvType": 0, "trackingNotificationCause": 1,
                                   "createDate": 7663480}],
                "tokensLeft": 4998, "refillRate": 5}
        result, calls, _wait = _client_case_run(
            client.tracking_notifications, body, since="2026-12-01",
        )
        expected = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() // 60) - OFFSET
        self.assertEqual(calls[0][1]["since"], expected)
        self.assertEqual(calls[0][1]["revise"], 0)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["notifications"][0]["asin"], "B00M0QVG3W")

    def test_notifications_flags(self):
        from keepa_cli import client

        _result, calls, _wait = _client_case_run(
            client.tracking_notifications, {"notifications": [], "tokensLeft": 1},
            since=7662080, revise=True, all_=True, read_only=True,
        )
        params = calls[0][1]
        self.assertEqual(params["since"], 7662080)
        self.assertEqual(params["revise"], 1)
        self.assertEqual(params["all"], 1)
        self.assertEqual(params["readOnly"], 1)

    def test_notifications_require_since(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.tracking_notifications(since="")

    def test_list_names(self):
        from keepa_cli import client

        _result, calls, _wait = _client_case_run(
            client.tracking_list_names,
            {"trackingListNames": ["user123"], "tokensLeft": 4998},
        )
        self.assertEqual(calls[0][1]["type"], "listNames")
        self.assertEqual(_result["names"], ["user123"])

    def test_webhook_requires_http_url(self):
        from keepa_cli import client

        with self.assertRaises(ValueError):
            client.tracking_set_webhook("ftp://example.com/hook")

    def test_webhook_sends_url(self):
        from keepa_cli import client

        _result, calls, _wait = _client_case_run(
            client.tracking_set_webhook, {"tokensLeft": 4998},
            "https://example.com/keepa/notify",
        )
        self.assertEqual(calls[0][1]["type"], "webhook")
        self.assertEqual(calls[0][1]["url"], "https://example.com/keepa/notify")


class TestTrackingCommand(unittest.TestCase):
    @mock.patch("keepa_cli.cli.tracking_add")
    def test_add_builds_threshold_from_price(self, mock_add):
        from keepa_cli.cli import main

        mock_add.return_value = {"trackings": [], "count": 1, "tokens_left": 4994,
                                 "tokens_consumed": 1}
        with redirect_stdout(io.StringIO()):
            code = main(["tracking", "add", "B00M0QVG3W", "--price", "4999",
                         "--meta", "customer-42", "--ttl", "24"])
        self.assertEqual(code, 0)
        trackings = mock_add.call_args[0][0]
        self.assertEqual(trackings[0]["asin"], "B00M0QVG3W")
        self.assertEqual(trackings[0]["thresholdValues"], [{
            "thresholdValue": 4999, "domain": 5, "csvType": 0, "isDrop": True,
        }])
        self.assertEqual(trackings[0]["metaData"], "customer-42")
        self.assertEqual(trackings[0]["ttl"], 24)

    @mock.patch("keepa_cli.cli.tracking_add")
    def test_add_partial_failure_exits_with_one(self, mock_add):
        from keepa_cli.cli import main

        mock_add.return_value = {"trackings": [{"asin": "B00M0QVG3W"}], "count": 1,
                                 "requested_count": 2, "tokens_left": 4994,
                                 "tokens_consumed": 1, "error": "B002BBBBBB"}
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["tracking", "add", "B00M0QVG3W", "B002BBBBBB"])
        self.assertEqual(code, 1)
        self.assertIn("B002BBBBBB", err.getvalue())

    @mock.patch("keepa_cli.cli.tracking_add")
    def test_add_accepts_tracking_json(self, mock_add):
        from keepa_cli.cli import main

        mock_add.return_value = {"trackings": [], "count": 1, "tokens_left": 4994}
        with redirect_stdout(io.StringIO()):
            main(["tracking", "add", "--tracking-json",
                  '{"asin": "B00M0QVG3W", "mainDomainId": 3}'])
        self.assertEqual(mock_add.call_args[0][0]["mainDomainId"], 3)

    def test_add_without_asin_is_usage_error(self):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()):
            code = main(["tracking", "add"])
        self.assertEqual(code, 2)

    @mock.patch("keepa_cli.cli.tracking_remove_all")
    def test_remove_all_requires_yes(self, mock_remove):
        from keepa_cli.cli import main

        with redirect_stderr(io.StringIO()):
            code = main(["tracking", "remove-all"])
        self.assertEqual(code, 2)
        mock_remove.assert_not_called()

    @mock.patch("keepa_cli.cli.tracking_remove_all")
    def test_remove_all_with_yes(self, mock_remove):
        from keepa_cli.cli import main

        mock_remove.return_value = {"tokens_left": 4994}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["tracking", "remove-all", "--yes"])
        self.assertEqual(code, 0)
        self.assertIn("削除しました", buf.getvalue())

    @mock.patch("keepa_cli.cli.tracking_list")
    def test_list_asins_only(self, mock_list):
        from keepa_cli.cli import main

        mock_list.return_value = {"asins": ["B00M0QVG3W"], "count": 1,
                                  "trackings": None, "tokens_left": 4998}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["tracking", "list", "--asins-only"])
        self.assertEqual(code, 0)
        self.assertIn("B00M0QVG3W", buf.getvalue())

    @mock.patch("keepa_cli.cli.tracking_notifications")
    def test_notifications_output(self, mock_notifications):
        from keepa_cli.cli import main

        mock_notifications.return_value = {
            "notifications": [{"asin": "B00M0QVG3W", "title": "Canon", "csv_type": 0,
                               "cause": 1, "create_date": "2025-07-27T00:00:00+00:00"}],
            "count": 1, "since_keepa_minutes": 1, "tokens_left": 4998,
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["tracking", "notifications", "--since", "2026-12-01"])
        self.assertEqual(code, 0)
        self.assertIn("B00M0QVG3W", buf.getvalue())

    @mock.patch("keepa_cli.cli.tracking_get")
    def test_get_json(self, mock_get):
        from keepa_cli.cli import main

        mock_get.return_value = {"trackings": [], "tokens_left": 4998}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["tracking", "get", "B00M0QVG3W", "--json"])
        self.assertEqual(json.loads(buf.getvalue())["tokens_left"], 4998)

    @mock.patch("keepa_cli.cli.tracking_remove")
    def test_remove_output(self, mock_remove):
        from keepa_cli.cli import main

        mock_remove.return_value = {"asin": "B00M0QVG3W", "tokens_left": 4994}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["tracking", "remove", "B00M0QVG3W"])
        self.assertEqual(code, 0)
        self.assertIn("削除しました: B00M0QVG3W", buf.getvalue())

    @mock.patch("keepa_cli.cli.tracking_list_names")
    def test_lists_output(self, mock_names):
        from keepa_cli.cli import main

        mock_names.return_value = {"names": ["watch"], "count": 1, "tokens_left": 4998}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["tracking", "lists"])
        self.assertIn("watch", buf.getvalue())

    @mock.patch("keepa_cli.cli.tracking_set_webhook")
    def test_webhook_output(self, mock_webhook):
        from keepa_cli.cli import main

        mock_webhook.return_value = {"url": "https://example.com/hook", "tokens_left": 4998}
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["tracking", "webhook", "https://example.com/hook"])
        self.assertIn("webhook を設定しました", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
