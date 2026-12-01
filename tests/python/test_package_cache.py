import copy
from datetime import datetime, timedelta
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from review.package_cache import historical_package

NOW = datetime(2026, 12, 1, 19, tzinfo=ZoneInfo("Asia/Shanghai"))
DAY = "2026-11-30"


def packet(day=DAY):
    return [{"date": day, "market": "sh", "code": "600001", "close": 10,
             "volume": 100, "amount": 1000, "source": "tdx",
             "source_url": "https://www.tdx.com.cn/products/data/data/g4day/" + day.replace("-", "") + ".zip",
             "fetched_at": NOW.isoformat()}]


class PackageCacheTests(unittest.TestCase):
    def test_historical_packet_reused_with_original_source_time_and_private_permissions(self):
        with tempfile.TemporaryDirectory() as root:
            load = Mock(return_value=packet())
            original = historical_package(root, DAY, "v1", load, now=NOW)
            again = historical_package(root, DAY, "v1", load, now=NOW + timedelta(days=1))
            self.assertEqual(original, again)
            load.assert_called_once()
            self.assertEqual(stat.S_IMODE((Path(root) / (DAY + ".json")).stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(Path(root).stat().st_mode), 0o700)

    def test_current_packet_is_fetched_again_in_a_new_run(self):
        with tempfile.TemporaryDirectory() as root:
            today = NOW.date().isoformat()
            load = Mock(side_effect=[packet(today), [{**packet(today)[0], "close": 11}]])
            self.assertEqual(historical_package(root, today, "v1", load, now=NOW)[0]["close"], 10)
            self.assertEqual(historical_package(root, today, "v1", load, now=NOW)[0]["close"], 11)
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_corrupt_stale_or_other_revision_cache_refetches_exact_date(self):
        for mode in ("corrupt", "stale", "revision"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as root:
                historical_package(root, DAY, "v1", lambda: packet(), now=NOW)
                path = Path(root) / (DAY + ".json")
                if mode == "corrupt":
                    saved = json.loads(path.read_text());saved["rows"][0]["close"] = 999
                    path.write_text(json.dumps(saved))
                load = Mock(return_value=packet())
                out = historical_package(root, DAY, "v2" if mode == "revision" else "v1", load,
                                         now=NOW + timedelta(days=8) if mode == "stale" else NOW)
                self.assertEqual(out, packet());load.assert_called_once()

    def test_source_failures_and_invalid_packets_are_never_saved(self):
        for mutate in (lambda rows: rows.clear(), lambda rows: rows[0].update(date="2026-11-27"),
                       lambda rows: rows[0].update(source_url="https://wrong.example/"),
                       lambda rows: rows.append(copy.deepcopy(rows[0])),
                       lambda rows: rows[0].update(close=float("nan"))):
            with tempfile.TemporaryDirectory() as root:
                rows = packet();mutate(rows)
                with self.assertRaises(ValueError):
                    historical_package(root, DAY, "v1", lambda: rows, now=NOW)
                self.assertEqual(list(Path(root).iterdir()), [])
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(OSError):
                historical_package(root, DAY, "v1", Mock(side_effect=OSError("source failed")), now=NOW)
            self.assertEqual(list(Path(root).iterdir()), [])
