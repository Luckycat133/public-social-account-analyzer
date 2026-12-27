"""Sliced tests from tests/test_analysis_pipeline.py (part 1/5)."""
from __future__ import annotations
import pytest

from _analysis_pipeline_helpers import *  # noqa: F401,F403
import importlib
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
import pytest
from analysis import analyze
import immutable_workspace as workspace
from analysis import normalize
from analysis import render_report

def test_failed_collection_pipeline_error_reports_sanitized_status_and_reason(
    tmp_path,
):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_status="FAILED",
        posts=[],
        task_overrides={"stop_reason": "LOGIN_REQUIRED"},
    )
    output = tmp_path / "analysis"

    with pytest.raises(
        pipeline.PipelineError,
        match=(
            "task_status=FAILED is not analyzable; "
            "stop_reason=LOGIN_REQUIRED; no analysis workspace created"
        ),
    ):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )

    assert not output.exists()

def test_untrusted_collection_status_is_not_echoed_by_pipeline_error(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_status="SECRET_STATUS_VALUE",
        posts=[],
        task_overrides={"stop_reason": "SECRET_REASON_VALUE"},
    )
    output = tmp_path / "analysis"

    with pytest.raises(pipeline.PipelineError) as exc_info:
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )

    message = str(exc_info.value)
    assert message == (
        "collection task_status=INVALID is not analyzable; "
        "stop_reason=INVALID; no analysis workspace created"
    )
    assert "SECRET" not in message
    assert not output.exists()

def test_binary_writer_is_create_only_and_manifested(tmp_path):
    target = tmp_path / "analysis"
    reservation = workspace.ImmutableWorkspace.reserve(
        str(target), allowed_artifacts={"dashboard.html"}
    )
    try:
        with reservation.open_binary("dashboard.html") as handle:
            handle.write(b"<!doctype html>\x00binary-safe")
        with pytest.raises(workspace.WorkspaceExistsError):
            with reservation.open_binary("dashboard.html"):
                pass
        reservation.commit()
    finally:
        reservation.close()

    verified = workspace.verify_committed_workspace(
        str(target), allowed_artifacts={"dashboard.html"}
    )
    assert verified["artifacts"][0]["sha256"]
    assert (target / "dashboard.html").read_bytes().endswith(b"\x00binary-safe")

def test_verified_reader_reports_one_commit_digest_for_every_read(tmp_path):
    collection, digest = _collection(tmp_path)

    with workspace.VerifiedWorkspaceReader.open(
        str(collection), allowed_artifacts=COLLECTION_ARTIFACTS
    ) as reader:
        profile = reader.read("source/profile.json")
        posts = reader.read("source/posts.jsonl")

    assert profile.source_digest == posts.source_digest == digest
    assert profile.source_format == posts.source_format == workspace.FORMAT
    assert json.loads(profile.payload)["account_id"] == "account-1"

def test_verified_reader_rejects_workspace_path_identity_change(tmp_path):
    collection, _ = _collection(tmp_path)
    displaced = tmp_path / "displaced"

    with workspace.VerifiedWorkspaceReader.open(
        str(collection), allowed_artifacts=COLLECTION_ARTIFACTS
    ) as reader:
        collection.rename(displaced)
        (collection / "source").mkdir(parents=True)
        with pytest.raises(workspace.WorkspaceVerificationError):
            reader.read("source/posts.jsonl")

def test_verified_reader_rejects_artifact_digest_change(tmp_path):
    collection, _ = _collection(tmp_path)

    with workspace.VerifiedWorkspaceReader.open(
        str(collection), allowed_artifacts=COLLECTION_ARTIFACTS
    ) as reader:
        (collection / "source" / "posts.jsonl").write_bytes(b"{}\n")
        with pytest.raises(workspace.WorkspaceVerificationError):
            reader.read("source/posts.jsonl")

def test_windows_reader_does_not_compare_native_identity_to_posix_fstat(tmp_path):
    artifact = tmp_path / "artifact"
    payload = b"windows-native-identity"
    artifact.write_bytes(payload)
    descriptor = os.open(artifact, os.O_RDONLY)
    leaf = workspace._VerifiedReaderLeaf(
        relative_path="task.json",
        descriptor=descriptor,
        identity=(7, 11),
        size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        max_bytes=1024,
    )
    reader = workspace.VerifiedWorkspaceReader(
        str(tmp_path),
        allowed_artifacts=frozenset({"task.json"}),
        backend="windows",
        manifest={"artifacts": []},
        source_digest="0" * 64,
        leaves={"task.json": leaf},
        marker_leaf=leaf,
        manifest_leaf=leaf,
        windows_handles=(),
    )
    try:
        assert reader._read_leaf(leaf) == payload
    finally:
        os.close(descriptor)

