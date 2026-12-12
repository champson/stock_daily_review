"""The combined report must use a single, date-matched daily snapshot."""
import json
import unittest
from unittest.mock import Mock, call, patch

import pandas as pd

from review.a_stock_data import AStockData
from review.sources import build_report

DAY = "2026-12-09"
ANCHOR = "2026-12-04"


def packet(day):
    return pd.DataFrame([
        {"date": day, "market": "sh", "code": code, "name": code,
         "prev_close": 10, "close": 11 if day == DAY else 10, "volume": 100, "amount": 1100,
         "source": "tdx", "source_url": "https://www.tdx.com.cn/products/data/data/g4day/"
         + day.replace("-", "") + ".zip", "fetched_at": DAY + "T18:00:00+08:00"}
        for code in ("600001", "510300", "113001", "999999")])


class DailyPackageRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.adapter = AStockData({
            "indices": [{"symbol": "sh000001", "name": "上证指数", "package_symbol": "sh999999"}],
            "etfs": ["sh510300"]})
        self.adapter.calendar = Mock(side_effect=lambda day: {"date": day, "open": True})
        self.adapter.calendar_basis = Mock(return_value={
            "date": DAY, "anchors": {"week": ANCHOR, "year": None, "month": None}})
        self.adapter.options = Mock(return_value={"rows": []})
        self.adapter.futures = Mock(return_value={"rows": [
            {"symbol": "IF2612", "date": DAY, "close": 3000, "previous_settlement": 2990}]})
        self.pause = self.enterContext(patch("review.a_stock_data.sleep"))
        self.download = self.enterContext(patch("review.a_stock_data.api.tdx_daily_package"))
        self.history = self.enterContext(patch("review.a_stock_data.api.tencent_kline", return_value=packet(DAY).tail(1)))
        self.mapping = self.enterContext(patch("review.a_stock_data.cb_api.convertible_bonds",
            return_value=pd.DataFrame([{"code": "113001", "stock_code": "600001", "listing_date": "2025-04-01",
                                        "status": "listed", "source": "fixture", "source_url": "https://fixture.test/",
                                        "fetched_at": DAY + "T18:00:00+08:00"}])))
        self.events = self.enterContext(patch("review.period_data.official_events", return_value=(
            {"sh600001": [{"market": "sh", "code": "600001", "date": "2010-01-01", "category": 2}]},
            {"provider": "fixture"})))

    def test_recovered_packet_supplies_all_consumers_before_periods_are_computed(self):
        self.download.side_effect = [RuntimeError("503"), RuntimeError("503"), packet(DAY), packet(ANCHOR)]
        report = build_report({}, DAY, primary=self.adapter)
        sections = report["sections"]
        self.assertEqual(sections["indices"]["rows"][0]["amount"], 1100)
        self.assertEqual(sections["stocks"]["sample_size"], 1)
        self.assertEqual(sections["etfs"]["sample_size"], 1)
        self.assertEqual(report["market_data"]["convertibles"]["sample_size"], 1)
        prices = report["market_data"]["period_prices"]
        self.assertEqual(prices["stocks"]["period_coverage"]["week"], 1)
        self.assertEqual(prices["convertibles"]["period_coverage"]["week"], 1)
        self.assertFalse(any(err["dataset"] in ("stocks", "etfs") for err in report["errors"]))
        self.assertEqual(self.adapter.package(DAY)[0]["date"], DAY)  # SEPA reuses the same data
        self.assertEqual(self.download.call_args_list, [call(DAY)] * 3 + [call(ANCHOR)])
        self.assertEqual(self.pause.call_args_list, [call(1), call(2)])
        for source in (self.history, self.mapping, self.events, self.adapter.futures, self.adapter.options):
            source.assert_called_once()

    def test_failed_download_has_one_retry_budget_and_keeps_independent_sections(self):
        self.download.side_effect = RuntimeError("untrusted upstream text")
        report = build_report({}, DAY, primary=self.adapter)
        self.assertEqual(report["status"], "partial")
        for kind in ("indices", "futures"):
            self.assertEqual(report["sections"][kind]["sample_size"], 1)
        for kind in ("stocks", "etfs"):
            self.assertEqual(report["sections"][kind]["status"], "unavailable")
        self.assertNotIn("untrusted upstream text", json.dumps(report))
        self.assertEqual(self.download.call_args_list, [call(DAY)] * 3)
        self.events.assert_not_called()
        self.download.side_effect = [packet(DAY), packet(ANCHOR)]
        retry = build_report({}, DAY, primary=self.adapter)
        self.assertEqual(retry["sections"]["stocks"]["sample_size"], 1)

    def test_wrong_date_is_not_cached_or_used_even_for_index_amount(self):
        self.download.return_value = packet(ANCHOR)
        report = build_report({}, DAY, primary=self.adapter)
        self.assertIsNone(report["sections"]["indices"]["rows"][0]["amount"])
        self.assertEqual(report["sections"]["stocks"]["status"], "unavailable")
        self.assertNotIn(("package", DAY), self.adapter.cache)

    def test_denied_http_request_is_not_retried_by_any_dependent_module(self):
        cause = OSError("private details")
        cause.response = Mock(status_code=403)
        error = RuntimeError("upstream request failed")
        error.__cause__ = cause
        self.download.side_effect = error
        report = build_report({}, DAY, primary=self.adapter)
        self.assertIn("HTTP 403", report["sections"]["stocks"]["observations"][0])
        self.download.assert_called_once_with(DAY)
        self.pause.assert_not_called()

    def test_verified_closure_never_fetches_a_packet(self):
        self.adapter.calendar = Mock(return_value={"date": DAY, "open": False})
        self.assertTrue(build_report({}, DAY, primary=self.adapter)["skipped"])
        self.download.assert_not_called()
