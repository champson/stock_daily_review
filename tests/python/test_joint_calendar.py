"""Shared official monthly proofs, per-year TDX checks and New Year rollover."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from review.a_stock_data import AStockData
from review.calendar import PACKAGED, archived_holiday_calendar, official_holiday_calendar
from review.daily import main
from review.sepa.market import _official_month


class CombinedCalendarTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.incoming = self.root / "calendar"
        self.incoming.mkdir()
        self.config = self.root / "config.json"
        self.output = self.root / "out.json"
        self.selected = self.incoming / "2026-12.json"
        self.public = json.loads((PACKAGED / "2026-12.json").read_text())
        self.selected.write_text(json.dumps(self.public))
        self.settings = {"tdx_official_calendar_fallback": True,
                         "calendar_archive_directory": str(self.root / "missing")}

    def joint(self, day):
        self.config.write_text(json.dumps({"primary": self.settings}))
        with patch("review.a_stock_data.api.trading_calendar", side_effect=OSError) as szse, \
                patch("review.a_stock_data.urllib.request.urlopen", side_effect=OSError) as tdx, \
                patch("review.sepa.calendar_mcp.configured_calendar_client", return_value=None), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            result = main(["--date", day, "--config", str(self.config), "--output", str(self.output),
                           "--calendar-archive-dir", str(self.incoming)])
        self.assertEqual(result, 0)
        szse.assert_called_once_with(2026, 12)
        tdx.assert_called_once()
        return json.loads(self.output.read_text())

    def test_user_archive_alone_can_skip_a_closed_day_before_any_download(self):
        with patch("review.daily.run_daily") as sepa, patch("review.a_stock_data.api.tdx_daily_package") as packet:
            result = self.joint("2026-12-12")
        self.assertTrue(result["skipped"])
        self.assertEqual(result["calendar"]["fetched_at"], self.public["fetched_at"])
        sepa.assert_not_called()
        packet.assert_not_called()

    def test_damaged_selected_month_falls_back_to_configured_archive(self):
        self.settings["calendar_archive_directory"] = str(PACKAGED)
        self.selected.write_text('{"version": 1}')
        self.assertTrue(self.joint("2026-12-12")["skipped"])

    def test_sepa_reuses_market_month_even_if_archive_disappears(self):
        months = []
        def market(config, day, *, primary):
            months.append(primary.calendar_month(2026, 12))
            self.assertTrue(primary.calendar(day)["open"])
            self.selected.unlink()
            return {"date": day, "status": "partial"}

        def sepa(day, root, *, calendar_factory, calendar_archive_dir, **kwargs):
            adapter = calendar_factory(calendar_archive_dir)
            self.assertIs(adapter.calendar_month(2026, 12), months[0])
            return {"status": "failed", "stage": "candidates"}

        with patch("review.daily.build_report", side_effect=market), \
                patch("review.daily.run_daily", side_effect=sepa) as runner:
            self.joint("2026-12-11")
        runner.assert_called_once()

    def test_historical_proofs_used_before_network_only_for_earlier_months(self):
        self.settings["calendar_archive_directory"] = str(PACKAGED)
        primary = AStockData(self.settings, report_day="2026-12-11")
        with patch("review.a_stock_data.api.trading_calendar", side_effect=OSError) as online, \
                patch("review.a_stock_data.urllib.request.urlopen", side_effect=OSError):
            self.assertTrue(primary.calendar("2026-11-30")["open"])
            self.assertTrue(primary.calendar("2026-12-11")["open"])
        online.assert_called_once_with(2026, 12)


class AnnualVerificationTests(unittest.TestCase):
    def test_missing_or_shifted_holiday_invalidates_entire_year(self):
        html = (Path(__file__).parent / "fixtures/tdx-holidays-2026.html").read_text()
        bad = ("\n".join(line for line in html.splitlines() if not line.startswith("20260101")),
               html.replace("20260101", "20260105"), html.replace("20260101|元旦", "20260101"))
        for value in bad:
            with self.subTest(), self.assertRaises(ValueError):
                official_holiday_calendar(value, 2026, 10)
        primary = AStockData({"tdx_official_calendar_fallback": True, "calendar_archive_directory": str(PACKAGED)})
        primary.cache[("official_holidays_html",)] = bad[0]
        with patch("review.a_stock_data.api.trading_calendar", side_effect=OSError):
            record = primary.calendar("2026-01-01")
        self.assertFalse(record["open"])
        self.assertIn("归档", record["source"])

    def test_new_year_live_holidays_match_cross_checked_dates(self):
        verified = json.loads((PACKAGED.parent / "tdx-calendars/2027.json").read_text())
        lines = [d.replace("-", "") + "|休市|中国|深圳市场、上海市场、北京市场、中金所||1"
                 for d in verified["holidays"]]
        html = '<textarea id="data">' + "\n".join(lines) + '</textarea>'
        rows = official_holiday_calendar(html, 2027, 2)
        self.assertEqual(rows, archived_holiday_calendar(2027, 2)["rows"])
        with self.assertRaises(ValueError):
            official_holiday_calendar(html.replace(lines[0], ""), 2027, 2)

    def test_annual_archive_fallback_is_accepted_by_sepa_and_uses_original_timestamp(self):
        primary = AStockData({"tdx_official_calendar_fallback": True})
        with patch("review.a_stock_data.api.trading_calendar", side_effect=OSError), \
                patch("review.a_stock_data.urllib.request.urlopen", side_effect=OSError):
            month = primary.calendar_month(2027, 1)
            flags = _official_month(month, 2027, 1)
            self.assertFalse(flags["2027-01-01"])
            self.assertTrue(flags["2027-01-04"])
            self.assertFalse(primary.calendar("2027-02-12")["open"])
            with self.assertRaises(ValueError):
                primary.calendar_month(2028, 1)
        self.assertEqual(month["fetched_at"], archived_holiday_calendar(2027, 1)["fetched_at"])

    def test_tampered_year_is_never_used(self):
        with patch.object(Path, "read_bytes", return_value=b'{"holidays": []}'), \
                self.assertRaisesRegex(ValueError, "完整性"):
            archived_holiday_calendar(2027, 1)