def test_windows_reader_post_validation_checks_use_only_held_handles(
    monkeypatch, tmp_path
):
    identities = ((7, 1), (7, 2), (7, 3))
    handles = (101, 102, 103, *identities)
    reader = workspace.VerifiedWorkspaceReader(
        str(tmp_path),
        allowed_artifacts=frozenset(),
        backend="windows",
        manifest={"artifacts": []},
        source_digest="0" * 64,
        leaves={},
        marker_leaf=None,
        manifest_leaf=None,
        windows_handles=handles,
    )
    monkeypatch.setattr(
        workspace,
        "_windows_handle_metadata",
        lambda handle: {
            "identity": identities[handle - 101],
            "directory": True,
            "reparse": False,
            "links": 1,
            "size": 0,
        },
    )
    monkeypatch.setattr(
        workspace,
        "_verify_windows_workspace_identity",
        lambda *args, **kwargs: pytest.fail("reopened a Windows directory path"),
    )
    monkeypatch.setattr(
        workspace.os,
        "listdir",
        lambda *args, **kwargs: pytest.fail("listed a Windows pathname"),
    )
    monkeypatch.setattr(
        workspace,
        "_windows_directory_names",
        lambda handle: (
            {"source", workspace.MANIFEST_NAME, workspace.COMPLETE_NAME}
            if handle == 102
            else set()
        ),
        raising=False,
    )

    reader._validate_identity()
    reader._validate_inventory()

def test_windows_reader_rejects_inventory_added_after_validation(
    monkeypatch, tmp_path
):
    root_names = {
        "source",
        workspace.MANIFEST_NAME,
        workspace.COMPLETE_NAME,
        "task.json",
    }
    source_names: set[str] = set()
    reader = workspace.VerifiedWorkspaceReader(
        str(tmp_path),
        allowed_artifacts=frozenset({"task.json"}),
        backend="windows",
        manifest={"artifacts": [{"path": "task.json"}]},
        source_digest="0" * 64,
        leaves={"task.json": object()},
        marker_leaf=None,
        manifest_leaf=None,
        windows_handles=(101, 102, 103, (7, 1), (7, 2), (7, 3)),
    )
    monkeypatch.setattr(
        workspace,
        "_windows_directory_names",
        lambda handle: set(root_names if handle == 102 else source_names),
        raising=False,
    )

    reader._validate_inventory()
    root_names.add("concurrent-extra")
    with pytest.raises(workspace.WorkspaceVerificationError, match="inventory"):
        reader._validate_inventory()

def test_windows_directory_buffer_parser_uses_native_record_offsets():
    def record(name: str, *, final: bool) -> bytes:
        encoded = name.encode("utf-16-le")
        length = 104 + len(encoded)
        padded_length = (length + 7) & ~7
        payload = bytearray(padded_length)
        payload[0:4] = (0 if final else padded_length).to_bytes(4, "little")
        payload[60:64] = len(encoded).to_bytes(4, "little")
        payload[104 : 104 + len(encoded)] = encoded
        return bytes(payload)

    payload = (
        record(".", final=False)
        + record("task.json", final=False)
        + record("source", final=True)
    )

    assert workspace._parse_windows_directory_buffer(payload) == {
        "task.json",
        "source",
    }

def test_windows_directory_buffer_rejects_name_crossing_record_boundary():
    payload = bytearray(208)
    payload[0:4] = (104).to_bytes(4, "little")
    payload[60:64] = (2).to_bytes(4, "little")

    with pytest.raises(workspace.WorkspaceVerificationError, match="malformed"):
        workspace._parse_windows_directory_buffer(bytes(payload))

