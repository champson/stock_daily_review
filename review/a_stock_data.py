"""a-stock-data 的复盘适配器；保留上游源、日期、金额单位和覆盖限制。"""
import functools
import json
import math
import re
import urllib.request
from datetime import date, datetime, timedelta
from time import sleep
from zoneinfo import ZoneInfo

from .public_error import MarketDataError, public_error
from .vendor import astock as api
from .vendor import convertibles as cb_api
from .calendar import (CalendarArchive, HOLIDAYS_URL, OFFICIAL_URL, archived_holiday_calendar,
                       official_holiday_calendar, validated_month)
from .index_history_fallbacks import INDEX_MARKETS, fetch_index_history, fetch_jsl_equal_weight

REPOSITORY = "https://github.com/simonlin1212/a-stock-data"
REVISION = "29b07d2e37005b9fd568bca1262f6e572b5f9407"
CB_REVISION = "f21534946c42be3ad048ac938eecb1bad84cb8ab"
# 同日的期货和期权共用官方 CSV/XML，避免重复下载及不同版本混用。
api._cffex_daily_table = functools.lru_cache(maxsize=4)(api._cffex_daily_table)



def records(frame):
    # pandas 的缺失值不能作为 NaN 发布；JSON 往返保持标准 Python 类型。
    return json.loads(frame.to_json(orient="records", force_ascii=False, double_precision=10))


def normalize_package(row):
    return {"symbol": row["market"] + row["code"], "name": row["name"], "date": row["date"],
            "close": row["close"], "previous_close": row["prev_close"], "amount": row["amount"],
            "volume": row["volume"], "provider": "tdx_daily_package"}


