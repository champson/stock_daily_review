"""通过隐藏 stdin 接收 Site service token，派生写入授权；凭据不落盘。"""
import hashlib
import hmac
import json
import re
import sys
import urllib.request
import urllib.error
from urllib.parse import urlsplit
from pathlib import Path
from .analysis import validate_rows, LABELS
from .same_day import merge_same_day
from .mcp_client import NoRedirect


def derive_write_token(service_token):
    if not isinstance(service_token, str) or not service_token:
        raise ValueError("需要此 Site 的 service access token")
    return hmac.new(service_token.encode("utf-8"), b"stock-review:write:v1", hashlib.sha256).hexdigest()


MAX_REQUEST_BYTES = json.loads((Path(__file__).resolve().parents[1] / "config" / "report-limits.json").read_text())["max_request_bytes"]


def encode_report(report):
    payload = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_REQUEST_BYTES:
        raise ValueError("日报超出站点大小限制，未写入")
    return payload


def publish(url, token, report):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/") or not isinstance(token, str) or not token:
        raise ValueError("需要此 Site 的 HTTPS 地址与 service access token")
    if report.get("status") == "unavailable" or report.get("skipped"):
        raise ValueError("无有效行情或休市时，不写入报告")
    samples = 0
    for kind in LABELS:
        section = report["sections"][kind]
        valid, rejected = validate_rows(section["rows"], report["date"], kind)
        if rejected or section["sample_size"] != len(valid):
            raise ValueError("发布前行情校验失败")
        samples += len(valid)
    if not samples:
        raise ValueError("无有效行情时，不写入报告")
    # Sites 凭据只能发送给 get_site 返回的站点；拒绝所有重定向。
    opener = urllib.request.build_opener(NoRedirect())
    endpoint = url.rstrip("/") + "/api/reports"
    headers = {"OAI-Sites-Authorization": "Bearer " + token, "Accept": "application/json",
               "User-Agent": "stock-daily-review/1.0"}

    def read_current():
        request = urllib.request.Request(endpoint + "?date=" + report["date"], headers=headers)
        with opener.open(request, timeout=45) as response:
            return json.load(response)

    try:
        state = read_current()
        base = state["revision"]
        if not isinstance(base, str) or not re.fullmatch(r"none|[a-f0-9]{64}", base) or (
                state["report"] is None) != (base == "none"):
            raise ValueError("同日版本号无效")
        effective = merge_same_day(report, state["report"])
        write_headers = {**headers, "X-Review-Write-Token": derive_write_token(token),
                         "X-Review-Base": base, "Content-Type": "application/json"}
        request = urllib.request.Request(endpoint, encode_report(effective), write_headers, method="POST")
        with opener.open(request, timeout=45) as response:
            saved = json.load(response)["saved"]
        readback = read_current()
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            raise ValueError("同日报告出现并发更新或数据退化，请重新合并后发布") from None
        raise ValueError(f"Site HTTP {exc.code}；检查服务访问与 Cloud 网络策略") from None
    except urllib.error.URLError:
        raise ValueError("Site 连接失败") from None
    if readback["report"] != effective or readback.get("revision") != saved["sha256"]:
        raise ValueError("报告写入后读回不一致；保留存档并检查并发更新")
    if effective != report:
        report.clear()
        report.update(effective)
    return saved


def main():
    # 实际执行时用 exec_command(tty:true) 启动，然后用 write_stdin 发送输入。
    if sys.stdin.isatty():
        import termios
        attrs = termios.tcgetattr(sys.stdin.fileno())
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW, attrs)
    print("Ready for Site publishing JSON on stdin (input is hidden).", flush=True)
    try:
        options = json.loads(sys.stdin.readline())
        report = json.loads(Path(options["report_path"]).read_text())
        attempted_sepa = report.get("sepa", {}).get("status")
        saved = publish(options["url"], options["token"], report)
        if report.get("retained_from"):
            path = Path(options["report_path"])
            temporary = path.with_suffix(path.suffix + ".verified.tmp")
            temporary.write_bytes(encode_report(report))
            temporary.replace(path)
        print(json.dumps({"saved": saved, "verified": True, "retained_from": report.get("retained_from"),
                          "run_sepa": attempted_sepa, "published_sepa": report.get("sepa", {}).get("status")},
                         ensure_ascii=False))
        return 0
    except (ValueError, TypeError, KeyError, OSError) as exc:
        # Only fixed client-side messages. Never copy a server body or local path.
        message = str(exc)
        public = ("Site HTTP ", "Site 连接失败", "同日报告出现", "报告写入后读回不一致",
                  "发布前行情校验失败", "日报超出站点大小限制", "拒绝跨日期", "同日版本号无效")
        print("发布失败，" + (message if message.startswith(public) else "请核对报告格式、同日数据和站点授权。"),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
