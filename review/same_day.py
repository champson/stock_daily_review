"""Merge only the published revision of this exact report day, before CAS publication."""
from copy import deepcopy
from datetime import datetime
import json

from .analysis import LABELS, analyze, validate_rows
from .period_data import PERIODS, _finish
from .sector_board import log_ema_series

RANK = {"unavailable": 0, "partial": 1, "available": 2}
RETAINED = "已保留同一报告日上次通过校验的数据。"


def _sources(target, prior):
    if prior.get("provenance"):
        combined = target.get("provenance", []) + prior["provenance"]
        target["provenance"] = list({json.dumps(p, sort_keys=True): p for p in combined}.values())


def _index(rows, key="symbol"):
    return {row[key]: row for row in rows}


def _coverage(count, total):
    return "unavailable" if not count else "available" if count == total else "partial"


def _section(kind, fresh, prior, day):
    # Never splice separate option chains or contract snapshots into a synthetic PCR.
    if not prior["rows"]:
        return fresh
    if not fresh["rows"] or (prior["status"] == "available" and fresh["status"] == "partial"
                             and kind != "etfs"):
        return deepcopy(prior)
    old = _index(prior["rows"])
    current = _index(fresh["rows"])
    if kind in ("options", "futures"):
        if old.keys() - current.keys():
            return deepcopy(prior)
        return fresh
    changed = False
    for symbol, earlier in old.items():
        row = current.get(symbol)
        if row is None:
            current[symbol] = deepcopy(earlier)
            changed = True
            continue
        if kind == "etfs" and earlier.get("nav_date") == day and earlier.get("nav") and (
                not row.get("nav") or row.get("nav_date") != day):
            for key, value in earlier.items():
                if key == "nav" or key.startswith("nav_"):
                    row[key] = deepcopy(value)
            changed = True
        if kind == "indices":
            # A closing snapshot and a full price series may differ in precision.
            # Select one intact series and attach only the independent yuan turnover.
            if len(earlier.get("history") or []) > len(row.get("history") or []):
                row, earlier = deepcopy(earlier), row
                current[symbol] = row
                changed = True
            if row.get("amount") is None and earlier.get("amount") is not None and abs(
                    row["close"] - earlier["close"]) <= 0.005:
                row["amount"] = earlier["amount"]
                row["amount_provider"] = earlier.get("amount_provider", earlier.get("provider"))
                changed = True
        if row["close"] != earlier["close"] or row.get("provider") != earlier.get("provider"):
            continue
        for key in ("previous_close", "amount", "volume"):
            if row.get(key) is None and earlier.get(key) is not None:
                row[key] = earlier[key]
                changed = True
    if not changed:
        return fresh
    rows, rejected = validate_rows(list(current.values()), day, kind)
    if rejected:
        raise ValueError("同日行情不符合数据口径")
    merged = analyze(kind, rows, bool(fresh.get("universe_complete")))
    merged["status"] = fresh["status"]
    for key in ("source", "rejected_count", "quality_issues"):
        if key in fresh:
            merged[key] = fresh[key]
    # Do not retain an old breadth summary or an obsolete 'no NAV' notice.
    for note in fresh.get("observations", []):
        if note not in merged["observations"] and note != RETAINED and not note.startswith("有效样本 ") and "NAV" not in note and "净值" not in note:
            merged["observations"].append(note)
    if kind == "etfs":
        n = sum(bool(r.get("nav")) and r.get("nav_date") == day for r in rows)
        merged["observations"].append(f"同日公布单位净值已取得 {n}/{len(rows)} 只，未取得时折溢价留空。")
    merged["observations"].append(RETAINED)
    return merged


def _restore_board_row(row, group):
    """Revalidate a legacy row against the new, possibly shorter official window."""
    restored = deepcopy(row)
    sessions = group.get("history_dates") or []
    if not sessions:
        return restored
    history = [h for h in restored["history"] if h["date"] >= sessions[0]]
    if len(history) < 259 or [h["date"] for h in history] != sessions[-len(history):]:
        raise ValueError("同日板块预热历史与交易日历不符")
    restored["history"] = history
    if restored["provenance"]["provider"] == "wind":
        restored["provenance"]["history_start"] = history[0]["date"]
    values = {p["date"]: p for p in log_ema_series(history)}
    restored["values"] = [values[day] for day in group["dates"]]
    return restored


def _board(fresh, old):
    if fresh["method"] != old["method"]:
        raise ValueError("同日板块算法不同")
    current = _index(fresh["groups"], "key")
    for prev in old["groups"]:
        if not prev["sample_size"]:
            continue
        group = current.get(prev["key"])
        if not group or not group["dates"]:
            if fresh["version"] == 2 and not prev.get("history_dates"):
                raise ValueError("旧版板块缺少验证预热历史所需的交易日历")
            current[prev["key"]] = deepcopy(prev)
            continue
        if group["dates"] != prev["dates"]:
            raise ValueError("同日板块交易日期轴不同")
        previous = _index(prev["rows"], "secid")
        for i, row in enumerate(group["rows"]):
            earlier = previous.get(row["secid"])
            if row["status"] != "available" and earlier and earlier["status"] == "available":
                if any(row[k] != earlier[k] for k in ("code", "issuer", "currency", "official_name")):
                    raise ValueError("同日板块指数身份不一致")
                group["rows"][i] = _restore_board_row(earlier, group)
        n = sum(row["status"] == "available" for row in group["rows"])
        if n > group["sample_size"] and RETAINED not in group["observations"]:
            group["observations"].append(RETAINED)
        group.update(sample_size=n, status=_coverage(n, len(group["rows"])))
    fresh["groups"] = list(current.values())
    fresh["status"] = _coverage(sum(g["sample_size"] for g in current.values()),
                                sum(g["configured_count"] for g in current.values()))
    _sources(fresh, old)