def test_windows_directory_enumeration_restarts_then_continues_by_handle(
    monkeypatch,
):
    def payload(name: str) -> bytes:
        encoded = name.encode("utf-16-le")
        result = bytearray(104 + len(encoded))
        result[60:64] = len(encoded).to_bytes(4, "little")
        result[104:] = encoded
        return bytes(result)

    error_number = [0]

    class FakeFunction:
        argtypes = None
        restype = None

        def __init__(self):
            self.calls = []
            self.pages = [payload("task.json"), payload("source")]

        def __call__(self, handle, information_class, buffer, buffer_size):
            self.calls.append((handle.value, information_class, buffer_size))
            if self.pages:
                page = self.pages.pop(0)
                workspace.ctypes.memmove(buffer, page, len(page))
                return 1
            error_number[0] = workspace._ERROR_NO_MORE_FILES
            return 0

    function = FakeFunction()

    class Kernel32:
        GetFileInformationByHandleEx = function

    monkeypatch.setattr(workspace, "_windows_kernel32", lambda: Kernel32())
    monkeypatch.setattr(
        workspace.ctypes,
        "get_last_error",
        lambda: error_number[0],
        raising=False,
    )

    assert workspace._windows_directory_names(77) == {"task.json", "source"}
    assert [call[1] for call in function.calls] == [
        workspace._FILE_ID_BOTH_DIRECTORY_RESTART_INFO,
        workspace._FILE_ID_BOTH_DIRECTORY_INFO,
        workspace._FILE_ID_BOTH_DIRECTORY_INFO,
    ]
    assert all(call[0] == 77 for call in function.calls)

def test_windows_directory_enumeration_fails_closed_on_nonterminal_error(
    monkeypatch,
):
    class FakeFunction:
        argtypes = None
        restype = None

        def __call__(self, *args):
            return 0

    class Kernel32:
        GetFileInformationByHandleEx = FakeFunction()

    monkeypatch.setattr(workspace, "_windows_kernel32", lambda: Kernel32())
    monkeypatch.setattr(
        workspace.ctypes, "get_last_error", lambda: 5, raising=False
    )

    with pytest.raises(OSError, match="inventory"):
        workspace._windows_directory_names(77)

def test_normalize_in_memory_has_no_filesystem_side_effects(tmp_path):
    before = list(tmp_path.iterdir())
    payload = (json.dumps(_sample_post(), ensure_ascii=False) + "\n").encode()

    result = normalize.normalize_in_memory(_sample_profile(), payload)

    assert result.coverage["raw_count"] == 1
    assert result.coverage["valid_count"] == 1
    assert "post_id" in result.csv_text
    assert list(tmp_path.iterdir()) == before

def test_analyze_in_memory_has_no_filesystem_side_effects(tmp_path):
    before = list(tmp_path.iterdir())

    result = analyze.analyze_in_memory(
        _sample_profile(),
        _normalized_rows(),
        {
            "task_id": "douyin-source-task",
            "platform": "douyin",
            "task_status": "COMPLETED",
            "requested_limit": 1,
        },
    )

    assert result.analysis["sample_boundary"]["valid"] == 1
    assert result.analysis["classification_status"] == "pending-model"
    assert result.analysis["classification_version"] is None
    assert result.analysis["classification_coverage"] == {
        "total_count": 1,
        "classified_count": 0,
        "pending_count": 1,
        "rate": 0.0,
    }
    assert {
        key: result.analysis["meta"][key]
        for key in (
            "classification_status",
            "classification_version",
            "classification_coverage",
        )
    } == {
        key: result.analysis[key]
        for key in (
            "classification_status",
            "classification_version",
            "classification_coverage",
        )
    }
    assert list(tmp_path.iterdir()) == before

def test_pipeline_whitelists_authorized_collection_coverage(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_overrides={
            "collection_source": "douyin_openapi_token_owner",
            "requested_limit": None,
            "stop_reason": None,
            "collection_coverage": _authorized_terminal_coverage(),
        },
    )
    output = tmp_path / "analysis"

    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    meta = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )["meta"]
    assert meta["evidence_is_exhaustive"] is True
    assert meta["collection_coverage"] == _authorized_terminal_coverage()

def test_pipeline_rejects_unwhitelisted_coverage_before_copying_source_task(
    tmp_path,
):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_overrides={
            "collection_source": "douyin_openapi_token_owner",
            "requested_limit": None,
            "stop_reason": None,
            "collection_coverage": _authorized_terminal_coverage(
                raw_cursor="must-not-propagate",
                headers={"access-token": "must-not-propagate"},
            ),
        },
    )
    output = tmp_path / "analysis"

    with pytest.raises(pipeline.PipelineError, match="collection coverage"):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )

    assert not output.exists()

