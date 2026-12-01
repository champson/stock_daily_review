"""Private, bounded cache of validated historical TDX packets, never live data."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from datetime import date, datetime, timedelta
import warnings
from zoneinfo import ZoneInfo

MAX_BYTES = 64 * 1024 * 1024
MAX_AGE = timedelta(days=7)
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _encoded(rows):
    return json.dumps(rows, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode()


def _validate(rows, day, now):
    if not isinstance(rows, list) or not rows:
        raise ValueError("历史日包为空或格式无效")
    expected = "https://www.tdx.com.cn/products/data/data/g4day/" + day.replace("-", "") + ".zip"
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or row.get("date") != day
                or row.get("market") not in ("sh", "sz", "bj")
                or not isinstance(row.get("code"), str) or not re.fullmatch(r"\d{6}", row["code"])
                or row.get("source_url") != expected):
            raise ValueError("历史日包日期、代码或官方来源不符")
        key = (row["market"], row["code"])
        if key in seen:
            raise ValueError("历史日包证券代码重复")
        seen.add(key)
        stamp = datetime.fromisoformat(row["fetched_at"])
        if (stamp.tzinfo is None or stamp > now + timedelta(minutes=5)
                or stamp.astimezone(SHANGHAI).date() < date.fromisoformat(day)):
            raise ValueError("历史日包获取时间无效")
        for field in ("open", "high", "low", "close", "prev_close", "amount", "volume"):
            value = row.get(field)
            if ((field == "close" or value is not None)
                    and (not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value))):
                raise ValueError("历史日包价格或数量不是有限数")


def historical_package(directory, day, revision, loader, *, now=None):
    now = now or datetime.now(SHANGHAI)
    if (not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
            or date.fromisoformat(day).isoformat() != day or now.tzinfo is None):
        raise ValueError("日包缓存日期或时区无效")
    # A new run must fetch today's packet again, even if an older file exists.
    if day >= now.astimezone(SHANGHAI).date().isoformat():
        return loader()
    root = Path(directory).resolve()
    project = Path(__file__).resolve().parents[1]
    if any(root == p or p in root.parents for p in (project / "public", project / "dist", project / ".git")):
        raise ValueError("日包缓存必须位于私有目录")
    path = root / (day + ".json")
    try:
        if path.is_symlink() or path.stat().st_size > MAX_BYTES:
            raise ValueError("日包缓存文件无效")
        cached = json.loads(path.read_bytes())
        stamp = datetime.fromisoformat(cached["cached_at"])
        if (cached["version"] != 1 or cached["date"] != day or cached["revision"] != revision
                or stamp.tzinfo is None or not timedelta(0) <= now - stamp <= MAX_AGE
                or cached["count"] != len(cached["rows"])
                or hashlib.sha256(_encoded(cached["rows"])).hexdigest() != cached["sha256"]):
            raise ValueError("日包缓存校验失败或已过期")
        _validate(cached["rows"], day, now)
        return cached["rows"]
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass  # Refetch the exact date; a corrupt cache is never an empty packet.
    rows = loader()
    _validate(rows, day, now)
    payload = _encoded({"version": 1, "date": day, "revision": revision,
                        "cached_at": now.isoformat(), "count": len(rows),
                        "sha256": hashlib.sha256(_encoded(rows)).hexdigest(), "rows": rows})
    temporary = None
    try:
        if len(payload) > MAX_BYTES:
            raise OSError("日包超过缓存大小限制")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root.chmod(0o700)
        fd, temporary = tempfile.mkstemp(prefix=".packet-", dir=root)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        os.replace(temporary, path)
    except OSError:
        warnings.warn("历史日包缓存无法写入，本次继续使用已验证的实际数据。", RuntimeWarning)
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
    return rows