def _periods(market, prior, sections):
    prices = market.get("period_prices")
    old = prior.get("period_prices")
    if not prices or not old:
        return
    if prices["method"] != old["method"]:
        raise ValueError("同日跨期价格复权口径不同")
    anchors = market["calendar_basis"]["anchors"]
    prices["anchors"] = {p: anchors[p] for p in PERIODS}
    for key in ("stocks", "convertibles"):
        pool = prices[key]
        earlier = _index(old[key]["rows"])
        current = _index(pool["rows"])
        quotes = sections["stocks"] if key == "stocks" else market.get("convertibles", {})
        changed = False
        for quote in quotes.get("rows", []):
            symbol = quote["symbol"]
            previous = earlier.get(symbol)
            if not previous or previous["close"] != quote["close"]:
                continue
            row = current.get(symbol)
            if row is None:
                row = {"symbol": symbol, "close": quote["close"], **dict.fromkeys(PERIODS)}
                current[symbol] = row
                changed = True
            for p in PERIODS:
                point = previous[p]
                if point and not row[p] and point["date"] == anchors[p]:
                    row[p] = deepcopy(point)
                    changed = True
        if changed:
            pool.update(status="unavailable", rows=list(current.values()), observations=[RETAINED],
                        period_coverage={p: sum(r[p] is not None for r in current.values()) for p in PERIODS})
            _finish(pool)
            _sources(prices, old)


def _supplement(market, prior, sections):
    for key in ("calendar_basis", "sector_board", "convertibles", "sector_indices", "special_indices", "period_prices"):
        if key not in market and key in prior:
            market[key] = deepcopy(prior[key])
    if "calendar_basis" in prior:
        basis, before = market["calendar_basis"], prior["calendar_basis"]
        for p, anchor in before["anchors"].items():
            if anchor and not basis["anchors"].get(p):
                basis["anchors"][p] = anchor
        if not basis["bias25_dates"]:
            basis["bias25_dates"] = list(before["bias25_dates"])
        _sources(basis, before)
    for key in ("convertibles", "sector_indices"):
        if key in prior and prior[key]["sample_size"] > market[key]["sample_size"]:
            market[key] = deepcopy(prior[key])
    if "special_indices" in prior:
        group, before = market["special_indices"], prior["special_indices"]
        rows = _index(group["rows"], "matrix_key")
        for row in before["rows"]:
            rows.setdefault(row["matrix_key"], deepcopy(row))
        group.update(rows=list(rows.values()), sample_size=len(rows), status=_coverage(len(rows), 3),
                     errors=[e for e in group.get("errors", []) if e["matrix_key"] not in rows])
        _sources(group, before)
    if "sector_board" in prior:
        _board(market["sector_board"], prior["sector_board"])
    _periods(market, prior, sections)


def merge_same_day(report, previous):
    """Keep independent same-day successes. SEPA always moves as one validated snapshot."""
    if not previous:
        return report
    if previous["date"] != report["date"] or previous["schema_version"] != report["schema_version"]:
        raise ValueError("拒绝跨日期或跨版本合并")
    # A delayed supplement may predate another writer. Only fill the newer
    # snapshot's gaps, never roll its close or candidate list back.
    if datetime.fromisoformat(previous["generated_at"]) > datetime.fromisoformat(report["generated_at"]):
        previous, report = report, previous
    day = report["date"]
    result = deepcopy(report)
    for kind in LABELS:
        result["sections"][kind] = _section(kind, result["sections"][kind], previous["sections"][kind], day)
    if previous.get("market_data"):
        _supplement(result.setdefault("market_data", {}), previous["market_data"], result["sections"])
    before, now = previous.get("sepa") or {}, result.get("sepa") or {}
    if before.get("status") in ("available", "partial"):
        if before.get("date") != day or before.get("candidate_source", {}).get("data_date") != day:
            raise ValueError("原 SEPA 候选日期不一致")
        if (RANK.get(now.get("status"), 0) < RANK[before["status"]]
                or (before["rows"] and not now.get("rows"))
                or (now.get("status") == "partial" and
                    sum(r["category"] not in ("unavailable", "insufficient") for r in now["rows"]) <
                    sum(r["category"] not in ("unavailable", "insufficient") for r in before["rows"]))):
            result["sepa"] = deepcopy(before)
    if result != report:
        for error in result.get("errors", []):
            kind = error.get("dataset")
            if kind in LABELS and not report["sections"][kind]["rows"] and result["sections"][kind]["rows"]:
                error["recovered_by"] = "同日已发布版本"
        _sources(result, previous)
        result["source_priority"] = list(dict.fromkeys(result.get("source_priority", []) + previous.get("source_priority", [])))
        result["status"] = "complete" if (all(s["status"] == "available" for s in result["sections"].values())
                                            and result.get("sepa", {}).get("status", "available") == "available") else "partial"
        result["retained_from"] = previous["generated_at"]
    return result
