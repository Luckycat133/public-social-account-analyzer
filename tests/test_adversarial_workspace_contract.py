"""Adversarial regression suite for Round 2/3 core pipeline refactoring."""

from __future__ import annotations

import csv
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skill" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from analysis import analyze as analyze_mod
from analysis.compare import ComparisonError, _object as parse_comparison_object
import bounded_attempt_runner as runner
import collect as collect_mod
from collectors._constants import (
    DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS,
    STOP_ACCESS_RESTRICTED,
    STOP_ACCOUNT_UNAVAILABLE,
    STOP_LOGIN,
    STOP_RATE_LIMITED,
)
from collectors._cookie_http import fetch_platform_text
from collectors._utils import in_date_range
from collectors.base import StopReasonRuntimeError
from collectors.bilibili import BilibiliCollector
from collectors.douyin_cookies import DouyinCookieError, save_douyin_cookie_file
from collectors.platform_cookies import (
    PlatformCookieError,
    load_platform_cookie_file,
    save_platform_cookie_file,
)
from csv_contract import DEFAULT_COLLECTION_FIELDS, collect_csv_fieldnames
from immutable_workspace import (
    ImmutableWorkspace,
    VerifiedWorkspaceReader,
    WorkspaceVerificationError,
)
from task_contract import (
    DuplicateJSONKeyError,
    NonFiniteJSONConstantError,
    strict_json_loads,
)


def test_strict_json_loads_rejects_non_str_nonfinite_duplicates_and_surrogates():
    with pytest.raises(TypeError):
        strict_json_loads(b'{"ok": 1}')  # type: ignore[arg-type]
    with pytest.raises(NonFiniteJSONConstantError):
        strict_json_loads('{"x": NaN}')
    with pytest.raises(NonFiniteJSONConstantError):
        strict_json_loads('{"x": -Infinity}')
    with pytest.raises(DuplicateJSONKeyError):
        strict_json_loads('{"a": 1, "a": 2}')
    with pytest.raises(ValueError, match="surrogate"):
        strict_json_loads('{"text": "\\ud800"}')
    with pytest.raises(ValueError, match="surrogate"):
        strict_json_loads('{"\\udfff": 1}')

    with pytest.raises(ComparisonError, match="non-finite JSON constant"):
        parse_comparison_object(b'{"x": Infinity}')
    with pytest.raises(ComparisonError, match="invalid JSON object"):
        parse_comparison_object(b'{"x": "\\ud83d"}')
    with pytest.raises(ComparisonError, match="duplicate JSON key"):
        parse_comparison_object(b'{"x": 1, "x": 2}')


def test_collect_resume_json_object_enforces_strict_json():
    with pytest.raises(WorkspaceVerificationError, match="resume task.json is invalid"):
        collect_mod._resume_json_object(
            b'{"task_status": "COMPLETED", "task_status": "FAILED"}',
            "task.json",
        )
    with pytest.raises(WorkspaceVerificationError, match="resume profile.json is invalid"):
        collect_mod._resume_json_object(b'{"followers": NaN}', "profile.json")
    with pytest.raises(WorkspaceVerificationError, match="resume task.json is invalid"):
        collect_mod._resume_json_object(b'{"goal": "\\ud800"}', "task.json")


def test_platform_cookies_reject_corrupt_and_unsafe_inputs_without_secret_leak(tmp_path):
    secret = "SUPER_SECRET_COOKIE_TOKEN_9988"

    corrupt = tmp_path / "corrupt.txt"
    corrupt.write_bytes(f"sessionid={secret}".encode("utf-8") + b"\xff\xfe")
    with pytest.raises(PlatformCookieError) as corrupt_exc:
        load_platform_cookie_file(corrupt, "bilibili.com")
    assert secret not in str(corrupt_exc.value)
    assert corrupt_exc.value.__cause__ is None

    dup_json = tmp_path / "dup.json"
    dup_json.write_text(
        f'{{"SESSDATA": "{secret}", "SESSDATA": "second"}}', encoding="utf-8"
    )
    with pytest.raises(PlatformCookieError, match="重复名称") as dup_exc:
        load_platform_cookie_file(dup_json, "bilibili.com")
    assert secret not in str(dup_exc.value)

    nan_json = tmp_path / "nan.json"
    nan_json.write_text('{"SESSDATA": NaN}', encoding="utf-8")
    with pytest.raises(PlatformCookieError, match="无效值"):
        load_platform_cookie_file(nan_json, "bilibili.com")

    surrogate_json = tmp_path / "surrogate.json"
    surrogate_json.write_text(
        f'[{{"name": "SESSDATA", "value": "{secret}\\ud800"}}]', encoding="utf-8"
    )
    with pytest.raises(PlatformCookieError, match="无效值") as sur_exc:
        load_platform_cookie_file(surrogate_json, "bilibili.com")
    assert secret not in str(sur_exc.value)

    ctrl_path_json = tmp_path / "ctrl_path.json"
    ctrl_path_json.write_text(
        json.dumps([{"name": "SESSDATA", "value": secret, "path": "/ok\n/bad"}]),
        encoding="utf-8",
    )
    with pytest.raises(PlatformCookieError, match="无效路径"):
        load_platform_cookie_file(ctrl_path_json, "bilibili.com")


