import io
import json
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from review.analysis import analyze, LABELS
from review.publish import encode_report, publish
from review.same_day import merge_same_day


DAY = "2026-12-09"
ANCHOR = "2026-12-04"


def row(symbol, close=101, **fields):
    return {"symbol": symbol, "close": close, "date": DAY, "previous_close": 100, **fields}


def snapshot(hour=18):
    sections = {k: analyze(k, []) for k in LABELS}
    sections["indices"] = analyze("indices", [row("a"), row("b")])
    return dict(schema_version=1, date=DAY, generated_at=f"{DAY}T{hour}:00:00+08:00",
                status="partial", sections=sections, provenance=[])


def sepa(status, symbol="sh600000"):
    return dict(date=DAY, status=status, candidate_source={"data_date": DAY},
                rows=[] if status == "unavailable" else [{"symbol": symbol, "category": "A"}])


class SameDayRecoveryTests(unittest.TestCase):
    def test_missing_symbols_are_recovered_and_metrics_recomputed(self):
        old, new = snapshot(), snapshot(19)
        new["sections"]["indices"] = analyze("indices", [row("a", 99), row("c", 100)])
        new["sections"]["stocks"] = analyze("stocks", [row("stock")])
        old["sepa"], new["sepa"] = sepa("available"), sepa("unavailable")
        result = merge_same_day(new, old)
        self.assertEqual(result["sepa"], old["sepa"])
        self.assertEqual(result["sections"]["stocks"]["sample_size"], 1)
        indices = result["sections"]["indices"]
        self.assertEqual(indices["sample_size"], 3)
        counts = indices["metrics"]["breadth"]
        self.assertEqual([counts[key] for key in ("advances", "declines", "unchanged")], [1, 1, 1])
        self.assertEqual(new["sections"]["indices"]["sample_size"], 2)
        self.assertEqual(old["sections"]["indices"]["sample_size"], 2)

    def test_preserve_snapshot_integrity_and_block_other_day(self):
        old, new = snapshot(), snapshot(19)
        old["sepa"], new["sepa"] = sepa("available"), sepa("available", "sh600001")
        self.assertEqual(merge_same_day(new, old)["sepa"], new["sepa"])
        new["sepa"]["rows"] = []
        self.assertEqual(merge_same_day(new, old)["sepa"], old["sepa"])
        old["sepa"]["candidate_source"]["data_date"] = ANCHOR
        with self.assertRaises(ValueError):
            merge_same_day(new, old)
        old["date"] = ANCHOR
        with self.assertRaises(ValueError):
            merge_same_day(new, old)

    def test_prior_nav_recomputes_new_premium_and_keeps_provenance(self):
        old, new = snapshot(), snapshot(19)
        old["sections"]["etfs"] = analyze("etfs", [row("etf", nav=100, nav_date=DAY,
                                                        nav_provenance={"provider": "fixture"})])
        new["sections"]["etfs"] = analyze("etfs", [row("etf", 103)])
        etf = merge_same_day(new, old)["sections"]["etfs"]["rows"][0]
        self.assertEqual(etf["premium_pct"], 3)
        self.assertEqual(etf["nav_provenance"]["provider"], "fixture")
        # Delayed supplement must not overwrite the more recent price.
        self.assertEqual(merge_same_day(old, new)["sections"]["etfs"]["rows"][0], etf)
        old["sections"]["etfs"]["rows"][0]["nav_date"] = ANCHOR
        self.assertIsNone(merge_same_day(new, old)["sections"]["etfs"]["rows"][0]["premium_pct"])

    def test_keep_index_history_and_independent_same_day_turnover(self):
        old, new = snapshot(), snapshot(19)
        old["sections"]["indices"] = analyze("indices", [row("bj899050", 815.79, provider="eastmoney",
                                                     history=[dict(date=DAY, close=815.79)])])
        new["sections"]["indices"] = analyze("indices", [row("bj899050", 815.787, amount=10, provider="tdx")])
        quote = merge_same_day(new, old)["sections"]["indices"]["rows"][0]
        self.assertEqual((quote["close"], quote["amount"], quote["amount_provider"]), (815.79, 10, "tdx"))
        self.assertEqual(quote["trend"]["days"], 1)

    def test_period_points_require_same_anchor_and_same_close(self):
        old, new = snapshot(), snapshot(19)
        old["sections"]["stocks"] = analyze("stocks", [row("one"), row("two")])
        new["sections"]["stocks"] = analyze("stocks", [row("one"), row("two", 103)])
        anchors = dict(year=None, month=None, week=ANCHOR)
        prices = {"anchors": anchors, "method": "tdx-affine-qfq", "convertibles": {"rows": []},
                  "stocks": {"rows": [dict(symbol=s, close=101, month=None, year=None,
                                    week=dict(date=ANCHOR, adjusted_close=90, raw_close=91)) for s in ("one", "two")]}}
        old["market_data"] = dict(period_prices=prices, calendar_basis=dict(anchors=anchors, bias25_dates=[]))
        new["market_data"] = deepcopy(old["market_data"])
        new["market_data"]["period_prices"]["stocks"]["rows"] = []
        pool = merge_same_day(new, old)["market_data"]["period_prices"]["stocks"]
        self.assertEqual([r["symbol"] for r in pool["rows"]], ["one"])
        self.assertEqual(pool["period_coverage"]["week"], 1)
        new["market_data"]["calendar_basis"]["anchors"]["week"] = "2026-12-03"
        pool = merge_same_day(new, old)["market_data"]["period_prices"]["stocks"]
        self.assertEqual(pool["period_coverage"]["week"], 0)

    def test_board_recovery_requires_matching_sessions_and_identity(self):
        old, new = snapshot(), snapshot(19)
        item = dict(secid="1.123", code="123", currency="CNY", official_name="fixture",
                    issuer="CSI", status="available")
        group = dict(key="CN", dates=[DAY], configured_count=1, sample_size=1,
                     status="available", rows=[item], observations=[])
        old["market_data"] = dict(sector_board=dict(version=1, method="same", groups=[group]))
        new["market_data"] = deepcopy(old["market_data"])
        current = new["market_data"]["sector_board"]["groups"][0]
        current["rows"][0]["status"] = "unavailable"
        current.update(sample_size=0, status="unavailable")
        result = merge_same_day(new, old)["market_data"]["sector_board"]
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["groups"][0]["sample_size"], 1)
        current["rows"][0]["currency"] = "HKD"
        with self.assertRaises(ValueError):
            merge_same_day(new, old)
        current["dates"] = [ANCHOR]
        with self.assertRaises(ValueError):
            merge_same_day(new, old)

    def test_publish_uses_matched_revision_and_exact_merged_readback(self):
        old, new = snapshot(), snapshot(19)
        old["sepa"], new["sepa"] = sepa("available"), sepa("unavailable")
        expected = merge_same_day(new, old)
        for bad in (False, True):
            opener = Mock()
            responses = [{"report": old, "revision": "a"*64}, {"saved": {"sha256": "b"*64}},
                         {"report": new if bad else expected, "revision": "b"*64}]
            opener.open.side_effect = [io.BytesIO(json.dumps(r).encode()) for r in responses]
            with patch("urllib.request.build_opener", return_value=opener):
                if bad:
                    with self.assertRaisesRegex(ValueError, "读回"):
                        publish("https://example.org", "placeholder", deepcopy(new))
                else:
                    publish("https://example.org", "placeholder", deepcopy(new))
            post = opener.open.call_args_list[1].args[0]
            self.assertEqual(post.get_header("X-review-base"), "a"*64)
            self.assertEqual(json.loads(post.data), expected)

    def test_compact_body_cap_is_utf8_bytes(self):
        self.assertEqual(encode_report({"a": [1, 2]}), b'{"a":[1,2]}')
        with patch("review.publish.MAX_REQUEST_BYTES", 9):
            with self.assertRaisesRegex(ValueError, "大小限制"):
                encode_report({"a": "字"})


if __name__ == "__main__":
    unittest.main()
