"""Verified Shenzhen monthly archives and the annual TDX exchange holiday feed."""
import calendar
import hashlib
import json
import re
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

OFFICIAL_URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"
ARCHIVE_SOURCE = "深交所（官方月历归档）"
PACKAGED = Path(__file__).resolve().parents[1] / "config" / "calendars"
HOLIDAYS_URL = "https://www.tdx.com.cn/url/holiday/"
# Only pin a year after matching all four mainland markets against the HKEX
# mainland holiday list. Missing years must supply full SZSE months instead.
ANNUAL_SHA256 = {
    2027: "374bfdd592729679ba1d707ca08fbaca69c4e6170f2cc32893e2d95af4202028",
}


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("月历 JSON 包含重复字段")
        result[key] = value
    return result


def validated_month(rows, year, month):
    expected = {date(year, month, n).isoformat()
                for n in range(1, calendar.monthrange(year, month)[1] + 1)}
    if (not isinstance(rows, list) or len(rows) != len(expected)
            or any(not isinstance(r, dict) or type(r.get("is_open")) is not bool
                   or not isinstance(r.get("date"), str) or r["date"] not in expected for r in rows)
            or {r["date"] for r in rows} != expected):
        raise ValueError("官方月历日期缺失、重复、错月或开市标记异常")
    return sorted(rows, key=lambda r: r["date"])


def trusted_archive(path, year, month):
    """Same strict archive schema for market data, SEPA and TDX cross-checks."""
    label = f"{year:04d}-{month:02d}"
    with Path(path).open("rb") as stream:
        raw = stream.read(131_073)
    if len(raw) > 131_072:
        raise ValueError("官方月历归档超过大小限制")
    payload = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys)
    fields = {"version", "calendar_month", "source", "source_url", "fetched_at", "rows"}
    urls = (f"{OFFICIAL_URL}?month={label}", f"{OFFICIAL_URL}?month={year:04d}-{month}")
    if (not isinstance(payload, dict) or set(payload) != fields
            or type(payload["version"]) is not int or payload["version"] != 1
            or payload["calendar_month"] != label or payload["source"] != ARCHIVE_SOURCE
            or payload["source_url"] not in urls or not isinstance(payload["fetched_at"], str)
            or "T" not in payload["fetched_at"]):
        raise ValueError("官方归档 schema 或来源未通过核验")
    stamp = datetime.fromisoformat(payload["fetched_at"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("官方月历归档获取时间必须包含时区")
    rows = validated_month(payload["rows"], year, month)
    if any(set(row) != {"date", "is_open"} for row in rows):
        raise ValueError("官方月历归档逐日字段未通过 schema 核验")
    return {"rows": rows, "source": ARCHIVE_SOURCE,
            "source_url": payload["source_url"], "fetched_at": payload["fetched_at"],
            "warning": "使用已核验官方月历归档；此来源不是本次实时 MCP 获取。",
            "provenance": {"provider": "szse", "transport": "trusted_archive", "calendar_month": label,
                           "source_url": payload["source_url"], "fetched_at": payload["fetched_at"],
                           "archive_sha256": hashlib.sha256(raw).hexdigest()}}


class CalendarArchive:
    """Final fallback for months not imported into the selected work directory."""
    def __init__(self, directory):
        self.directory = directory

    def calendar_month(self, year, month):
        if not self.directory:
            raise ValueError("未配置官方月历归档")
        path = Path(self.directory) / f"{year:04d}-{month:02d}.json"
        return trusted_archive(path, year, month)


def _annual_reference(year):
    if year not in ANNUAL_SHA256:
        raise ValueError(f"{year} 年无核验过的年度休市归档")
    path = PACKAGED.parent / "tdx-calendars" / f"{year}.json"
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != ANNUAL_SHA256[year]:
        raise ValueError("年度休市归档未通过完整性校验")
    archive = json.loads(raw, object_pairs_hook=unique_keys)
    if (archive["year"] != year or archive["source"] != "TDX" or archive["source_url"] != HOLIDAYS_URL
            or archive["cross_check_url"] != "https://www.hkex.com.hk/News/HKEX-Calendar?sc_lang=en"
            or datetime.fromisoformat(archive["fetched_at"]).utcoffset() is None):
        raise ValueError("年度休市归档来源或年份无效")
    closed = frozenset(date.fromisoformat(d) for d in archive["holidays"])
    if (not closed or len(closed) != len(archive["holidays"])
            or any(d.year != year or d.weekday() >= 5 for d in closed)):
        raise ValueError("年度休市归档日期无效")
    return closed, archive


def _month_from_holidays(year, month, holidays):
    return [{"date": (day := date(year, month, n)).isoformat(),
             "is_open": day.weekday() < 5 and day not in holidays}
            for n in range(1, calendar.monthrange(year, month)[1] + 1)]


def archived_holiday_calendar(year, month):
    holidays, archive = _annual_reference(year)
    return {"rows": _month_from_holidays(year, month, holidays),
            "source": "通达信官方年度休市表（已与港交所内地假期表交叉核验的归档）",
            "source_url": HOLIDAYS_URL, "fetched_at": archive["fetched_at"],
            "warning": "使用已核验年度休市归档。",
            "provenance": {"cross_check_url": archive["cross_check_url"], "archive_sha256": ANNUAL_SHA256[year]}}


@lru_cache(maxsize=8)
def _verified_holidays(year):
    """Use immutable, independently verified daily flags, never infer a missing day."""
    if year in ANNUAL_SHA256:
        return _annual_reference(year)[0]
    reference = CalendarArchive(PACKAGED)
    closed = set()
    for month in range(1, 13):
        try:
            rows = reference.calendar_month(year, month)["rows"]
        except (OSError, ValueError, TypeError):
            raise ValueError(f"{year} 年官方逐日日历尚不完整，无法核验年度休市表") from None
        for row in rows:
            day = date.fromisoformat(row["date"])
            if day.weekday() < 5 and not row["is_open"]:
                closed.add(day)
            elif day.weekday() >= 5 and row["is_open"]:
                raise ValueError("官方逐日日历与年度休市表的周末口径不一致")
    return frozenset(closed)


def official_holiday_calendar(html, year, month):
    match = re.search(r'<textarea[^>]*id=["\']data["\'][^>]*>(.*?)</textarea>', html, re.S | re.I)
    if not match:
        raise ValueError("通达信官方休市表结构改变")
    holidays = set()
    for line in match.group(1).strip().splitlines():
        fields = line.strip().split("|")
        if not fields[0].startswith(str(year)):
            continue
        if len(fields) != 6:
            raise ValueError("年度休市表记录不完整")
        if fields[2] != "中国":
            continue
        if fields[5] != "1" or not all(m in fields[3] for m in ("深圳市场", "上海市场", "北京市场", "中金所")):
            raise ValueError("休市表的市场范围或休市类型不完整")
        if not re.fullmatch(r"[0-9]{8}", fields[0]) or not fields[1]:
            raise ValueError("官方休市表日期或节日名称无效")
        day = datetime.strptime(fields[0], "%Y%m%d").date()
        if day in holidays:
            raise ValueError("官方休市表日期重复")
        holidays.add(day)
    # Missing one date can leave every holiday name intact. Check every weekday
    # closure in the full year before deriving even one month from this feed.
    if not holidays or {d for d in holidays if d.weekday() < 5} != _verified_holidays(year):
        raise ValueError(f"{year} 年休市表尚不完整或与官方逐日日历不符，不能推断开市")
    return _month_from_holidays(year, month, holidays)