class AStockData:
    def __init__(self, settings, *, package_cache_directory=None, calendar_fallback=None, report_day=None):
        self.settings = settings
        self.cache = {}
        self.package_cache_directory = package_cache_directory
        self.calendar_fallback = calendar_fallback or CalendarArchive(settings.get("calendar_archive_directory"))
        self.report_month = date.fromisoformat(report_day).replace(day=1) if report_day else None

    def prepare_daily_package(self, day):
        """Resolve one shared snapshot before computing any dependent section.

        Limit retries to the confirmed open day, not every historical anchor.
        Do not let each downstream consumer start its own round of retries.
        """
        error_key = ("package_error", day)
        self.cache.pop(error_key, None)
        for attempt, delay in enumerate((0, 1, 2), start=1):
            if delay:
                sleep(delay)
            try:
                self.package(day)
                return
            except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
                # Keep provider exceptions, URLs and local paths out of published diagnostics.
                reason = type(exc).__name__
                # The vendor wraps requests.HTTPError in RuntimeError.
                response = getattr(exc.__cause__ or exc, "response", None)
                status = getattr(response, "status_code", None)
                if isinstance(status, int):
                    reason = f"HTTP {status}"
                    if 400 <= status < 500 and status not in (404, 408, 429):
                        break
                if isinstance(exc, (TypeError, KeyError)):
                    break
        self.cache[error_key] = f"{day} 通达信盘后包未取得或未通过校验（尝试 {attempt} 次，{reason}）"

    def package(self, day):
        key = ("package", day)
        if key not in self.cache:
            if ("package_error", day) in self.cache:
                raise RuntimeError(self.cache[("package_error", day)])

            def load():
                rows = records(api.tdx_daily_package(day))
                if not rows or any(not isinstance(row, dict) or row.get("date") != day for row in rows):
                    raise MarketDataError("通达信盘后包为空或日期不一致")
                return rows

            if self.package_cache_directory is None:
                self.cache[key] = load()
            else:
                from .package_cache import historical_package
                self.cache[key] = historical_package(self.package_cache_directory, day, REVISION, load)
        return self.cache[key]

    def _szse_month(self, year, month):
        return {"rows": validated_month(records(api.trading_calendar(year, month)), year, month),
                "source": "a-stock-data / 深交所", "source_url": OFFICIAL_URL,
                "fetched_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()}

    def _tdx_month(self, year, month):
        key = ("official_holidays_html",)
        if key not in self.cache:
            with urllib.request.urlopen(HOLIDAYS_URL, timeout=30) as response:
                self.cache[key] = response.read(500_000).decode("gb18030")
        rows = official_holiday_calendar(self.cache[key], year, month)
        return {"rows": validated_month(rows, year, month),
                "source": "通达信官方休市表（备选）", "source_url": HOLIDAYS_URL,
                "fetched_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()}

    def calendar_month(self, year, month):
        """Cache verified full months and share their original proofs across sections."""
        key = ("calendar_month", year, month)
        error_key = ("calendar_month_error", year, month)
        if key in self.cache:
            return self.cache[key]
        if error_key in self.cache:
            raise MarketDataError(self.cache[error_key])
        sources = [("深交所在线月历", self._szse_month)]
        if self.settings.get("tdx_official_calendar_fallback"):
            sources.append(("通达信休市表", self._tdx_month))
            # Avoid a year of live calls for completed EMA and RS history.
            historical = self.report_month is not None and date(year, month, 1) < self.report_month
            sources.insert(0 if historical else len(sources),
                           ("深交所月历归档", self.calendar_fallback.calendar_month))
            sources.append(("年度休市归档", archived_holiday_calendar))
        failures = []
        for label, provider in sources:
            try:
                result = provider(year, month)
            except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
                failures.append(f"{label}不可用（{type(exc).__name__}）")
                continue
            messages = failures + ([result["warning"]] if result.get("warning") else [])
            self.cache[key] = dict(result, warning="；".join(messages) or None)
            return self.cache[key]
        self.cache[error_key] = f"{year:04d}-{month:02d} 官方月历不可用：" + "；".join(failures)
        raise MarketDataError(self.cache[error_key])

    def calendar(self, day):
        parsed = date.fromisoformat(day)
        month = self.calendar_month(parsed.year, parsed.month)
        matched = next(r for r in month["rows"] if r["date"] == day)
        return {"date": day, "open": matched["is_open"],
                **{k: month[k] for k in ("source", "source_url", "warning", "fetched_at")}}

    def calendar_basis(self, day):
        """证明区间基准日及最近25个交易日；任一缺失都保留为未知。"""
        parsed = date.fromisoformat(day)
        used, issues = {}, []

        def is_open(cursor):
            key = (cursor.year, cursor.month)
            if key not in used:
                used[key] = self.calendar_month(*key)
            return next(r["is_open"] for r in used[key]["rows"] if r["date"] == cursor.isoformat())

        cutoffs = {"year": date(parsed.year, 1, 1), "month": parsed.replace(day=1),
                   "week": parsed - timedelta(days=parsed.weekday())}
        anchors = dict.fromkeys(cutoffs)
        for period, cutoff in cutoffs.items():
            try:
                for offset in range(1, 21):
                    cursor = cutoff - timedelta(days=offset)
                    if is_open(cursor):
                        anchors[period] = cursor.isoformat()
                        break
                if anchors[period] is None:
                    issues.append(f"{period} 基准日前20个自然日未找到经官方日历确认的开市日。")
            except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
                issues.append(f"{period} 基准日未核验：{public_error(exc)}")

        bias_dates = []
        try:
            if not is_open(parsed):
                raise MarketDataError("报告日不是官方开市日")
            for offset in range(65):
                cursor = parsed - timedelta(days=offset)
                if is_open(cursor):
                    bias_dates.append(cursor.isoformat())
                if len(bias_dates) == 25:
                    break
            if len(bias_dates) != 25:
                raise MarketDataError("最近65个自然日不足25个经官方确认的交易日")
            bias_dates.reverse()
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            bias_dates = []
            issues.append(f"BIAS25 交易日序列未核验：{public_error(exc)}")
        sources = [{"dataset": "calendar_basis", "calendar_month": f"{year:04d}-{month:02d}",
                    **{k: value[k] for k in ("source", "source_url", "fetched_at")}}
                   for (year, month), value in sorted(used.items())]
        issues.extend(value["warning"] for value in used.values() if value["warning"])
        return {"date": day, "anchors": anchors, "bias25_dates": bias_dates,
                "observations": list(dict.fromkeys(issues)), "provenance": sources}

    def collect(self, kind, day):
        return getattr(self, kind)(day)

    def stocks(self, day):
        package = self.package(day)
        prefixes = {"sh": ("600", "601", "603", "605", "688", "689"),
                    "sz": ("000", "001", "002", "003", "300", "301"), "bj": ("920",)}
        rows = [normalize_package(r) for r in package if r["code"].startswith(prefixes[r["market"]])
                and r["volume"] > 0 and r["amount"] > 0]
        # Keep the same accepted current universe that build_report() will use;
        # a malformed auxiliary field must not re-enter via period prices.
        from .analysis import validate_rows
        self.cache[("stocks", day)] = validate_rows(rows, day, "stocks")[0]
        return {"rows": rows, "complete": False, "partial": True,
                "observations": ["样本来自盘后包按 A 股号段筛选的有成交证券；未核对交易所上市名册，不标记为全市场。",
                                 "个股行业分类尚未接入；行业强弱另按中证全指行业观察指数展示，不是个股等权分组。"],
                "provenance": self.provenance("stocks", package)}

    def indices(self, day):
        rows, issues, sources = [], [], []
        try:
            snapshot = {(r["market"] + r["code"]): r for r in self.package(day)}
        except (RuntimeError, ValueError, OSError) as exc:
            snapshot = {}
            issues.append(f"盘后包成交额未取得：{type(exc).__name__}")
        for item in self.settings["indices"]:
            symbol = item["symbol"]
            quote = snapshot.get(item.get("package_symbol", symbol))
            try:
                start = f"{date.fromisoformat(day).year - 1}-12-01"
                provider, price_basis, volume_unit = "tencent", "腾讯不复权指数日线", "手"
                try:
                    history = [r for r in records(api.tencent_kline(symbol, adjust="", start=start, end=day, count=320)) if r["date"] <= day]
                    if not history or history[-1]["date"] != day:
                        raise MarketDataError("指数历史未覆盖请求日期")
                except (RuntimeError, ValueError, OSError):
                    if symbol not in INDEX_MARKETS:
                        raise
                    fallback = fetch_index_history(symbol, start, day)
                    history = fallback["rows"]
                    provider, price_basis, volume_unit = "eastmoney", fallback["price_basis"], fallback["volume_unit"]
                close = history[-1]["close"]
                if quote and abs(quote["close"] - close) > 0.011:
                    raise MarketDataError("指数历史与盘后包收盘价不一致")
                previous_close = quote["prev_close"] if quote else None
                if not quote:
                    try:
                        if not self.calendar(day)["open"]:
                            raise MarketDataError("报告日未获官方日历确认为开市日")
                        previous = None
                        for offset in range(1, 21):
                            candidate = (date.fromisoformat(day) - timedelta(days=offset)).isoformat()
                            calendar = self.calendar(candidate)
                            if calendar["open"]:
                                previous = calendar
                                break
                        if previous is None:
                            raise MarketDataError("未取得官方前交易日")
                        previous_close = next((r["close"] for r in history if r["date"] == previous["date"]), None)
                        sources.append({"dataset": "indices_previous_calendar", **previous})
                        if previous_close is None:
                            raise MarketDataError("历史缺少官方前交易日 " + previous["date"])
                    except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
                        issues.append(f"{symbol} 当日收益留空：{public_error(exc)}")
                row = {"symbol": symbol, "name": item["name"], "date": day, "close": close,
                       "previous_close": previous_close,
                       "amount": quote["amount"] if quote else None, "provider": provider,
                       "price_basis": price_basis, "volume_unit": volume_unit,
                       "history": [{"date": r["date"], "close": r["close"],
                                    "volume": r.get("volume") if self._nonnegative(r.get("volume")) else None}
                                   for r in history]}
                rows.append(row)
                sources.extend(self.provenance("indices", history) if provider == "tencent"
                               else self.external_provenance("indices", history))
            except (RuntimeError, ValueError, OSError) as exc:
                issues.append(f"{symbol}：{public_error(exc)}")
                # 北交所腾讯历史接口明确不支持；仅有同日盘后报价时保留日涨跌幅。
                # 其他指数出现跨源价差时不回退，以免掩盖相互矛盾的收盘价。
                if symbol.startswith("bj") and quote and quote.get("date") == day:
                    row = normalize_package(quote)
                    row.update(symbol=symbol, name=item["name"], price_basis="通达信当日指数收盘；历史缺失")
                    rows.append(row)
                    sources.extend(self.provenance("indices", [quote]))
        self.cache[("indices", day)] = rows
        return {"rows": rows, "complete": False, "partial": bool(issues),
                "observations": issues + ["指数均线使用同口径历史收盘；历史成交额未取得，不计算五日成交额比。"],
                "provenance": sources}

    def market_data(self, day):
        """附加统计源不改变五个主模块；失败留空，不能阻止已有复盘。"""
        try:
            convertibles = self.convertibles(day)
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            convertibles = {"status": "unavailable", "sample_size": 0, "rows": [],
                            "universe_complete": False, "provenance": [],
                            "observations": [f"可转债及正股映射未取得：{public_error(exc)}"]}
        try:
            basis = self.calendar_basis(day)
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            basis = {"date": day, "anchors": {"year": None, "month": None, "week": None},
                     "bias25_dates": [], "provenance": [],
                     "observations": [f"区间统计交易日历未取得：{public_error(exc)}"]}
        try:
            sectors = self.sector_indices(day)
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            configured = self.settings.get("sector_indices", [])
            sectors = {"status": "unavailable", "date": day, "label": "中证全指行业观察指数",
                       "configured_count": len(configured) if isinstance(configured, list) else 0,
                       "sample_size": 0, "previous_trading_date": None,
                       "universe_complete": False, "rows": [], "provenance": [],
                       "observations": [f"行业观察指数未取得：{public_error(exc)}"]}
        try:
            periods = self.period_prices(day, basis, convertibles)
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            from .period_data import empty_period_prices
            periods = empty_period_prices(day, basis, f"跨期价格未取得：{public_error(exc)}")
        result = {"convertibles": convertibles, "calendar_basis": basis, "sector_indices": sectors,
                  "period_prices": periods, "special_indices": self.special_indices(day, basis)}
        if self.settings.get("sector_board"):
            from .sector_board import collect_sector_board, empty_board
            try:
                result["sector_board"] = collect_sector_board(self, day)
            except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
                result["sector_board"] = empty_board(day, f"板块观察未取得：{public_error(exc)}")
        return result

    def special_indices(self, day, basis):
        """具名发布者指数；不把样本收益的平均数冒充指数收益。"""
        result = {"date": day, "status": "unavailable", "sample_size": 0,
                  "rows": [], "observations": [], "provenance": [], "errors": []}
        if "jisilu_convertible_equal_weight" not in self.settings.get("special_indices", []):
            return result
        key = "special_convertible_equal_weight"
        try:
            start = f"{date.fromisoformat(day).year - 1}-12-01"
            source = fetch_jsl_equal_weight(start, day)
            history = source["rows"]
            # Require the preceding official open day for daily returns rather
            # than treating a gap in the source as one trading day.
            verified = basis.get("bias25_dates", [])
            previous = verified[-2] if len(verified) >= 2 and verified[-1] == day else None
            previous_close = next((r["close"] for r in history if r["date"] == previous), None)
            row = {"matrix_key": key, "symbol": "jsl_cb_equal_weight", "name": source["name"],
                   "date": day, "close": history[-1]["close"], "previous_close": previous_close,
                   "price_basis": source["price_basis"], "provider": "jisilu",
                   "history": [{"date": r["date"], "close": r["close"]} for r in history]}
            result.update(status="partial", sample_size=1, rows=[row],
                          provenance=self.external_provenance("special_indices", history))
            result["observations"].append("使用集思录发布的转债等权指数点位；不是同花顺正股等权或转债样本均值。")
            if previous_close is None:
                result["observations"].append("前一官方交易日点位未核验，当日收益留空。")
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            message = f"集思录转债等权未取得：{public_error(exc)}"
            result["observations"].append(message)
            result["errors"].append({"matrix_key": key, "message": message, "category": "source_failed"})
        return result

    def period_prices(self, day, basis, convertibles):
        from .period_data import collect_period_prices
        # The main collector already called stocks(); reuse exactly those current
        # candidates rather than fetching or fabricating another universe.
        stocks = self.cache.get(("stocks", day), [])
        bonds = convertibles.get("rows", []) if isinstance(convertibles, dict) else []
        return collect_period_prices(self, day, basis, stocks, bonds)

    def sector_indices(self, day):
        """按报告日及官方前交易日收盘比较行业指数，不依赖个股分类。"""
        parsed = date.fromisoformat(day)
        configured = self.settings.get("sector_indices", [])
        if not isinstance(configured, list):
            raise MarketDataError("行业观察指数配置必须为数组")
        symbols = set()
        for item in configured:
            if (not isinstance(item, dict) or not isinstance(item.get("symbol"), str)
                    or not re.fullmatch(r"sh\d{6}", item["symbol"])
                    or not isinstance(item.get("name"), str) or not item["name"]
                    or item["symbol"] in symbols):
                raise MarketDataError("行业观察指数配置代码、名称无效或重复")
            symbols.add(item["symbol"])
        result = {"status": "unavailable", "date": day, "label": "中证全指行业观察指数",
                  "configured_count": len(configured), "sample_size": 0, "universe_complete": False,
                  "previous_trading_date": None, "rows": [], "provenance": [],
                  "observations": ["使用配置的中证全指行业指数观察池，金融地产为合并指数；不代表现行全部一级行业或概念板块。",
                                   "涨跌幅为行业指数收盘相对官方前交易日收盘的价格涨幅，不是个股样本等权平均。"]}
        if not configured:
            result["observations"].append("行业指数观察池尚未配置。")
            return result
        try:
            current_calendar = self.calendar(day)
            if not current_calendar["open"]:
                raise MarketDataError("行业指数报告日未获官方日历确认为开市日")
            previous = None
            for offset in range(1, 21):
                candidate = (parsed - timedelta(days=offset)).isoformat()
                calendar = self.calendar(candidate)
                if calendar["open"]:
                    previous = calendar
                    break
            if previous is None:
                raise MarketDataError("前20个自然日内未找到官方日历确认的前交易日")
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            result["observations"].append(f"行业指数交易日历未取得：{public_error(exc)}")
            return result
        previous_date = previous["date"]
        result["previous_trading_date"] = previous_date
        for calendar in (current_calendar, previous):
            result["provenance"].append({"dataset": "sector_indices_calendar", "date": calendar["date"],
                                         **{k: calendar[k] for k in ("source", "source_url", "fetched_at")}})
        start = (parsed - timedelta(days=30)).isoformat()
        for item in configured:
            symbol = item["symbol"]
            try:
                history = records(api.tencent_kline(symbol, adjust="", start=start, end=day, count=40))
                last_date = ""
                for quote in history:
                    stamp = quote.get("date")
                    if (not isinstance(stamp, str) or date.fromisoformat(stamp).isoformat() != stamp
                            or stamp < start or stamp > day or stamp <= last_date
                            or not self._positive(quote.get("close"))):
                        raise MarketDataError("行业指数历史日期越界、乱序、重复或收盘价无效")
                    last_date = stamp
                if not history or last_date != day:
                    raise MarketDataError("行业指数历史没有覆盖报告日")
                anchor = next((r for r in history if r["date"] == previous_date), None)
                if anchor is None:
                    raise MarketDataError(f"行业指数缺少官方前交易日 {previous_date} 的收盘价")
                close, previous_close = history[-1]["close"], anchor["close"]
                change = (close / previous_close - 1) * 100
                if not math.isfinite(change):
                    raise MarketDataError("行业指数涨跌幅超出有效数值范围")
                result["provenance"].extend(self.provenance("sector_indices", history))
                result["rows"].append({"symbol": symbol, "name": item["name"], "date": day,
                                       "close": close, "previous_close": previous_close,
                                       "previous_date": previous_date, "change_pct": change,
                                       "provider": "tencent", "price_basis": "腾讯不复权行业指数日线"})
            except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
                result["observations"].append(f"{symbol}：{public_error(exc)}")
        result["rows"].sort(key=lambda row: row["change_pct"], reverse=True)
        result["sample_size"] = len(result["rows"])
        if result["sample_size"]:
            result["status"] = "available" if result["sample_size"] == len(configured) else "partial"
        result["observations"].append(f"报告日 {day}，前交易日 {previous_date}；取得 {result['sample_size']} / {len(configured)} 个观察指数。")
        return result

    def convertibles(self, day):
        # 映射主表可能有当前价格，历史回填只能用报告日的报价包。
        mapping = records(cb_api.convertible_bonds(include_delisted=True))
        package = {(r["market"] + r["code"]): r for r in self.package(day)}
        rows, eligible, unmatched, uncertain = [], 0, 0, 0
        seen = set()
        for item in mapping:
            code, stock = item.get("code"), item.get("stock_code")
            if not isinstance(code, str) or not re.fullmatch(r"(?:11|12)\d{4}", code):
                continue
            listing, delist = item.get("listing_date"), item.get("delist_date")
            if (not listing or item.get("status") == "unknown"
                    or (item.get("status") == "delisted" and not delist)):
                uncertain += 1
                continue
            # 不依赖主表按今天生成的 status；历史上已上市且尚未摘牌才纳入。
            if listing > day or (delist and delist <= day):
                continue
            if not isinstance(stock, str) or not re.fullmatch(r"(?:60[0135]|68[89]|00[0123]|30[01])\d{3}", stock):
                uncertain += 1
                continue
            symbol = ("sh" if code.startswith("11") else "sz") + code
            if symbol in seen:
                raise MarketDataError("可转债映射代码重复")
            seen.add(symbol)
            eligible += 1
            quote = package.get(symbol)
            if (not quote or quote.get("date") != day or not self._positive(quote.get("close"))
                    or not self._positive(quote.get("prev_close")) or not self._positive(quote.get("volume"))):
                unmatched += 1
                continue
            row = normalize_package(quote)
            row.update(underlying_symbol=("sh" if stock.startswith(("6", "9")) else "sz") + stock,
                       listing_date=listing, delist_date=delist, price_basis="通达信转债收盘报价（全价）；收益未另计已支付票息现金流及再投资")
            rows.append(row)
        source = self.provenance("convertibles", list(package.values()))
        source.extend(self.provenance("convertible_mapping", mapping, revision=CB_REVISION))
        return {"status": "partial" if rows else "unavailable", "sample_size": len(rows),
                "rows": rows, "universe_complete": False, "eligible_mapping_count": eligible,
                "missing_quote_count": unmatched, "uncertain_mapping_count": uncertain,
                "mapping_filter_date": day, "provenance": source,
                "observations": ["转债使用报告日通达信盘后包收盘报价，仅纳入可验证上市、未摘牌且有成交的样本；收益未另计已支付票息现金流及再投资。",
                                 "正股由转债映射去重；仅统计同日 A 股样本中可取得的正股。",
                                 "映射来自当前东财全表（含已摘牌）；不是历史时点名册，历史覆盖完整性未经核验。",
                                 f"可识别在市转债 {eligible} 只，缺少有效当日报价 {unmatched} 只，上市/摘牌或正股映射不明 {uncertain} 只。",
                                 "跨期统计使用独立的官方锚点价格及正股除权校验；各周期覆盖见跨期价格说明。"]}

    @staticmethod
    def _positive(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0

    @staticmethod
    def _nonnegative(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0

    def etfs(self, day):
        package = self.package(day)
        watchlist = set(self.settings["etfs"])
        rows = [normalize_package(r) for r in package if r["market"] + r["code"] in watchlist and r["volume"] > 0]
        return {"rows": rows, "complete": False, "partial": True,
                "observations": [f"ETF 仅覆盖配置的 {len(watchlist)} 只观察标的，不代表全部 ETF。",
                                 "未取得同日 NAV，折溢价留空；不从成交额推断资金流。"],
                "provenance": self.provenance("etfs", package)}

    def futures(self, day):
        raw = records(api.futures_daily(day, "CFFEX"))
        spot = {r["symbol"]: r for r in self.cache.get(("indices", day), [])}
        mapping = {"IF": "sh000300", "IH": "sh000016", "IC": "sh000905", "IM": "sh000852"}
        rows = []
        for r in raw:
            if r["product"] not in mapping or not r["close"]:
                continue
            index = spot.get(mapping[r["product"]])
            rows.append({"symbol": r["symbol"], "name": r["symbol"], "date": r["date"], "close": r["close"],
                         "previous_settlement": r["pre_settle"], "settlement": r["settle"], "volume": r["volume"],
                         "open_interest": r["open_interest"], "amount": r["turnover_10k"] * 10000 if r["turnover_10k"] is not None else None,
                         "spot": index["close"] if index else None, "spot_date": day if index else None, "provider": "cffex"})
        return {"rows": rows, "complete": True, "observations": ["中金所 IF/IH/IC/IM 合约；官方 CSV 与 XML 核对日期、收盘、成交量和持仓。"],
                "provenance": self.provenance("futures", raw)}

    def options(self, day):
        raw = records(api.options_daily(day, "CFFEX"))
        mapping = {"IO": "sh000300", "HO": "sh000016", "MO": "sh000852"}
        rows = []
        for r in raw:
            prefix = r["series"][:2]
            if prefix not in mapping or r["close"] is None:
                continue
            rows.append({"symbol": r["symbol"], "name": r["symbol"], "date": r["date"], "close": r["close"],
                         "previous_close": None, "volume": r["volume"], "open_interest": r["open_interest"],
                         "underlying": mapping[prefix], "series": r["series"], "expiry": None,
                         "option_type": {"C": "call", "P": "put"}[r["option_type"]], "strike": r["strike"],
                         "implied_volatility": None, "provider": "cffex"})
        return {"rows": rows, "complete": False, "partial": True,
                "observations": ["当前覆盖中金所指数期权，ETF 期权链尚未验收。",
                                 "官方文件没有到期日和 IV；到期日未核实，不计算 PCR，不推算 IV。"],
                "provenance": self.provenance("options", raw)}

    @staticmethod
    def external_provenance(kind, rows):
        unique = {(r["source"], r["source_url"], r["fetched_at"]) for r in rows}
        return [{"dataset": kind, "source": p, "provider": p, "source_url": u,
                 "fetched_at": t} for p, u, t in sorted(unique)]

    @staticmethod
    def provenance(kind, rows, revision=REVISION):
        unique = {(r["source"], r["source_url"], r["fetched_at"]) for r in rows}
        return [{"dataset": kind, "source": "a-stock-data", "provider": p, "source_url": u,
                 "fetched_at": t, "repository": REPOSITORY, "revision": revision} for p, u, t in sorted(unique)]
