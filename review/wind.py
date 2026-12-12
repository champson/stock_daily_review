"""Validated supplements from connected Wind MCP captures, never guessed HTTP APIs.

`plan` emits tool requests; the connected task executes them serially and saves
{tool_name, arguments, captured_at, result} privately. `apply` fills only gaps.
"""
import argparse
from copy import deepcopy
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from .analysis import number, pct
from .sector_board import (DISPLAY_DAYS, MIN_HISTORY, MAX_HISTORY, REQUIRED_SESSIONS,
                           hk_calendar, log_ema_series, positive)

CONFIG = Path(__file__).parents[1] / "config" / "wind.json"
NAV_FIELDS = ["f_nav_date2", "f_nav_unit", "fund_navcur", "f_nav_publishtype"]
NAV_HEADER = ["序号", "基金代码", "基金简称", "基金净值日期", "单位净值（元）", "单位净值币种", "基金净值公布类型"]
INDEX_CURRENCIES = {"CN": ("CNY", "元"), "HK": ("HKD", "港币")}


class WindError(ValueError):
    """Fixed diagnostic messages; raw provider text stays in private captures."""


def wind_code(symbol):
    if not re.fullmatch(r"(?:sh|sz)\d{6}", symbol):
        raise WindError("unsupported_symbol")
    return symbol[2:] + "." + symbol[:2].upper()


def nav_missing(row):
    return not positive(row.get("nav")) or row.get("nav_date") != row.get("date")


def microcap_pending(report, identity):
    source = report.get("market_data", {}).get("special_indices")
    if source is None:
        return False
    rows = [r for r in source.get("rows", []) if r.get("matrix_key") == identity["matrix_key"]]
    return not (source.get("date") == report["date"] and len(rows) == 1
                and rows[0].get("symbol") == identity["wind_code"] and rows[0].get("provider") == "wind"
                and rows[0].get("name") == identity["profile_name"] and rows[0].get("date") == report["date"]
                and rows[0].get("price_type") == "total_return" and rows[0].get("currency") == identity["currency"])


def pending_index(group, row, identities):
    identity = identities.get(row["secid"])
    if (identity and row["status"] == "unavailable" and identity["group"] == group["key"]
            and group["dates"] and row["date"] == group["dates"][0]):
        return identity
    return None


def plan(report):
    if report.get("skipped"):
        return []
    requests = []
    codes = [wind_code(r["symbol"]) for r in report["sections"]["etfs"]["rows"] if nav_missing(r)]
    if codes:
        if len(codes) > 50:
            raise WindError("nav_batch_limit")
        requests.append({"file": "etf-nav.json", "tool_name": "fund_get_nav",
                         "arguments": {"windCodes": codes, "asOfDate": report["date"], "includeFields": NAV_FIELDS}})
    config = json.loads(CONFIG.read_text())
    identities = config["indices"]
    for group in report.get("market_data", {}).get("sector_board", {}).get("groups", []):
        for row in group["rows"]:
            identity = pending_index(group, row, identities)
            if not identity or len(group.get("history_dates", [])) < REQUIRED_SESSIONS:
                continue
            code = identity["wind_code"]
            end = group["dates"][0]
            start = max(group["history_dates"][0], (date.fromisoformat(end) - timedelta(days=550)).isoformat())
            requests.extend([
                {"file": f"profile-{code}.json", "tool_name": "securities_get_profile", "arguments": {"windCode": code}},
                {"file": f"history-{code}.json", "tool_name": "get_index_kline",
                 "arguments": {"windcode": code, "begin_date": start, "end_date": end, "period": "10", "count": 0}},
            ])
    identity = config["microcap"]
    if microcap_pending(report, identity):
        code = identity["wind_code"]
        window = report.get("market_data", {}).get("calendar_basis", {}).get("bias25_dates", [])
        start = min([f"{date.fromisoformat(report['date']).year - 1}-12-01", *window])
        requests.extend([
            {"file": f"profile-{code}.json", "tool_name": "securities_get_profile", "arguments": {"windCode": code}},
            {"file": f"history-{code}.json", "tool_name": "get_index_kline", "arguments": {
                "windcode": code, "begin_date": start,
                "end_date": report["date"], "period": "10", "count": 0}},
        ])
    return requests


