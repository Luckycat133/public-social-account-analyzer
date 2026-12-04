"""Parse bounded, user-provided platform Cookie exports without logging secrets."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from ._cookie_storage import atomic_write_private_text


_MAX_COOKIE_FILE_BYTES = 64 * 1024
_MAX_COOKIE_COUNT = 128
_MAX_COOKIE_VALUE_CHARS = 4096
_COOKIE_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_DEFAULT_DOMAIN_ERROR = "Cookie 文件包含不属于目标平台的域记录"


class PlatformCookieError(ValueError):
    """A Cookie export is unusable; errors never contain credential values."""


class _DuplicateCookieJSONKeyError(ValueError):
    """Internal marker for duplicate keys inside a Cookie JSON object."""


def _has_unsafe_cookie_chars(value: str, *, reject_controls: bool = False) -> bool:
    for char in value:
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF:
            return True
        if reject_controls and (code < 0x20 or code == 0x7F):
            return True
    return False


def _strict_cookie_json_loads(text: str) -> Any:
    def reject_constant(constant: str) -> Any:
        raise ValueError(constant)

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise _DuplicateCookieJSONKeyError(key)
            result[key] = item
        return result

    return json.loads(
        text,
        parse_constant=reject_constant,
        object_pairs_hook=reject_duplicate_keys,
    )


def cookie_header(cookie_records: tuple[dict[str, Any], ...]) -> str | None:
    """Build one in-memory header without logging or persisting Cookie values."""
    values = [
        f"{record['name']}={record['value']}"
        for record in cookie_records
        if isinstance(record, dict)
        and isinstance(record.get("name"), str)
        and isinstance(record.get("value"), str)
    ]
    return "; ".join(values) or None


def _matches_domain(value: str, allowed_domain: str) -> bool:
    domain = value.lstrip(".").lower()
    return domain == allowed_domain or domain.endswith(f".{allowed_domain}")


def _clean_record(
    value: Any,
    allowed_domain: str,
    *,
    error_type: type[ValueError] = PlatformCookieError,
    domain_error_message: str = _DEFAULT_DOMAIN_ERROR,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise error_type("Cookie 文件包含无效记录")
    name = value.get("name")
    cookie_value = value.get("value")
    domain = value.get("domain", f".{allowed_domain}")
    path = value.get("path", "/")
    secure = value.get("secure", True)
    http_only = value.get("httpOnly", value.get("http_only", False))
    if not isinstance(name, str) or _COOKIE_NAME.fullmatch(name) is None:
        raise error_type("Cookie 文件包含无效名称")
    if (
        not isinstance(cookie_value, str)
        or not cookie_value
        or len(cookie_value) > _MAX_COOKIE_VALUE_CHARS
        or _has_unsafe_cookie_chars(cookie_value, reject_controls=True)
    ):
        raise error_type("Cookie 文件包含无效值")
    if (
        not isinstance(domain, str)
        or _has_unsafe_cookie_chars(domain, reject_controls=True)
        or not _matches_domain(domain, allowed_domain)
    ):
        raise error_type(domain_error_message)
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or _has_unsafe_cookie_chars(path, reject_controls=True)
    ):
        raise error_type("Cookie 文件包含无效路径")
    if type(secure) is not bool or type(http_only) is not bool:
        raise error_type("Cookie 文件包含无效属性")
    return {
        "name": name,
        "value": cookie_value,
        "domain": domain.lower(),
        "path": path,
        "secure": secure,
        "httpOnly": http_only,
    }


def _deduplicate_records(
    records: list[dict[str, Any]], *, error_type: type[ValueError]
) -> list[dict[str, Any]]:
    if not records or len(records) > _MAX_COOKIE_COUNT:
        raise error_type("Cookie 记录数量无效")
    names: set[str] = set()
    clean: list[dict[str, Any]] = []
    for record in records:
        if record["name"] in names:
            raise error_type("Cookie 文件包含重复名称")
        names.add(record["name"])
        clean.append(record)
    return clean


_SINGLE_COOKIE_RECORD_KEYS = frozenset({
    "name",
    "value",
    "domain",
    "path",
    "secure",
    "httpOnly",
    "http_only",
    "sameSite",
    "expirationDate",
    "expires",
    "hostOnly",
    "session",
    "storeId",
    "id",
    "partitionKey",
    "firstPartyDomain",
    "priority",
    "sameParty",
    "sourcePort",
    "sourceScheme",
})


def _is_single_cookie_record_dict(value: dict[str, Any]) -> bool:
    if "name" not in value or "value" not in value:
        return False
    extra_keys = set(value) - {"name", "value"}
    if not extra_keys:
        return True
    return bool(extra_keys <= (_SINGLE_COOKIE_RECORD_KEYS - {"name", "value"}))


def _records_from_json(
    value: Any,
    allowed_domain: str,
    *,
    error_type: type[ValueError] = PlatformCookieError,
    domain_error_message: str = _DEFAULT_DOMAIN_ERROR,
) -> list[dict[str, Any]]:
    opts = {"error_type": error_type, "domain_error_message": domain_error_message}
    if isinstance(value, list):
        return [_clean_record(item, allowed_domain, **opts) for item in value]
    if isinstance(value, dict) and _is_single_cookie_record_dict(value):
        return [_clean_record(value, allowed_domain, **opts)]
    if isinstance(value, dict):
        return [
            _clean_record({"name": name, "value": val}, allowed_domain, **opts)
            for name, val in value.items()
        ]
    raise error_type("Cookie JSON 必须是对象或数组")


def _records_from_header(
    text: str,
    allowed_domain: str,
    *,
    error_type: type[ValueError] = PlatformCookieError,
    domain_error_message: str = _DEFAULT_DOMAIN_ERROR,
) -> list[dict[str, Any]]:
    text = text.strip()
    if text[:7].lower() == "cookie:":
        text = text[7:].strip()
    opts = {"error_type": error_type, "domain_error_message": domain_error_message}
    records: list[dict[str, Any]] = []
    for part in text.split(";"):
        candidate = part.strip()
        if not candidate:
            continue
        if "=" not in candidate:
            raise error_type("Cookie 文本格式无效")
        name, cookie_value = candidate.split("=", 1)
        records.append(
            _clean_record(
                {"name": name.strip(), "value": cookie_value.strip()},
                allowed_domain,
                **opts,
            )
        )
    return records


def load_platform_cookie_file(
    path: str | os.PathLike[str],
    allowed_domain: str,
    *,
    error_type: type[ValueError] = PlatformCookieError,
    domain_error_message: str = _DEFAULT_DOMAIN_ERROR,
) -> tuple[dict[str, Any], ...]:
    """Load one bounded Cookie export for the given platform domain in memory."""
    try:
        cookie_path = Path(path)
        stat = cookie_path.stat()
        if not cookie_path.is_file() or stat.st_size > _MAX_COOKIE_FILE_BYTES:
            raise error_type("Cookie 文件不存在、不是普通文件或过大")
        text = cookie_path.read_bytes().decode("utf-8")
    except error_type:
        raise
    except (OSError, UnicodeError, TypeError):
        raise error_type("无法安全读取 Cookie 文件") from None
    if not text.strip():
        raise error_type("Cookie 文件为空")
    opts = {"error_type": error_type, "domain_error_message": domain_error_message}
    try:
        parsed = _strict_cookie_json_loads(text)
    except _DuplicateCookieJSONKeyError:
        raise error_type("Cookie 文件包含重复名称") from None
    except json.JSONDecodeError:
        records = _records_from_header(text, allowed_domain, **opts)
    except ValueError:
        raise error_type("Cookie 文件包含无效值") from None
    else:
        records = _records_from_json(parsed, allowed_domain, **opts)
    return tuple(_deduplicate_records(records, error_type=error_type))


def save_platform_cookie_file(
    records: tuple[dict[str, Any], ...],
    path: str | os.PathLike[str],
    *,
    allowed_domain: str,
    error_type: type[ValueError] = PlatformCookieError,
    domain_error_message: str = _DEFAULT_DOMAIN_ERROR,
) -> None:
    """Persist a sanitized Cookie record tuple to ``path`` with mode 0600."""
    if not isinstance(records, (tuple, list)):
        raise error_type("Cookie 文件包含无效记录")
    if not records:
        raise error_type("Cookie 记录为空")
    if len(records) > _MAX_COOKIE_COUNT:
        raise error_type("Cookie 记录数量无效")
    cleaned = [
        _clean_record(
            record,
            allowed_domain,
            error_type=error_type,
            domain_error_message=domain_error_message,
        )
        for record in records
    ]
    payload = _deduplicate_records(cleaned, error_type=error_type)
    atomic_write_private_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2),
        error_type=error_type,
        error_message="无法安全写入 Cookie 文件",
    )