def test_platform_cookies_preserve_kv_map_with_name_and_value_keys_and_validate_save(tmp_path):
    kv_path = tmp_path / "kv.json"
    kv_path.write_text(
        json.dumps({"name": "alice", "value": "v1", "SESSDATA": "tok123"}),
        encoding="utf-8",
    )
    loaded = load_platform_cookie_file(kv_path, "bilibili.com")
    assert [r["name"] for r in loaded] == ["name", "value", "SESSDATA"]

    out_path = tmp_path / "saved.json"
    with pytest.raises(DouyinCookieError, match="无效记录"):
        save_douyin_cookie_file("not-a-tuple", out_path)  # type: ignore[arg-type]
    with pytest.raises(DouyinCookieError, match="重复名称"):
        save_douyin_cookie_file(
            (
                {"name": "sessionid", "value": "a"},
                {"name": "sessionid", "value": "b"},
            ),
            out_path,
        )

    save_platform_cookie_file(loaded, out_path, allowed_domain="bilibili.com")
    assert (out_path.stat().st_mode & 0o777) == 0o600
    assert load_platform_cookie_file(out_path, "bilibili.com") == loaded


def test_analyze_accepts_douyin_rate_limited_visible_restriction_and_rejects_mismatch():
    assert (
        analyze_mod.DOUYIN_VISIBLE_RESTRICTION_MARKERS
        == DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS
    )
    coverage, exhaustive = analyze_mod._validated_collection_coverage(
        {
            "platform": "douyin",
            "task_status": "PARTIAL",
            "stop_reason": "RATE_LIMITED",
            "diagnostic_code": "BROWSER_VISIBLE_RESTRICTION",
            "collection_coverage": {
                "is_exhaustive": False,
                "stop_condition": "idle",
                "restriction_source": "browser_visible_text",
                "restriction_marker": "RATE_LIMIT_VISIBLE",
                "browser_evidence_source": "network",
            },
        },
        normalized_count=3,
    )
    assert coverage["restriction_marker"] == "RATE_LIMIT_VISIBLE"
    assert exhaustive is False

    with pytest.raises(ValueError, match="visible restriction audit is invalid"):
        analyze_mod._validated_collection_coverage(
            {
                "platform": "douyin",
                "task_status": "PARTIAL",
                "stop_reason": "RATE_LIMITED",
                "diagnostic_code": "BROWSER_VISIBLE_RESTRICTION",
                "collection_coverage": {
                    "is_exhaustive": False,
                    "stop_condition": "idle",
                    "restriction_source": "browser_visible_text",
                    "restriction_marker": "LOGIN_WALL_VISIBLE",
                    "browser_evidence_source": "network",
                },
            },
            normalized_count=3,
        )


def test_date_parsing_and_in_date_range_preserve_precision_and_calendar_bounds():
    assert collect_mod._parse_date("2026-02-31") is None
    assert collect_mod._parse_date("2026-13-01") is None
    assert collect_mod._default_date_to("2026-02-29") is None
    assert (
        collect_mod._parse_date("2026-06-01T12:34:56.789123Z")
        == "2026-06-01T20:34:56.789123+08:00"
    )
    assert (
        collect_mod._default_date_to("2026-06-30")
        == "2026-06-30T23:59:59+08:00"
    )

    window = ("2026-06-01T00:00:00+08:00", "2026-06-01T23:59:59+08:00")
    assert in_date_range("2026-06-01", window, allow_unknown=False) is True
    assert in_date_range("2026-05-31", window, allow_unknown=False) is False
    assert (
        in_date_range(
            "2026-06-01T02:00:00+08:00",
            ("2026-06-01T00:00:00+00:00", None),
            allow_unknown=False,
        )
        is False
    )
    assert (
        in_date_range(
            "2026-06-01T09:00:00+08:00",
            ("2026-06-01T00:00:00+00:00", None),
            allow_unknown=False,
        )
        is True
    )


