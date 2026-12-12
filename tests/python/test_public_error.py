"""Do not publish exception text supplied by network or filesystem libraries."""
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from review.a_stock_data import AStockData
from review.period_data import official_events
from review.public_error import MarketDataError, public_error
from review.sources import build_report


class PublicErrorTests(unittest.TestCase):
    def test_report_never_exports_provider_payloads_or_paths(self):
        primary = Mock()
        primary.calendar.return_value = {"date": "2026-12-11", "open": True}
        primary.collect.side_effect = FileNotFoundError(2, "not found", "/private/work/secret.json")
        report = build_report({}, "2026-12-11", primary=primary)
        text = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("/private", text)
        self.assertIn("FileNotFoundError", text)
        self.assertIn("通达信备选尚未配置", text)

    def test_optional_module_and_cached_event_failures_stay_safe(self):
        adapter = AStockData({})
        exc = RuntimeError("source failed https://example.org/?token=private-payload")
        with patch.object(adapter, "convertibles", side_effect=exc), \
                patch.object(adapter, "calendar_basis", side_effect=exc), \
                patch.object(adapter, "period_prices", side_effect=exc):
            result = adapter.market_data("2026-12-11")
        self.assertNotIn("private-payload", json.dumps(result))
        with patch("review.period_data.urllib.request.urlopen", side_effect=exc):
            for _ in range(2):
                with self.assertRaises(ValueError) as failure:
                    official_events(adapter)
                self.assertNotIn("private-payload", str(failure.exception))

    def test_http_failures_expose_status_only_and_preserve_controlled_validation(self):
        error = HTTPError("https://example.org/?token=private", 503, "private", {}, None)
        self.assertEqual(public_error(error), "HTTP 503")
        self.assertEqual(public_error(RuntimeError("指数历史 HTTP 404（请求2次） /private")), "HTTP 404")
        self.assertEqual(public_error(ValueError("上游返回原始内容")), "ValueError")
        self.assertEqual(public_error(MarketDataError("收盘价不一致")), "收盘价不一致")