@pytest.mark.parametrize(
    ("coverage_overrides", "task_overrides"),
    [
        ({"terminal_page_observed": False}, {}),
        ({"stop_condition": "api_error"}, {}),
        ({"observed_post_count": 2}, {}),
        ({"observed_post_count": True}, {}),
        ({}, {"task_status": "PARTIAL", "stop_reason": "OPENAPI_ERROR"}),
    ],
)
def test_pipeline_rejects_false_authorized_exhaustive_claim_before_output(
    tmp_path, coverage_overrides, task_overrides
):
    pipeline = _pipeline_module()
    task = {
        "collection_source": "douyin_openapi_token_owner",
        "requested_limit": None,
        "stop_reason": None,
        "collection_coverage": _authorized_terminal_coverage(
            **coverage_overrides
        ),
        **task_overrides,
    }
    collection, _ = _collection(tmp_path, task_overrides=task)
    output = tmp_path / "analysis"

    with pytest.raises(pipeline.PipelineError, match="collection coverage"):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )

    assert not output.exists()

def test_pipeline_accepts_authorized_limited_terminal_as_exhaustive(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_overrides={
            "collection_source": "douyin_openapi_token_owner",
            "requested_limit": 30,
            "stop_reason": None,
            "collection_coverage": _authorized_terminal_coverage(
                requested_all=False
            ),
        },
    )
    output = tmp_path / "analysis"

    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    meta = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )["meta"]
    assert meta["evidence_is_exhaustive"] is True
    assert meta["collection_coverage"]["requested_all"] is False

def test_pipeline_binds_public_exhaustive_coverage_to_normalized_count(tmp_path):
    pipeline = _pipeline_module()
    valid_collection, _ = _collection(
        tmp_path,
        name="valid-public-all",
        task_overrides={
            "requested_limit": 10_000,
            "stop_reason": None,
            "collection_coverage": _public_terminal_coverage(),
        },
    )
    valid_output = tmp_path / "valid-analysis"

    pipeline.run_pipeline(
        str(valid_collection),
        str(valid_output),
        template_text=_minimal_template(),
    )
    valid_meta = json.loads(
        (valid_output / "analysis.json").read_text(encoding="utf-8")
    )["meta"]
    assert valid_meta["evidence_is_exhaustive"] is True

    bad_collection, _ = _collection(
        tmp_path,
        name="bad-public-all",
        task_overrides={
            "requested_limit": 10_000,
            "stop_reason": None,
            "collection_coverage": _public_terminal_coverage(
                observed_post_count=2
            ),
        },
    )
    bad_output = tmp_path / "bad-analysis"
    with pytest.raises(pipeline.PipelineError, match="collection coverage"):
        pipeline.run_pipeline(
            str(bad_collection),
            str(bad_output),
            template_text=_minimal_template(),
        )
    assert not bad_output.exists()

@pytest.mark.parametrize("browser_evidence_source", ["network+dom", "none"])
def test_pipeline_preserves_safe_browser_runtime_coverage(
    tmp_path, browser_evidence_source
):
    pipeline = _pipeline_module()
    runtime_coverage = {
        "browser_fallback_requested": True,
        "browser_fallback_launched": True,
        "page_context_fallback_used": True,
        "page_context_request_count": 2,
        "browser_evidence_source": browser_evidence_source,
        "scroll_rounds": 3,
        "max_seconds": 90.0,
        "max_scrolls": 20,
    }
    collection, _ = _collection(
        tmp_path,
        task_overrides={
            "requested_limit": 10_000,
            "stop_reason": None,
            "collection_coverage": _public_terminal_coverage(
                **runtime_coverage
            ),
        },
    )
    output = tmp_path / "analysis"

    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    coverage = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )["meta"]["collection_coverage"]
    assert {key: coverage[key] for key in runtime_coverage} == runtime_coverage

def test_pipeline_accepts_public_protection_without_coverage_stop_condition(
    tmp_path,
):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_status="PARTIAL",
        task_overrides={
            "requested_limit": 10_000,
            "stop_reason": "LOGIN_REQUIRED",
            "collection_coverage": {
                "requested_all": True,
                "max_items": 10_000,
                "is_exhaustive": False,
                "terminal_page_observed": False,
            },
        },
    )
    output = tmp_path / "analysis"

    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    meta = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )["meta"]
    assert meta["evidence_is_exhaustive"] is False
    assert meta["collection_coverage"]["is_exhaustive"] is False