def test_bounded_attempt_runner_sanitizes_untrusted_child_task_fields(capsys, tmp_path):
    ws = tmp_path / "bad-attempt"
    with ImmutableWorkspace.reserve(str(ws), allowed_artifacts={"task.json"}) as res:
        with res.open_text("task.json") as fh:
            fh.write('{"task_status": "COMPLETED", "task_status": "FAILED"}')
        res.commit()
    assert runner.read_sealed_attempt_task(ws) == {}

    malicious_task = {
        "task_status": "UNEXPECTED_SECRET_STATUS",
        "stop_reason": "https://secret.example/token=abc",
        "diagnostic_code": "bad lowercase secret",
        "platform_response_code": True,
        "collected_count": True,
        "collection_coverage": {"is_exhaustive": "yes"},
    }
    runner.log_attempt_summary(
        1, 3, ws, malicious_task, include_collected_count=True
    )
    logged = capsys.readouterr().out
    assert "UNEXPECTED_SECRET_STATUS" not in logged
    assert "secret.example" not in logged
    assert "bad lowercase secret" not in logged
    assert "task_status=INVALID" in logged
    assert "stop_reason=INVALID" in logged
    assert "diagnostic_code=null" in logged
    assert "platform_response_code=null" in logged
    assert "collected_count=0" in logged

    converted = runner.to_retry_result(
        runner.AttemptRunResult(False, 1, ws, malicious_task),
        include_diagnostic=True,
    )
    assert converted.task_status == "INVALID"
    assert converted.stop_reason == "INVALID"
    assert converted.diagnostic_code is None


def test_fetch_platform_text_suppresses_exception_context_and_query_secrets(monkeypatch):
    secret_url = "https://www.weibo.com/ajax/statuses/mymblog?uid=1&token=SECRET_Q"

    def raise_http(request, *, platform, timeout):
        raise urllib.error.HTTPError(
            secret_url, 429, "Too Many Requests SECRET_Q", hdrs=None, fp=io.BytesIO(b"")
        )

    monkeypatch.setattr("collectors._cookie_http.open_platform_request", raise_http)
    with pytest.raises(StopReasonRuntimeError) as exc_info:
        fetch_platform_text(
            secret_url,
            platform="weibo",
            headers={"User-Agent": "test"},
            error_type=StopReasonRuntimeError,
            platform_label="微博",
            not_found_message="账号不存在",
        )
    assert exc_info.value.stop_reason == STOP_RATE_LIMITED
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    assert "SECRET_Q" not in str(exc_info.value)

    for code, expected in (
        (401, STOP_LOGIN),
        (404, STOP_ACCOUNT_UNAVAILABLE),
        (502, STOP_ACCESS_RESTRICTED),
    ):
        monkeypatch.setattr(
            "collectors._cookie_http.open_platform_request",
            lambda req, *, platform, timeout, c=code: (_ for _ in ()).throw(
                urllib.error.HTTPError(secret_url, c, "err", hdrs=None, fp=io.BytesIO(b""))
            ),
        )
        with pytest.raises(StopReasonRuntimeError) as mapped:
            fetch_platform_text(
                secret_url,
                platform="weibo",
                headers={"User-Agent": "test"},
                error_type=StopReasonRuntimeError,
                platform_label="微博",
                not_found_message="账号不存在",
            )
        assert mapped.value.stop_reason == expected
        assert "SECRET_Q" not in str(mapped.value)


def test_immutable_workspace_digest_and_csv_column_order_invariants(tmp_path):
    empty_csv = tmp_path / "empty.csv"
    collect_mod._write_csv([], str(empty_csv))
    with empty_csv.open(encoding="utf-8", newline="") as fh:
        assert tuple(next(csv.reader(fh))) == DEFAULT_COLLECTION_FIELDS

    collector = BilibiliCollector()
    normalized = collector.normalize_post(
        {
            "platform": "bilibili",
            "post_id": "BV1xx411c7mD",
            "post_url": "https://www.bilibili.com/video/BV1xx411c7mD",
            "published_at": "2026-06-01T12:00:00+08:00",
            "collection_status": "SUCCESS",
        }
    )
    cols = collect_csv_fieldnames([normalized, {**normalized, "custom_extra": 1}])
    assert cols[:4] == ["platform", "post_id", "post_url", "published_at"]
    assert cols[-1] == "custom_extra"

    digests = []
    for idx in (1, 2):
        target = tmp_path / f"sealed-{idx}"
        with ImmutableWorkspace.reserve(str(target), allowed_artifacts={"task.json"}) as res:
            with res.open_text("task.json") as fh:
                fh.write('{"schema": 1, "task_status": "COMPLETED"}\n')
            digests.append(res.commit())
        with VerifiedWorkspaceReader.open(str(target), allowed_artifacts={"task.json"}) as rd:
            assert rd.source_digest == digests[-1]
            rd.verify_unchanged()
    assert digests[0] == digests[1]
