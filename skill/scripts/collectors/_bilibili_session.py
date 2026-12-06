"""B站公开账号采集适配器（P0）。

仅用标准库（subprocess 调 curl / json / hashlib）访问 *.bilibili.com 公开接口。
实现统一适配器接口：supports / check_access / collect_profile /
collect_post_list / collect_post_detail / collect_comments。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import urllib.parse
from functools import reduce
from typing import Any, Callable

from ._constants import (
    BILIBILI_DYNAMIC_STATUSES,
    PUBLIC_ALL_DEFAULT_MAX_ITEMS,
    PUBLIC_LIMIT_DEFAULT,
    STOP_ACCESS_RESTRICTED,
    STOP_ACCOUNT_UNAVAILABLE,
    STOP_INTERNAL,
    STOP_LOGIN,
    STOP_NO_PUBLIC_CONTENT,
    STOP_PARSER_FAILED,
    STOP_RATE_LIMITED,
    STOP_UNSUPPORTED,
    STOP_VERIFICATION,
    validate_public_all_budgets,
    validate_public_all_max_items,
    validate_public_limit,
)
from ._utils import (
    extract_hashtags as _extract_hashtags,
    in_date_range,
    now_iso as _now_iso,
    parse_int as _int,
    ts_to_iso as _to_iso,
    visibility_map,
)
from .base import BaseCollector, CollectorError
from .url_policy import canonical_item_url

API = "https://api.bilibili.com"
WEB = "https://space.bilibili.com"
VIDEO = "https://www.bilibili.com/video/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

STOP_COMMENTS_UNAVAILABLE = "COMMENTS_UNAVAILABLE"

# 安全诊断码只描述内部阶段，不包含端点参数、账号 ID、响应正文或异常文本。
DIAG_MEDIALIST_DISCOVERY = "BILIBILI_MEDIALIST_DISCOVERY"
DIAG_PINNED_DISCOVERY = "BILIBILI_PINNED_DISCOVERY"
DIAG_ARC_DISCOVERY = "BILIBILI_ARC_DISCOVERY"
DIAG_SEARCH_DISCOVERY = "BILIBILI_SEARCH_DISCOVERY"
DIAG_DYNAMIC_DISCOVERY = "BILIBILI_DYNAMIC_DISCOVERY"
DIAG_VIEW_DETAIL = "BILIBILI_VIEW_DETAIL"
DIAG_TAG_ENRICHMENT = "BILIBILI_TAG_ENRICHMENT"
DIAG_PROFILE_ACCESS = "BILIBILI_PROFILE_ACCESS"

# WBI 置换表（bilibili-api-collect 项目权威值，长度 64，元素 0-63）
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43,
    5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16,
    24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59,
    6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

# 这些业务码都是平台已明确返回的保护响应，绝不是传输层瞬态失败。
PLATFORM_PROTECTION_CODES = {-412, -799, -403, -400, -401, -352, -101}
PLATFORM_PROTECTION_REASONS = {
    STOP_LOGIN,
    STOP_VERIFICATION,
    STOP_ACCESS_RESTRICTED,
    STOP_RATE_LIMITED,
}
WEB_LOCATION_SPACE = "333.1007"
WEB_LOCATION_ARC = "333.1387"

TYPENAME_MAP = {
    17: "单机游戏", 21: "日常", 25: "MMD·3D", 28: "原创音乐", 31: "翻唱",
    65: "网络游戏", 95: "数码", 138: "搞笑", 171: "电子竞技", 172: "手机游戏",
    212: "美食侦探", 218: "喵星人", 249: "足球", 250: "出行",
}


class BilibiliError(CollectorError):
    """采集错误，携带 stop_reason 供上层决策（不绕过、如实上抛）。"""

    def __init__(
        self,
        stop_reason: str,
        message: str,
        raw: Any = None,
        partial_posts: list[dict] | None = None,
        partial_entries: list[dict] | None = None,
        diagnostic_code: str | None = None,
        platform_response_code: int | None = None,
    ):
        super().__init__(message)
        self.stop_reason = stop_reason
        self.message = message
        self.raw = raw
        self.partial_posts = list(partial_posts or [])
        self.partial_entries = list(partial_entries or [])
        self.diagnostic_code = diagnostic_code
        self.platform_response_code = platform_response_code


class _TransportError(BilibiliError):
    """没有收到平台响应的本地传输失败；最多以同一身份重试一次。"""


def get_mixin_key(orig: str) -> str:
    """对 img_key+sub_key(64字符) 按置换表重排并截断为 32 字符。"""
    return reduce(lambda s, i: s + orig[i], MIXIN_KEY_ENC_TAB, "")[:32]


def enc_wbi(params: dict, img_key: str, sub_key: str) -> dict:
    """为请求参数生成 w_rid / wts（WBI 签名）。"""
    mixin_key = get_mixin_key(img_key + sub_key)
    params = dict(params)
    params["wts"] = str(round(time.time()))
    params = dict(sorted(params.items()))
    params = {
        k: "".join(c for c in str(v) if c not in "!'()*")
        for k, v in params.items()
    }
    query = urllib.parse.urlencode(params)
    params["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return params


def _stop_reason_for_code(code: Any) -> str:
    return {
        -412: STOP_ACCESS_RESTRICTED,
        -799: STOP_RATE_LIMITED,
        -401: STOP_VERIFICATION,
        -352: STOP_VERIFICATION,
        -403: STOP_ACCESS_RESTRICTED,
        -404: STOP_ACCOUNT_UNAVAILABLE,
        -400: STOP_ACCESS_RESTRICTED,
        -101: STOP_ACCESS_RESTRICTED,
    }.get(code, STOP_ACCESS_RESTRICTED)


def _backoff(attempt: int) -> float:
    return min(30.0, 3.0 * (2 ** attempt))


def _is_platform_protection(error: BilibiliError) -> bool:
    return error.stop_reason in PLATFORM_PROTECTION_REASONS


def _set_diagnostic(error: BilibiliError, code: str) -> BilibiliError:
    """Attach a fixed safe substage without replacing an earlier diagnosis."""
    if not getattr(error, "diagnostic_code", None):
        error.diagnostic_code = code
    return error


def _discovery_ledger(
    *, terminal: bool, pages: int, posts: int, stop_condition: str
) -> dict[str, Any]:
    return {
        "terminal_page_observed": terminal,
        "observed_page_count": pages,
        "observed_post_count": posts,
        "stop_condition": stop_condition,
    }


def _dynamic_ledger(*, terminal: bool, stop_condition: str) -> dict[str, Any]:
    return {
        "dynamic_terminal_page_observed": terminal,
        "dynamic_stop_condition": stop_condition,
    }


# --------------------------------------------------------------------------
# HTTP 会话（curl 传输层）
# --------------------------------------------------------------------------
class Session:
    def __init__(
        self,
        timeout: int = 10,
        min_interval: float = 1.2,
        browser_fallback: bool | None = None,
        cookie_records: tuple[dict[str, Any], ...] = (),
    ):
        self.cookies: dict[str, str] = {
            record["name"]: record["value"] for record in cookie_records
        }
        self.timeout = timeout
        _env_interval = os.environ.get("BILIBILI_MIN_INTERVAL")
        if _env_interval is not None:
            try:
                _v = float(_env_interval)
                if 0 < _v <= 30:
                    min_interval = _v
            except ValueError:
                pass
        self.min_interval = min_interval
        self._last = 0.0
        self._wbi: tuple[str, str] | None = None
        self._blocked_reason: str | None = None
        self._blocked_platform_response_code: int | None = None
        self._buvid_initialized = False
        self._buvid_established = False
        self._discovery_coverage: dict[str, Any] = {}
        self._dynamic_discovery_coverage: dict[str, Any] = {}
        self._browser_fallback = (
            os.environ.get("BILIBILI_BROWSER_FALLBACK") == "1"
            if browser_fallback is None
            else bool(browser_fallback)
        )

    def get_discovery_coverage(self) -> dict[str, Any]:
        """Return pagination facts from the most recent regular discovery."""
        return dict(self._discovery_coverage)

    def get_dynamic_discovery_coverage(self) -> dict[str, Any]:
        """Return terminal evidence for the most recent dynamic discovery."""
        return dict(self._dynamic_discovery_coverage)

    def _throttle(self) -> None:
        gap = self.min_interval - (time.time() - self._last)
        if gap > 0:
            time.sleep(gap)
        self._last = time.time()

    def _curl(self, url: str, referer: str) -> str:
        """用 curl 取响应体（argv 列表，无 shell 插值，避免注入）。"""
        self._throttle()
        cookie = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        cmd = [
            "curl", "-q", "-sS", "--compressed",
            "--max-time", str(self.timeout),
            "-A", UA,
            "-H", f"Referer: {referer}",
            "-H", "Accept: application/json, text/plain, */*",
            "-H", "Accept-Language: zh-CN,zh;q=0.9",
            "-H", "Origin: https://space.bilibili.com",
            "-H", "Sec-Fetch-Dest: empty",
            "-H", "Sec-Fetch-Mode: cors",
            "-H", "Sec-Fetch-Site: cross-site",
        ]
        stdin_kwargs = {}
        if cookie:
            if any(ord(char) < 0x20 or ord(char) == 0x7F for char in cookie):
                raise _TransportError(STOP_INTERNAL, "B站请求传输失败")
            quoted_cookie = cookie.replace("\\", "\\\\").replace('"', '\\"')
            stdin_kwargs["input"] = f'cookie = "{quoted_cookie}"\n'
            cmd += ["--config", "-"]
        cmd.append(url)
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=self.timeout + 10,
                **stdin_kwargs,
            )
        except subprocess.TimeoutExpired:
            raise _TransportError(STOP_INTERNAL, "B站请求传输超时") from None
        if proc.returncode != 0:
            raise _TransportError(STOP_INTERNAL, "B站请求传输失败")
        return proc.stdout

    def _raise_if_blocked(self) -> None:
        if self._blocked_reason is not None:
            raise BilibiliError(
                self._blocked_reason,
                "B站会话已因平台保护响应停止",
                platform_response_code=self._blocked_platform_response_code,
            )

    def _trip_circuit(self, error: BilibiliError) -> None:
        if error.stop_reason in PLATFORM_PROTECTION_REASONS:
            self._blocked_reason = error.stop_reason
            self._blocked_platform_response_code = getattr(
                error, "platform_response_code", None
            )

    def raise_for_task(
        self,
        stop_reason: str,
        message: str,
        raw: Any = None,
        diagnostic_code: str | None = None,
    ) -> None:
        """Raise a task error and trip the circuit for protection reasons."""
        error = BilibiliError(
            stop_reason,
            message,
            raw,
            diagnostic_code=diagnostic_code,
        )
        self._trip_circuit(error)
        raise error

    def get_json(
        self,
        path: str,
        params=None,
        wbi: bool = False,
        referer: str = WEB,
        retry: int = 3,
        raise_on_error: bool = True,
    ) -> dict:
        """取 JSON；平台保护响应立即停，纯传输失败同身份最多重试一次。"""
        self._raise_if_blocked()
        q = dict(params or {})
        if wbi:
            if self._wbi is None:
                self._refresh_wbi()
            q = enc_wbi(q, self._wbi[0], self._wbi[1])
        full = API + path + (("?" + urllib.parse.urlencode(q)) if q else "")
        attempts = 1 if retry <= 1 else 2
        for attempt in range(attempts):
            try:
                body = self._curl(full, referer)
            except _TransportError:
                if attempt + 1 < attempts:
                    time.sleep(_backoff(attempt))
                    continue
                raise
            except BilibiliError as error:
                self._trip_circuit(error)
                raise
            try:
                return self._parse_and_check(body, path, raise_on_error)
            except BilibiliError as error:
                self._trip_circuit(error)
                raise
        raise BilibiliError(STOP_INTERNAL, "B站请求未完成")

    def _parse_and_check(
        self, body: str, path: str, raise_on_error: bool
    ) -> dict:
        """解析响应体；任何平台保护码或保护页都立即上抛。"""
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            raise self._non_json_error(path, body)
        code = data.get("code")
        if code == 0 or code is None:
            return data
        if code in PLATFORM_PROTECTION_CODES:
            raise BilibiliError(
                _stop_reason_for_code(code),
                f"{path} 被平台拒绝 (code={code})",
                platform_response_code=code,
            )
        if not raise_on_error:
            return data
        raise BilibiliError(
            _stop_reason_for_code(code),
            f"{path} code={code} {data.get('message')}",
            data,
            platform_response_code=(
                code if isinstance(code, int) and not isinstance(code, bool) else None
            ),
        )

    def _fetch_via_browser(self, full: str, referer: str) -> str:
        """浏览器降级：经运行环境的浏览器进程 fetch（请求走真实网络出口）。"""
        from .browser_backend import BrowserSession, BrowserError, find_browser

        bin_path = find_browser()
        if not bin_path:
            raise BrowserError("未找到浏览器二进制，无法启用浏览器降级")
        headers = {
            "Referer": referer,
            "Origin": "https://space.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        with BrowserSession(browser_bin=bin_path) as b:
            if self.cookies:
                b.set_cookies(self.cookies, domain=".bilibili.com")
            return b.fetch_text(full, headers)

    def _non_json_error(self, path: str, body: str) -> BilibiliError:
        """Classify non-JSON only when the body contains explicit evidence."""
        low = (body or "").lower()
        for markers, stop_reason, message_prefix in (
            (
                ("verify_captcha", "captcha required", "verification required", "验证码", "滑块", "geetest"),
                STOP_VERIFICATION,
                "非 JSON 响应疑似验证码/滑块拦截页",
            ),
            (
                ("login", "登录"),
                STOP_LOGIN,
                "非 JSON 响应疑似登录墙",
            ),
            (
                ("too many requests", "rate limit", "rate-limit", "ratelimit", "请求过于频繁", "频控", "限流"),
                STOP_RATE_LIMITED,
                "非 JSON 响应含平台频控证据",
            ),
            (
                ("waf", "request was banned", "access denied", "forbidden", "precondition failed", "访问受限", "拒绝访问", "请求被拦截"),
                STOP_ACCESS_RESTRICTED,
                "非 JSON 响应含平台访问限制证据",
            ),
        ):
            if any(marker in low for marker in markers):
                return BilibiliError(stop_reason, f"{message_prefix}: {path}")
        return BilibiliError(STOP_PARSER_FAILED, f"非 JSON 响应无法解析: {path}")

    def _refresh_wbi(self) -> None:
        data = self.get_json("/x/web-interface/nav", retry=2, raise_on_error=False)
        wbi = (data.get("data") or {}).get("wbi_img") or {}
        img = re.sub(r"\.png$", "", (wbi.get("img_url") or "").rsplit("/", 1)[-1])
        sub = re.sub(r"\.png$", "", (wbi.get("sub_url") or "").rsplit("/", 1)[-1])
        if not img or not sub:
            self.raise_for_task(STOP_PARSER_FAILED, "nav 未返回 wbi_img 密钥")
        self._wbi = (img, sub)

    def ensure_buvid(self, force: bool = False) -> None:
        del force
        if self.cookies.get("buvid3"):
            self._buvid_initialized = True
            self._buvid_established = True
            return
        if self._buvid_initialized:
            return
        self._buvid_initialized = True
        try:
            data = self.get_json("/x/frontend/finger/spi", retry=2)
            d = data.get("data") or {}
            if d.get("b_3"):
                self.cookies["buvid3"] = d["b_3"]
                self._buvid_established = True
            if d.get("b_4"):
                self.cookies["buvid4"] = d["b_4"]
        except BilibiliError:
            return

    def discover_medialist(
        self,
        mid: str,
        limit: int,
        date_range: tuple[str | None, str | None] | None = None,
    ) -> list:
        """首选：medialist/resource/list 游标分页（免 wbi、免频控、返回完整 cnt_info）。"""
        out: list = []
        seen_bvids: set[str] = set()
        oid = "0"
        size = 20
        observed_pages = 0
        self._discovery_coverage = _discovery_ledger(
            terminal=False, pages=0, posts=0, stop_condition="limit"
        )
        max_pages = max(1, (limit + size - 1) // size + 2)
        for _ in range(max_pages):
            try:
                data = self.get_json(
                    "/x/v2/medialist/resource/list",
                    {
                        "mobi_app": "web",
                        "type": "1",
                        "biz_id": mid,
                        "oid": oid,
                        "size": size,
                    },
                    wbi=False,
                    retry=3,
                )
            except BilibiliError as error:
                error.partial_entries = list(out)
                _set_diagnostic(error, DIAG_MEDIALIST_DISCOVERY)
                raise
            if data.get("code") != 0:
                self.raise_for_task(
                    _stop_reason_for_code(data.get("code")),
                    f"medialist 失败: {data.get('message')}",
                    diagnostic_code=DIAG_MEDIALIST_DISCOVERY,
                )
            d = data.get("data") or {}
            media_list = d.get("media_list") or []
            observed_pages += 1
            if not media_list:
                self._discovery_coverage = _discovery_ledger(
                    terminal=True,
                    pages=observed_pages,
                    posts=len(out),
                    stop_condition="terminal_page",
                )
                break
            reached_lower_bound = False
            for item in media_list:
                bvid = item.get("bv_id") or item.get("bvid")
                if isinstance(bvid, str) and bvid:
                    if bvid in seen_bvids:
                        continue
                    seen_bvids.add(bvid)
                published_at = _to_iso(item.get("pubtime"))
                if _date_matches(published_at, date_range):
                    out.append(item)
                    if len(out) >= limit:
                        terminal = not bool(d.get("has_more"))
                        self._discovery_coverage = _discovery_ledger(
                            terminal=terminal,
                            pages=observed_pages,
                            posts=len(out),
                            stop_condition="terminal_page" if terminal else "max_items",
                        )
                        return out[:limit]
                if date_range and date_range[0] and published_at and published_at < date_range[0]:
                    reached_lower_bound = True
            if reached_lower_bound:
                self._discovery_coverage = _discovery_ledger(
                    terminal=False,
                    pages=observed_pages,
                    posts=len(out),
                    stop_condition="date_lower_bound",
                )
                break
            if not d.get("has_more"):
                self._discovery_coverage = _discovery_ledger(
                    terminal=True,
                    pages=observed_pages,
                    posts=len(out),
                    stop_condition="terminal_page",
                )
                break
            new_oid = str(media_list[-1].get("id") or "")
            if not new_oid or new_oid == oid:
                self._discovery_coverage = _discovery_ledger(
                    terminal=False,
                    pages=observed_pages,
                    posts=len(out),
                    stop_condition="repeated_cursor",
                )
                break
            oid = new_oid
            time.sleep(1.0)
        return out[:limit]

    def collect_pinned(self, mid: str) -> tuple[bool, str | None]:
        """获取置顶视频证据，区分“无置顶”与“未观测成功”。"""
        try:
            data = self.get_json("/x/space/top/arc", {"vmid": mid}, wbi=False, retry=2)
            if data.get("code") == 0:
                payload = data.get("data")
                if payload is None:
                    return True, None
                if not isinstance(payload, dict):
                    return False, None
                bvid = payload.get("bvid")
                if isinstance(bvid, str) and bvid.strip():
                    return True, bvid.strip()
                return False, None
        except BilibiliError as error:
            if _is_platform_protection(error):
                raise
        return False, None

    def collect_tags(self, bvid: str) -> list[str]:
        """获取视频标签。端点 /x/tag/archive/tags（免 wbi、稳定）。"""
        try:
            data = self.get_json("/x/tag/archive/tags", {"bvid": bvid}, wbi=False, retry=2)
            if data.get("code") == 0:
                tags = data.get("data") or []
                return [t.get("tag_name") for t in tags if t.get("tag_name")]
        except BilibiliError as error:
            if _is_platform_protection(error):
                raise
        return []

    def discover_arc(
        self,
        mid: str,
        limit: int,
        date_range: tuple[str | None, str | None] | None = None,
    ) -> list:
        """降级 A：wbi 签名的 space 投稿列表(自动翻页至 limit 或末页)。"""
        out: list = []
        seen_bvids: set[str] = set()
        ps = 50
        pn = 1
        observed_pages = 0
        self._discovery_coverage = _discovery_ledger(
            terminal=False, pages=0, posts=0, stop_condition="limit"
        )
        while len(out) < limit:
            if pn > 1:
                time.sleep(6)
            try:
                data = self.get_json(
                    "/x/space/wbi/arc/search",
                    {
                        "mid": mid,
                        "ps": ps,
                        "pn": pn,
                        "order": "pubdate",
                        "web_location": WEB_LOCATION_ARC,
                    },
                    wbi=True,
                    retry=3,
                )
            except BilibiliError as error:
                error.partial_entries = list(out)
                _set_diagnostic(error, DIAG_ARC_DISCOVERY)
                raise
            if data.get("code") != 0:
                self.raise_for_task(
                    _stop_reason_for_code(data.get("code")),
                    "arc/search 失败",
                    diagnostic_code=DIAG_ARC_DISCOVERY,
                )
            vlist = (data.get("data") or {}).get("list", {}).get("vlist", [])
            observed_pages += 1
            if not vlist:
                self._discovery_coverage = _discovery_ledger(
                    terminal=True,
                    pages=observed_pages,
                    posts=len(out),
                    stop_condition="terminal_page",
                )
                break
            reached_lower_bound = False
            for item in vlist:
                bvid = item.get("bvid")
                if isinstance(bvid, str) and bvid:
                    if bvid in seen_bvids:
                        continue
                    seen_bvids.add(bvid)
                published_at = _to_iso(item.get("created") or item.get("pubdate"))
                if _date_matches(published_at, date_range):
                    out.append(item)
                    if len(out) >= limit:
                        terminal = len(vlist) < ps
                        self._discovery_coverage = _discovery_ledger(
                            terminal=terminal,
                            pages=observed_pages,
                            posts=len(out),
                            stop_condition="terminal_page" if terminal else "max_items",
                        )
                        return out[:limit]
                if date_range and date_range[0] and published_at and published_at < date_range[0]:
                    reached_lower_bound = True
            if reached_lower_bound or len(vlist) < ps:
                terminal = len(vlist) < ps and not reached_lower_bound
                self._discovery_coverage = _discovery_ledger(
                    terminal=terminal,
                    pages=observed_pages,
                    posts=len(out),
                    stop_condition="terminal_page" if terminal else "date_lower_bound",
                )
                break
            pn += 1
        return out[:limit]

    def discover_search(self, mid: str, url: str, limit: int) -> list:
        """降级 B：用昵称搜 bili_user，取其 res[] 中的 BV 列表。"""
        card = self.get_json("/x/web-interface/card", {"mid": mid})
        name = (card.get("data") or {}).get("card", {}).get("name", "")
        if not name:
            self.raise_for_task(
                STOP_PARSER_FAILED,
                f"无法解析昵称进行 search 降级 (mid={mid})",
                diagnostic_code=DIAG_SEARCH_DISCOVERY,
            )
        data = self.get_json(
            "/x/web-interface/search/type",
            {"search_type": "bili_user", "keyword": name, "page": 1},
        )
        if data.get("code") != 0:
            self.raise_for_task(
                _stop_reason_for_code(data.get("code")),
                "search/type 降级失败",
                diagnostic_code=DIAG_SEARCH_DISCOVERY,
            )
        res_data = data.get("data") or {}
        target = next(
            (r for r in res_data.get("result", []) if str(r.get("mid")) == str(mid)),
            None,
        )
        if not target:
            self.raise_for_task(
                STOP_PARSER_FAILED,
                "search/type 未匹配到该账号",
                diagnostic_code=DIAG_SEARCH_DISCOVERY,
            )
        return [it["bvid"] for it in target.get("res", []) if it.get("bvid")][:limit]

    def discover_dynamics(
        self,
        mid: str,
        limit: int,
        date_range: tuple[str | None, str | None] | None = None,
    ) -> list:
        """空间动态 feed（视频类动态）。WBI 签名 + web_location=333.1007。"""
        out: list = []
        offset = ""
        empty_streak = 0
        self._dynamic_discovery_coverage = _dynamic_ledger(
            terminal=False, stop_condition="max_items"
        )
        for _ in range(20):
            if out and offset:
                time.sleep(1.0)
            try:
                data = self.get_json(
                    "/x/polymer/web-dynamic/v1/feed/space",
                    {
                        "host_mid": mid,
                        "offset": offset,
                        "timeline_ad": "true",
                        "web_location": WEB_LOCATION_SPACE,
                    },
                    wbi=True,
                    retry=3,
                )
            except BilibiliError as error:
                error.partial_entries = list(out)
                _set_diagnostic(error, DIAG_DYNAMIC_DISCOVERY)
                raise
            if data.get("code") != 0:
                self.raise_for_task(
                    _stop_reason_for_code(data.get("code")),
                    "动态 feed 请求失败",
                    diagnostic_code=DIAG_DYNAMIC_DISCOVERY,
                )
            d = data.get("data") or {}
            items = d.get("items") or []
            extracted_count = 0
            for it in items:
                card = _extract_dynamic_card(it)
                if card:
                    extracted_count += 1
                    if _date_matches(_to_iso(card.get("pub_ts")), date_range):
                        out.append(card)
                        if len(out) >= limit:
                            terminal = not bool(d.get("has_more"))
                            self._dynamic_discovery_coverage = _dynamic_ledger(
                                terminal=terminal,
                                stop_condition="terminal_page" if terminal else "max_items",
                            )
                            return out[:limit]
            if extracted_count == 0:
                empty_streak += 1
                if empty_streak >= 2:
                    self._dynamic_discovery_coverage = _dynamic_ledger(
                        terminal=False, stop_condition="idle"
                    )
                    break
            else:
                empty_streak = 0
            if not d.get("has_more"):
                self._dynamic_discovery_coverage = _dynamic_ledger(
                    terminal=True, stop_condition="terminal_page"
                )
                break
            new_offset = d.get("offset") or ""
            if new_offset == offset and empty_streak >= 2:
                self._dynamic_discovery_coverage = _dynamic_ledger(
                    terminal=False, stop_condition="repeated_cursor"
                )
                break
            offset = new_offset
        return out[:limit]

from ._bilibili_transform import _date_matches, _extract_dynamic_card  # noqa: E402