def test_pipeline_preserves_bound_douyin_visible_restriction_audit(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_status="PARTIAL",
        task_overrides={
            "platform": "douyin",
            "requested_limit": 30,
            "stop_reason": "LOGIN_REQUIRED",
            "collection_coverage": {
                "requested_all": False,
                "is_exhaustive": False,
                "terminal_page_observed": False,
                "restriction_source": "browser_visible_text",
                "restriction_marker": "LOGIN_WALL_VISIBLE",
            },
        },
    )
    output = tmp_path / "analysis"

    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    coverage = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )["meta"]["collection_coverage"]
    assert coverage["restriction_source"] == "browser_visible_text"
    assert coverage["restriction_marker"] == "LOGIN_WALL_VISIBLE"

@pytest.mark.parametrize(
    "restriction_fields",
    [
        {"restriction_source": "browser_visible_text"},
        {"restriction_marker": "LOGIN_WALL_VISIBLE"},
        {
            "restriction_source": "browser_visible_text",
            "restriction_marker": "VERIFICATION_CHALLENGE_VISIBLE",
        },
        {
            "restriction_source": "raw_page_text",
            "restriction_marker": "LOGIN_WALL_VISIBLE",
        },
    ],
)
def test_pipeline_rejects_unbound_douyin_visible_restriction_audit(
    tmp_path, restriction_fields
):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_status="PARTIAL",
        task_overrides={
            "platform": "douyin",
            "requested_limit": 30,
            "stop_reason": "LOGIN_REQUIRED",
            "collection_coverage": {
                "requested_all": False,
                "is_exhaustive": False,
                "terminal_page_observed": False,
                **restriction_fields,
            },
        },
    )
    output = tmp_path / "analysis"

    with pytest.raises(pipeline.PipelineError, match="collection coverage"):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )
    assert not output.exists()

def test_analysis_preserves_valid_bilibili_collection_substage_ledger():
    profile = {
        "platform": "bilibili",
        "account_id": "123",
        "account_name": "示例账号",
        "profile_url": "https://space.bilibili.com/123",
    }
    post, _ = normalize.normalize_post({
        "platform": "bilibili",
        "post_id": "BVcoverage",
        "post_url": "https://www.bilibili.com/video/BVcoverage",
        "source_url": "https://www.bilibili.com/video/BVcoverage",
        "published_at": "2026-01-01T08:00:00+08:00",
        "content_type": "video",
        "title": "示例作品",
        "collection_status": "SUCCESS",
        "views": 100,
    })
    coverage = {
        "requested_all": False,
        "terminal_page_observed": False,
        "is_exhaustive": False,
        "range_filter_applied": False,
        "range_no_match": False,
        "regular_source": "medialist",
        "regular_observed_count": 1,
        "dynamic_status": "RATE_LIMITED",
        "dynamic_observed_count": 0,
    }

    result = analyze.analyze_in_memory(
        profile,
        [post],
        {
            "task_id": "bilibili-coverage",
            "platform": "bilibili",
            "task_status": "PARTIAL",
            "stop_reason": "RATE_LIMITED",
            "diagnostic_code": "BILIBILI_DYNAMIC_DISCOVERY",
            "platform_response_code": -799,
            "collection_coverage": coverage,
        },
    ).analysis

    assert result["meta"]["diagnostic_code"] == "BILIBILI_DYNAMIC_DISCOVERY"
    assert result["meta"]["platform_response_code"] == -799
    assert result["meta"]["collection_coverage"] == coverage

@pytest.mark.parametrize(
    "overrides",
    [
        {"dynamic_status": "SECRET_RAW_STATUS"},
        {"regular_source": "secret_endpoint"},
        {"dynamic_observed_count": True},
    ],
)
def test_analysis_rejects_invalid_bilibili_collection_substage_ledger(
    overrides,
):
    profile = {
        "platform": "bilibili",
        "profile_url": "https://space.bilibili.com/123",
    }
    post, _ = normalize.normalize_post({
        "platform": "bilibili",
        "post_id": "BVcoverage",
        "post_url": "https://www.bilibili.com/video/BVcoverage",
        "source_url": "https://www.bilibili.com/video/BVcoverage",
        "collection_status": "SUCCESS",
    })
    coverage = {
        "regular_source": "medialist",
        "regular_observed_count": 1,
        "dynamic_status": "OBSERVED",
        "dynamic_observed_count": 1,
        **overrides,
    }

    with pytest.raises(ValueError, match="collection coverage"):
        analyze.analyze_in_memory(
            profile,
            [post],
            {
                "platform": "bilibili",
                "task_status": "COMPLETED",
                "collection_coverage": coverage,
            },
        )
