import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from review.daily import with_sepa
from review.sepa.site_report import export_report

DAY = "2026-11-18"


class CombinedDailyTests(unittest.TestCase):
    def test_market_and_sepa_share_successful_packets_and_events_without_second_download(self):
        from review.a_stock_data import AStockData
        from review.period_data import official_events
        primary = AStockData({})
        events = [{"market": "sh", "code": "600001", "date": DAY}]
        with patch("review.a_stock_data.api.tdx_daily_package", return_value=[{"date": DAY}]) as packages, \
                patch("review.a_stock_data.records", side_effect=lambda x: x), \
                patch("review.period_data.urllib.request.urlopen") as download, \
                patch("review.tdx_adjustments.decode_gbbq_zip", return_value=events), \
                patch("review.sepa.calendar_mcp.configured_calendar_client", return_value=None):
            download.return_value.__enter__.return_value.read.return_value = b"verified fixture"
            download.return_value.__enter__.return_value.headers.get.return_value = None
            packet = primary.package(DAY)
            bundle = official_events(primary)
            def sepa(day, root, **kwargs):
                adapter = kwargs["calendar_factory"](None)
                self.assertIs(adapter.package(day), packet)
                self.assertIs(official_events(adapter), bundle)
                return {"status": "failed", "stage": "analysis"}
            with_sepa({"date": DAY, "status": "partial"}, "/unused", primary=primary, sepa_runner=sepa)
            packages.assert_called_once_with(DAY)
            download.assert_called_once()

    def test_joint_entrypoint_passes_the_same_primary_to_market_and_sepa(self):
        from review.daily import main
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary);config = root / "config.json"
            config.write_text(json.dumps({"primary": {}}))
            base = {"date": DAY, "status": "partial"}
            with patch("review.daily.build_report", return_value=base) as market, \
                    patch("review.daily.with_sepa", return_value=base) as sepa:
                self.assertEqual(main(["--date", DAY, "--config", str(config), "--output", str(root / "report.json")]), 0)
                self.assertIs(market.call_args.kwargs["primary"], sepa.call_args.kwargs["primary"])

    def test_sepa_delay_keeps_market_data_without_exposing_provider_errors(self):
        base = {"date": DAY, "status": "complete", "sections": {"indices": {"rows": ["existing"]}}}
        before = copy.deepcopy(base)
        loader = Mock(return_value={"status": "failed", "error": "raw-provider-secret"})
        result = with_sepa(base, "/unused", sepa_runner=loader)
        self.assertEqual(base, before)
        self.assertEqual(result["sections"], base["sections"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["sepa"]["date"], DAY)
        self.assertIsNone(result["sepa"]["candidate_count"])
        self.assertNotIn("raw-provider-secret", json.dumps(result))

    def test_verified_closed_day_does_not_call_candidate_source(self):
        loader = Mock(side_effect=AssertionError("must not run"))
        base = {"date": DAY, "skipped": True}
        self.assertEqual(with_sepa(base, "/unused", sepa_runner=loader), base)
        loader.assert_not_called()

    def test_candidate_failure_shows_safe_cause_without_provider_details(self):
        base = {"date": DAY, "status": "complete", "sections": {"stocks": {"sample_size": 10}}}
        for code, expected in (("missing_credentials", "运行环境未配置大虾皮访问凭据"),
                               ("snapshot_date_mismatch", "数据日期与报告日不一致"),
                               ("rate_limited", "接口限流"),
                               ("private-provider-secret", "候选数据校验未完成")):
            with self.subTest(code=code):
                failed = {"status": "failed", "stage": "candidates", "error_code": code,
                          "error": "raw-provider-secret", "output_dir": "/private/archive"}
                result = with_sepa(base, "/unused", sepa_runner=lambda *a, **kw: failed)
                text = json.dumps(result, ensure_ascii=False)
                self.assertIn(expected, text)
                for private in ("raw-provider-secret", "private-provider-secret", "/private/archive"):
                    self.assertNotIn(private, text)
                self.assertEqual(result["sections"], base["sections"])
                self.assertIsNone(result["sepa"]["candidate_count"])
                self.assertEqual(result["status"], "partial")

    def test_existing_success_is_reused_but_wrong_day_cannot_enter_report(self):
        base = {"date": DAY, "status": "complete"}
        loader = Mock(return_value={"status": "already_completed", "output_dir": "/archive"})
        with patch("review.daily.export_report", return_value={"date": DAY, "status": "available"}):
            self.assertEqual(with_sepa(base, "/unused", sepa_runner=loader)["sepa"]["status"], "available")
        with patch("review.daily.export_report", return_value={"date": "2026-11-17", "status": "available"}):
            self.assertEqual(with_sepa(base, "/unused", sepa_runner=loader)["sepa"]["status"], "unavailable")

    def test_export_diagnostics_stay_private_and_preserve_valid_market(self):
        base = {"date": DAY, "status": "complete", "sections": {"stocks": {"sample_size": 10}}}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / DAY
            archive.mkdir()
            loader = Mock(return_value={"status": "completed", "output_dir": str(archive)})
            with patch("review.daily.export_report", side_effect=ValueError("private export details")):
                result = with_sepa(base, root, sepa_runner=loader)
            self.assertEqual(result["sections"], base["sections"])
            self.assertEqual(result["sepa"]["status"], "unavailable")
            self.assertIn("网页导出", result["sepa"]["observations"][0])
            self.assertNotIn("private export details", json.dumps(result))
            self.assertEqual(list(archive.iterdir()), [])
            [diagnostic] = (root / ".attempts" / DAY).glob("*/run.json")
            record = json.loads(diagnostic.read_text())
            self.assertEqual(record["stage"], "site_export")
            self.assertEqual(record["error"], "private export details")
            self.assertEqual(diagnostic.stat().st_mode & 0o777, 0o600)

    def test_site_export_normalizes_volume_and_excludes_private_source_and_events(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / DAY
            root.mkdir()
            quote = {"volume_unit": "lots", "bars": [{"date": DAY, "open": 10, "close": 11,
                      "high": 12, "low": 9, "volume": 123}]}
            raw = json.dumps(quote).encode()
            (root / "quote.json").write_bytes(raw)
            run = {"date": DAY, "status": "completed", "finished_at": DAY + "T18:00:00+08:00",
                   "candidate_source": {"data_date": DAY, "fetched_at": DAY + "T17:30:00+08:00", "raw": "private"}}
            (root / "run.json").write_text(json.dumps(run))
            report = {"date": DAY, "status": "available", "market_rs": {"date": DAY, "status": "available"},
                      "groups": {key: ["sz002100"] if key == "C" else [] for key in ("A","B","C","D","insufficient","unavailable")},
                      "rows": [{"symbol": "sz002100", "candidate": {"name": "fixture", "private": "no-export"},
                                "category": "C", "close": 11, "trend": {}, "vcp": {"state": "building", "events": ["private-replay"]},
                                "quote": {"source": "tencent", "adjustment": "qfq", "volume_unit": "shares",
                                          "raw_capture_path": "quote.json", "raw_capture_sha256": hashlib.sha256(raw).hexdigest()}}]}
            with patch("review.sepa.site_report.read_private_archive", return_value=report):
                result = export_report(root)
                self.assertEqual(result["rows"][0]["bars"][0][5], 12300)
                self.assertEqual(result["rows"][0]["bars"][0][6:], [None, None, None])
                for value in ("private", "raw_capture", "quote.json", "events", temporary):
                    self.assertNotIn(value, json.dumps(result))
                run["candidate_source"]["retrieval_method"] = "dated_sql_vcp"
                (root / "run.json").write_text(json.dumps(run))
                recovered = export_report(root)
                self.assertEqual(recovered["candidate_source"]["retrieval_method"], "dated_sql_vcp")
                self.assertIn("历史补跑", recovered["observations"][0])
                self.assertIn("共返回 1 条", recovered["observations"][0])
                self.assertFalse(recovered["candidate_source"]["historical_membership_verified"])
                self.assertNotIn("private", json.dumps(recovered))
                (root / "quote.json").write_text("{}")
                with self.assertRaisesRegex(ValueError, "哈希"):
                    export_report(root)


if __name__ == "__main__":
    unittest.main()
