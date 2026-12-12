"""Shared validation for locally generated and MCP-served SEPA reports."""
from datetime import datetime
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from .report import _rank_order, classify, read_json, require_config, validate_date
from .sources import normalize_symbol
from .trend import _rs_check, _rs_policy
from .vcp import STATES

MAX_ARCHIVE_ROWS = 5000
CATEGORIES = ("A", "B", "C", "D", "insufficient", "unavailable")


def archive_day(value):
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("as_of 必须为 YYYY-MM-DD")
    day = validate_date(value)
    if day > datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat():
        raise ValueError("as_of 不能超过北京时间今天")
    return day


def validate_archive(report, as_of):
    """Check an archived report's identity and ranking before serving it."""
    if (not isinstance(report, dict) or type(report.get("schema_version")) is not int
            or report["schema_version"] != 1 or report.get("date") != as_of):
        raise ValueError("归档报告版本或日期与请求不一致")
    require_config(report.get("config"))
    market = report.get("market_rs")
    if not isinstance(market, dict) or market.get("date") != as_of:
        raise ValueError("归档市场 RS 日期与报告不一致")
    rows, groups = report.get("rows"), report.get("groups")
    if (not isinstance(rows, list) or len(rows) > MAX_ARCHIVE_ROWS
            or not isinstance(groups, dict) or set(groups) != set(CATEGORIES)
            or not isinstance(report.get("ranking_method"), str)):
        raise ValueError("归档报告缺少有效的 rows/groups")
    expected = {key: [] for key in CATEGORIES}
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("归档报告证券记录无效")
        symbol, category = row.get("symbol"), row.get("category")
        if (not isinstance(symbol, str) or normalize_symbol(symbol) != symbol
                or symbol in seen or category not in expected):
            raise ValueError("归档报告证券代码、分类或唯一性无效")
        seen.add(symbol)
        if row.get("rs") is not None and not isinstance(row["rs"], dict):
            raise ValueError("归档市场 RS 证据必须为对象或 null")
        if row.get("rs") is not None:
            evidence = row["rs"]
            if evidence.get("date") != as_of or evidence.get("symbol") != symbol:
                raise ValueError("归档市场 RS 与报告日期或证券不一致")
            if evidence.get("percentile") is not None:
                trend_config = {**report["config"]["trend"], "symbol": symbol}
                percentile, reasons = _rs_check(evidence, as_of, trend_config, _rs_policy(trend_config))
                if percentile is None:
                    raise ValueError("归档市场 RS 未通过共享引擎的证据核验：" + "；".join(reasons))
        candidate = row.get("candidate")
        if not isinstance(candidate, dict) or candidate.get("symbol") != symbol:
            raise ValueError("归档报告候选证券与分析证券不一致")
        if candidate.get("signal_date") is not None and archive_day(candidate["signal_date"]) > as_of:
            raise ValueError("归档候选信号日期超过报告日期")
        if category == "unavailable":
            if not isinstance(row.get("reason"), str) or not row["reason"]:
                raise ValueError("归档不可用证券缺少明确原因")
        else:
            trend, vcp, quote = row.get("trend"), row.get("vcp"), row.get("quote")
            if (not isinstance(trend, dict) or trend.get("date") != as_of
                    or trend.get("status") not in {"pass", "fail", "insufficient"}
                    or not isinstance(vcp, dict) or vcp.get("as_of") != as_of
                    or vcp.get("state") not in STATES or not isinstance(vcp.get("metrics"), dict)
                    or not isinstance(quote, dict) or quote.get("date") != as_of
                    or quote.get("symbol") != symbol or quote.get("adjustment") != "qfq"
                    or quote.get("volume_unit") != "shares"
                    or not isinstance(quote.get("source"), str) or not quote["source"].strip()):
                raise ValueError("归档分析缺少同日同证券的趋势/VCP/行情来源")
            if classify(trend, vcp) != category:
                raise ValueError("归档分类与共享引擎的判定不一致")
            percentile = (row.get("rs") or {}).get("percentile")
            if percentile is not None and (type(percentile) not in (int, float)
                                           or not math.isfinite(percentile) or not 0 <= percentile <= 100):
                raise ValueError("归档市场 RS 百分位无效")
        expected[category].append(row)
    for category, members in expected.items():
        members.sort(key=_rank_order)
        if groups[category] != [row["symbol"] for row in members]:
            raise ValueError("归档报告分组、顺序与证券记录不一致")
    ordered = [row for members in expected.values() for row in members]
    if [row["symbol"] for row in rows] != [row["symbol"] for row in ordered]:
        raise ValueError("归档报告排序与共享引擎不一致")
    expected_status = "available"
    if expected["unavailable"] or expected["insufficient"]:
        expected_status = "partial" if len(expected["unavailable"]) < len(rows) else "unavailable"
    if report.get("status") != expected_status:
        raise ValueError("归档报告可用状态与证券记录不一致")
    return report


def read_private_archive(directory, as_of):
    """Read a trusted daily archive directly, without MCP transport limits.

    Replay and Site export need locally verified evidence, including archives
    with large private event logs. Neither returns this full JSON over MCP.
    """
    day = archive_day(as_of)
    directory = Path(directory).resolve()
    path = directory / "report.json"
    if directory.name != day or path.is_symlink():
        raise ValueError("SEPA 归档目录日期不一致或报告路径无效")
    return validate_archive(read_json(path), day)