def capture(path, tool):
    raw = Path(path).read_bytes()
    c = json.loads(raw)
    if c.get("tool_name") != tool or not isinstance(c.get("arguments"), dict):
        raise WindError("capture_request_mismatch")
    stamp = datetime.fromisoformat(c["captured_at"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp > datetime.now(stamp.tzinfo) + timedelta(minutes=10):
        raise WindError("capture_time_invalid")
    result = c.get("result", {})
    if result.get("isError") is not False:
        raise WindError("tool_failed")
    blocks = result.get("content", [])
    if len(blocks) != 1 or blocks[0].get("type") != "text":
        raise WindError("unsupported_tool_response")
    return c, blocks[0]["text"], hashlib.sha256(raw).hexdigest()


def provenance(c, digest, name, **extra):
    return {"provider": "wind", "source": "Wind MCP", "source_url": "https://www.wind.com.cn/",
            "source_name": name, "tool_name": c["tool_name"], "transport": "connected_mcp",
            "fetched_at": c["captured_at"], "capture_sha256": digest, **extra}


def read_nav(path, day):
    c, text, digest = capture(path, "fund_get_nav")
    args = c["arguments"]
    requested = args.get("windCodes")
    if (args.get("asOfDate") != day or not isinstance(requested, list) or not 1 <= len(requested) <= 50
            or len(set(requested)) != len(requested) or not set(NAV_FIELDS) <= set(args.get("includeFields", []))):
        raise WindError("nav_request_mismatch")
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith("|")]
    cells = lambda line: [cell.strip() for cell in line.strip("|").split("|")]
    if len(lines) < 3 or cells(lines[0]) != NAV_HEADER or not all(re.fullmatch(r":?-+:?", x) for x in cells(lines[1])):
        raise WindError("nav_schema_changed")
    values, errors, seen = {}, [], set()
    for line in lines[2:]:
        fields = cells(line)
        if len(fields) != len(NAV_HEADER):
            raise WindError("nav_schema_changed")
        _, code, name, nav_date, nav, currency, publication = fields
        if code not in requested or code in seen:
            raise WindError("nav_identity_mismatch")
        seen.add(code)
        if not name or name.lower() in {"-", "--", "—", "null", "none", "n/a", "nan"}:
            errors.append({"item": code, "reason": "nav_name_unverified"})
            continue
        if nav_date != day or currency != "人民币元" or publication != "公布单位净值基金":
            errors.append({"item": code, "reason": "nav_date_currency_or_type_unverified"})
            continue
        try:
            value = float(nav)
        except ValueError:
            value = None
        if not positive(value):
            errors.append({"item": code, "reason": "nav_unavailable"})
            continue
        values[code] = {"nav": value, "nav_date": day, "nav_currency": "CNY", "nav_unit": "元/份",
                        "nav_basis": "公布单位净值（非累计净值、非复权净值、非IOPV）",
                        "nav_provenance": provenance(c, digest, name, wind_code=code, data_date=day)}
    errors.extend({"item": code, "reason": "nav_not_returned"} for code in requested if code not in seen)
    return values, errors


def read_kline(root, code, end, turnover_unit):
    """Daily index points only; turnover's reported currency is cross-checked."""
    c, text, digest = capture(root / f"history-{code}.json", "get_index_kline")
    args = c["arguments"]
    start = args.get("begin_date", "")
    if (args.get("windcode") != code or args.get("end_date") != end
            or args.get("period", "10") != "10" or args.get("count", 0) != 0
            or date.fromisoformat(start).isoformat() != start or start >= end):
        raise WindError("index_request_mismatch")
    payload = json.loads(text)
    data = payload.get("data", {})
    columns = [x["name"] for x in data.get("columns", [])]
    if (payload.get("error") or len(set(columns)) != len(columns) or not {"TIME", "MATCH"} <= set(columns)
            or data.get("unit", {}).get("TURNOVER 单位：") != turnover_unit or not data.get("rows")):
        raise WindError("index_schema_or_currency_unverified")
    points, previous = {}, ""
    for raw in data["rows"]:
        if len(raw) != len(columns):
            raise WindError("index_schema_changed")
        item = dict(zip(columns, raw))
        stamp = datetime.fromisoformat(item["TIME"])
        day = stamp.date().isoformat()
        if isinstance(item["MATCH"], bool):
            raise WindError("index_date_or_price_invalid")
        close = float(item["MATCH"])
        # Wind encodes daily labels as midnight +08:00 or midnight UTC.
        # Both must resolve to the same China/Hong Kong date; never shift bars.
        if (stamp.utcoffset() not in (timedelta(0), timedelta(hours=8))
                or stamp.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() != day
                or stamp.time().isoformat() != "00:00:00"
                or not start <= day <= end or day <= previous or not positive(close)):
            raise WindError("index_date_or_price_invalid")
        previous, points[day] = day, close
    if previous != end:
        raise WindError("index_report_date_missing")
    return points, c, digest


def read_index(root, identity, row, group):
    code, end = identity["wind_code"], group["dates"][0]
    currency, turnover_unit = INDEX_CURRENCIES[group["key"]]
    pc, text, profile_hash = capture(root / f"profile-{code}.json", "securities_get_profile")
    profile = json.loads(text)
    fields = {item["name"]: item.get("value") for item in profile.get("items", [])}
    if (pc["arguments"] != {"windCode": code} or profile.get("windCode") != code
            or fields.get("指数名称") != identity["profile_name"] or fields.get("收益处理方式") != "价格指数"
            or group["key"] != identity["group"] or row["date"] != end
            or row["currency"] != currency or row["code"] != code.split(".")[0]):
        raise WindError("index_identity_or_price_basis_mismatch")
    points, c, digest = read_kline(root, code, end, turnover_unit)
    # Mainland sessions come from the same verified daily calendar as the
    # board. Never infer missing trading dates from the Wind observations.
    sessions = group["history_dates"]
    if (len(sessions) < REQUIRED_SESSIONS or sessions != sorted(set(sessions))
            or any(date.fromisoformat(day).isoformat() != day for day in sessions)
            or group["dates"] != list(reversed(sessions[-DISPLAY_DAYS:]))
            or group["previous_date"] != sessions[-2]):
        raise WindError("index_calendar_invalid")
    if group["key"] == "HK":
        cursor, expected = date.fromisoformat(sessions[0]), []
        while cursor.isoformat() <= end:
            if hk_calendar(cursor.isoformat())["open"]:
                expected.append(cursor.isoformat())
            cursor += timedelta(days=1)
        if sessions != expected:
            raise WindError("hk_calendar_invalid")
    # A gap older than the required warmup may be discarded only as a whole
    # prefix. Never skip a missing session inside the accepted EMA history.
    continuous = []
    for day in reversed(sessions):
        if day not in points:
            break
        continuous.append({"date": day, "close": points[day]})
    history = list(reversed(continuous[:MAX_HISTORY]))
    if len(history) < REQUIRED_SESSIONS:
        raise WindError("index_continuous_warmup_insufficient")
    values = {x["date"]: x["value"] for x in log_ema_series(history)}
    change = (points[end] / points[group["previous_date"]] - 1) * 100
    if not number(change):
        raise WindError("index_price_change_invalid")
    return {"status": "available", "reason": None, "close": points[end],
            "change_pct": change,
            "history": history, "values": [{"date": d, "value": values[d]} for d in group["dates"]],
            "provenance": provenance(c, digest, identity["profile_name"], wind_code=code,
                profile_sha256=profile_hash, currency=currency, price_type="price_index",
                history_start=history[0]["date"], data_date=end, unit="点")}


def read_microcap(root, identity, report):
    code, end = identity["wind_code"], report["date"]
    pc, text, profile_hash = capture(root / f"profile-{code}.json", "securities_get_profile")
    profile = json.loads(text)
    fields = {item["name"]: item.get("value") for item in profile.get("items", [])}
    if (pc["arguments"] != {"windCode": code} or profile.get("windCode") != code
            or fields.get("指数名称") != identity["profile_name"]
            or fields.get("收益处理方式") != identity["return_type"]
            or fields.get("加权方式") != "等权重" or fields.get("发布机构") != "万得信息技术股份有限公司"):
        raise WindError("microcap_identity_or_return_type_mismatch")
    points, c, digest = read_kline(root, code, end, "元")
    basis = report.get("market_data", {}).get("calendar_basis", {})
    window = basis.get("bias25_dates", []) if basis.get("date") == end else []
    # Missing anchors remain missing cells; never substitute a nearby date.
    previous = window[-2] if (len(window) == 25 and window == sorted(set(window)) and window[-1] == end) else None
    history = [{"date": d, "close": value} for d, value in points.items()]
    return {"matrix_key": identity["matrix_key"], "symbol": code, "name": identity["profile_name"],
            "date": end, "close": points[end], "previous_close": points.get(previous),
            "previous_close_date": previous, "provider": "wind", "currency": "CNY", "unit": "点",
            "price_type": "total_return", "price_basis": identity["price_basis"], "history": history,
            "identity_url": identity["identity_url"],
            "observations": ["400只成份，每日调仓等权；周期收益按官方日历精确锚点计算，BIAS25使用同一指数最近25个交易日收盘点位。"],
            "provenance": provenance(c, digest, identity["profile_name"], wind_code=code,
                profile_sha256=profile_hash, currency="CNY", price_type="total_return", unit="点",
                history_start=history[0]["date"], data_date=end)}


def apply(report, root):
    result = deepcopy(report)
    if report.get("skipped"):
        return result, {"skipped": True}
    root, diagnostics, nav_count, special_count = Path(root), [], 0, 0
    index_counts = {"CN": 0, "HK": 0}
    section = result["sections"]["etfs"]
    if any(nav_missing(r) for r in section["rows"]):
        try:
            navs, errors = read_nav(root / "etf-nav.json", report["date"])
            diagnostics.extend(errors)
            for row in section["rows"]:
                nav = navs.get(wind_code(row["symbol"]))
                if nav_missing(row) and nav:
                    premium = pct(row["close"], nav["nav"])
                    if row.get("date") != report["date"] or not number(premium):
                        diagnostics.append({"item": row["symbol"], "reason": "nav_premium_unverified"})
                        continue
                    row.update(nav, premium_pct=premium)
                    nav_count += 1
                    result["provenance"].append(dict(nav["nav_provenance"], dataset="etf_nav"))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError) as exc:
            diagnostics.append({"item": "etf_nav", "reason": str(exc) if isinstance(exc, WindError) else type(exc).__name__})
    if nav_count:
        section["observations"] = [x for x in section["observations"] if x != "未取得同日 NAV，折溢价留空；不从成交额推断资金流。"]
        total = sum(not nav_missing(r) for r in section["rows"])
        section["observations"].append(f"同日公布单位净值已取得 {total}/{len(section['rows'])} 只；Wind 补齐 {nav_count} 只。折溢价=收盘价/同日单位净值−1；净值单位元/份，不使用IOPV，不从成交额推断资金流。")
    config = json.loads(CONFIG.read_text())
    identities = config["indices"]
    board = result.get("market_data", {}).get("sector_board")
    if board:
        for group in board["groups"]:
            count = 0
            for row in group["rows"]:
                identity = pending_index(group, row, identities)
                if not identity:
                    continue
                try:
                    if len(group.get("history_dates", [])) < REQUIRED_SESSIONS:
                        raise WindError("index_calendar_invalid")
                    row.update(read_index(root, identity, row, group))
                    count += 1
                except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError) as exc:
                    diagnostics.append({"item": row["secid"], "reason": str(exc) if isinstance(exc, WindError) else type(exc).__name__})
            group["sample_size"] = sum(r["status"] == "available" for r in group["rows"])
            group["status"] = "unavailable" if not group["sample_size"] else "available" if group["sample_size"] == group["configured_count"] else "partial"
            if count:
                unit = "人民币" if group["key"] == "CN" else "港元"
                group["observations"].append(f"Wind MCP 补齐 {count} 个指数，使用{unit}价格指数及连续交易日历史，每个展示日预热至少{MIN_HISTORY}根日线。")
                index_counts[group["key"]] += count
        if not any(g["sample_size"] for g in board["groups"]):
            board["status"] = "unavailable"
        else:
            board["status"] = "available" if all(g["status"] == "available" for g in board["groups"]) else "partial"
    identity = config["microcap"]
    if microcap_pending(result, identity):
        source = result["market_data"]["special_indices"]
        try:
            row = read_microcap(root, identity, result)
            source["rows"] = [r for r in source["rows"] if r["matrix_key"] != identity["matrix_key"]] + [row]
            source["sample_size"] = len(source["rows"])
            source["status"] = "available" if source["sample_size"] == 3 else "partial"
            source["errors"] = [e for e in source.get("errors", []) if e["matrix_key"] != identity["matrix_key"]]
            source["provenance"].append(dict(row["provenance"], dataset="special_indices"))
            special_count = 1
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError) as exc:
            diagnostics.append({"item": identity["matrix_key"], "reason": str(exc) if isinstance(exc, WindError) else type(exc).__name__})
            # An obsolete microcap variant must never be shown in the daily
            # equal-weight slot, including when its replacement is unavailable.
            if any(r["matrix_key"] == identity["matrix_key"] for r in source["rows"]):
                source["rows"] = [r for r in source["rows"] if r["matrix_key"] != identity["matrix_key"]]
                source["sample_size"] = len(source["rows"])
                source["status"] = "partial" if source["rows"] else "unavailable"
            source["errors"] = [e for e in source.get("errors", []) if e["matrix_key"] != identity["matrix_key"]] + [{
                "matrix_key": identity["matrix_key"], "category": "source_failed",
                "message": "万得微盘股日频等权指数尚未取得通过身份、口径及报告日校验的Wind日线。"}]
    if nav_count or any(index_counts.values()) or special_count:
        result["generated_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        result["source_priority"] = list(dict.fromkeys(result.get("source_priority", [result["source"]]) + ["Wind MCP（缺失项补充）"]))
    # No raw responses, local paths or provider exception text enter the report.
    return result, {"date": report["date"], "etf_nav_filled": nav_count,
                    "cn_indices_filled": index_counts["CN"], "hk_indices_filled": index_counts["HK"],
                    "special_indices_filled": special_count,
                    "issues": diagnostics, "sepa_unchanged": result.get("sepa") == report.get("sepa")}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Wind MCP 缺失项请求与校验导入")
    parser.add_argument("action", choices=["plan", "apply"])
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--captures", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = json.loads(args.report.read_text())
    if args.action == "plan":
        result, summary = plan(report), {"date": report["date"]}
        summary["requests"] = len(result)
    else:
        if args.captures is None:
            parser.error("apply requires --captures")
        result, summary = apply(report, args.captures)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp = args.output.with_suffix(args.output.suffix + ".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    temp.replace(args.output)
    if args.action == "apply":
        args.captures.mkdir(parents=True, exist_ok=True)
        (args.captures / "diagnostics.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
