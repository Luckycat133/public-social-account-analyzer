"""Regression tests for standalone model-result validation contracts."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from analysis import analyze
from immutable_workspace import ANALYSIS_ARTIFACTS, ImmutableWorkspace
import run_pipeline
import task_contract as contract
import validate_model_results as validator

from _analysis_pipeline_helpers import _collection as _other_collection, _tree_snapshot
from test_business_insights import (
    _business_result, _classification_payload, _collection, _minimal_template, _posts,
)


def test_enum_alignment():
    tax_format = getattr(contract, "TAX_FORMAT", None)
    tax_funnel = getattr(contract, "TAX_FUNNEL", None)
    tax_hook = getattr(contract, "TAX_HOOK", None)
    assert tax_format is not None
    assert tax_funnel is not None
    assert tax_hook is not None
    assert getattr(validator, "TAX_FORMAT", None) is tax_format
    assert getattr(validator, "TAX_FUNNEL", None) is tax_funnel
    assert getattr(validator, "TAX_HOOK", None) is tax_hook
    assert analyze._TAX_FORMAT is tax_format
    assert analyze._TAX_FUNNEL is tax_funnel
    assert analyze._TAX_HOOK is tax_hook


def _make_draft(tmp_path, kind, *, collection=None):
    source, digest = _collection(tmp_path) if collection is None else collection
    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_bytes(_classification_payload())
    business = tmp_path / "business.json"
    payload = _business_result(digest, hashlib.sha256(taxonomy.read_bytes()).hexdigest())
    business.write_text(json.dumps(payload), encoding="utf-8")
    draft = tmp_path / "draft"
    run_pipeline.run_pipeline(
        str(source), str(draft), template_text=_minimal_template(),
        with_taxonomy_prompt=True, classification_results_path=str(taxonomy),
        with_business_insights=True,
    )
    result = taxonomy if kind == "taxonomy" else business
    return draft / "analysis.json", source, result


@pytest.fixture(params=["taxonomy", "business"])
def source_pair(tmp_path, request):
    return _make_draft(tmp_path, request.param)


def _lint(analysis, model_result, collection):
    command = [
        sys.executable, "-E", "-S", "-B", str(Path(validator.__file__)),
        "--analysis", str(analysis), f"--{model_result.stem}", str(model_result),
    ]
    if collection is not None:
        command.extend(["--collection", str(collection)])
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert not result.stderr
    return result.returncode, json.loads(result.stdout)


@pytest.mark.parametrize("sealed", [True, False], ids=["same-post-ids", "unsealed"])
def test_sealed_draft_rejects_other_collection(tmp_path, source_pair, sealed):
    analysis, source, model_result = source_pair
    if sealed:
        # Even identical posts do not make another collection the draft's source.
        other, _ = _other_collection(
            tmp_path, name="other", posts=_posts(), task_overrides={"task_id": "next-task"},
        )
        posts = "source/posts.jsonl"
        assert (other / posts).read_bytes() == (source / posts).read_bytes()
    else:
        other = tmp_path / "loose"
        shutil.copytree(source / "source", other / "source")
    before = _tree_snapshot(tmp_path)
    code, result = _lint(analysis, model_result, other)
    assert _tree_snapshot(tmp_path) == before
    assert code == 2
    assert result["valid"] is False and result["error_count"] == 1
    assert result["errors"][0].startswith("collection:")


def test_linter_accepts_relocated_source_and_preserves_legacy_modes(tmp_path, source_pair):
    analysis, source, model_result = source_pair
    relocated = shutil.copytree(source, tmp_path / "copy")
    loose = tmp_path / "legacy"
    shutil.copytree(source / "source", loose / "source")
    detached = shutil.copyfile(analysis, loose / "analysis.json")
    before = _tree_snapshot(tmp_path)
    expected = (0, {"valid": True, "error_count": 0, "errors": []})
    assert _lint(analysis, model_result, source) == expected
    assert _lint(analysis, model_result, relocated) == expected
    assert _lint(analysis, model_result, None) == expected
    assert _lint(detached, model_result, loose) == expected
    assert _tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("missing", [
    (".complete",),
    ("manifest.json",),
    (".complete", "manifest.json"),
], ids=["missing-marker", "missing-manifest", "sidecars-only"])
def test_incomplete_draft_is_not_legacy(tmp_path, source_pair, missing):
    analysis, source, result = source_pair
    copy = shutil.copytree(analysis.parent, tmp_path / "copy", ignore=shutil.ignore_patterns(*missing))
    before = _tree_snapshot(tmp_path)
    code, report = _lint(copy / "analysis.json", result, source)
    assert _tree_snapshot(tmp_path) == before
    assert code == 2 and report["valid"] is False
    assert report["errors"][0].startswith("collection:")


def test_detached_draft_does_not_accept_incomplete_selected_collection(tmp_path, source_pair):
    analysis, source, result = source_pair
    detached = tmp_path / "legacy"
    detached.mkdir()
    copied = shutil.copyfile(analysis, detached / "renamed-analysis.json")
    partial = shutil.copytree(source, tmp_path / "partial", ignore=shutil.ignore_patterns(".complete"))
    before = _tree_snapshot(tmp_path)
    assert _lint(copied, result, source)[0] == 0
    assert _lint(copied, result, partial)[0] == 2
    assert _tree_snapshot(tmp_path) == before


def test_loose_draft_with_unverified_task_binding_is_rejected(tmp_path, source_pair):
    analysis, source, result = source_pair
    partial = tmp_path / "partial"
    partial.mkdir()
    copied = shutil.copyfile(analysis, partial / "analysis.json")
    shutil.copyfile(analysis.with_name("task.json"), partial / "task.json")
    before = _tree_snapshot(tmp_path)
    assert _lint(copied, result, source)[0] == 2
    assert _tree_snapshot(tmp_path) == before


def _reseal_draft(target, draft, *, task_digest, provenance_digest, legacy=False):
    """Produce a complete older-format envelope, or reseal a conflicting export."""
    digest_key = "collection_commit_sha256"
    provenance_path = "source/collection-provenance.json"
    with ImmutableWorkspace.reserve(
        str(target), allowed_artifacts=ANALYSIS_ARTIFACTS,
    ) as output:
        for path, payload in _tree_snapshot(draft).items():
            if path not in ANALYSIS_ARTIFACTS:
                continue
            if path in ("task.json", provenance_path):
                new_digest = task_digest if path == "task.json" else provenance_digest
                data = json.loads(payload)
                if new_digest == "absent":
                    data.pop(digest_key, None)
                else:
                    data[digest_key] = new_digest
                if legacy and path == provenance_path:
                    data.pop("source_format", None)
                    data.pop("source_manifest_artifacts", None)
                payload = json.dumps(data).encode("utf-8")
            if path == "business-context.json" and task_digest == provenance_digest == "absent":
                data = json.loads(payload)
                data.pop(digest_key, None)
                payload = json.dumps(data).encode("utf-8")
            with output.open_binary(path) as stream:
                stream.write(payload)
        output.commit()
    return target / "analysis.json"


@pytest.mark.parametrize("metadata", ["task", "provenance"])
def test_complete_one_digest_old_draft_still_compares_sources(tmp_path, source_pair, metadata):
    analysis, source, result = source_pair
    digest = json.loads(analysis.with_name("task.json").read_bytes())["collection_commit_sha256"]
    old = _reseal_draft(
        tmp_path / "old", analysis.parent,
        task_digest=digest if metadata == "task" else "absent",
        provenance_digest=digest if metadata == "provenance" else "absent",
    )
    other, _ = _other_collection(
        tmp_path, name="other", posts=_posts(), task_overrides={"task_id": "next-task"},
    )
    before = _tree_snapshot(tmp_path)
    assert _lint(old, result, source)[0] == 0
    assert _lint(old, result, other)[0] == 2
    assert _tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("task_digest", ["f" * 64, None], ids=["conflicting", "invalid"])
def test_inconsistent_sealed_draft_binding_is_not_ignored(tmp_path, source_pair, task_digest):
    analysis, source, result = source_pair
    digest = json.loads(analysis.with_name("task.json").read_bytes())["collection_commit_sha256"]
    old = _reseal_draft(
        tmp_path / "erroneous", analysis.parent,
        task_digest=task_digest, provenance_digest=digest,
    )
    before = _tree_snapshot(tmp_path)
    assert _lint(old, result, source)[0] == 2
    assert _tree_snapshot(tmp_path) == before


def test_complete_unbound_legacy_stays_compatible(tmp_path, source_pair):
    analysis, source, result = source_pair
    old = _reseal_draft(
        tmp_path / "old", analysis.parent, task_digest="absent", provenance_digest="absent", legacy=True,
    )
    loose = tmp_path / "legacy"
    shutil.copytree(source / "source", loose / "source")
    before = _tree_snapshot(tmp_path)
    assert _lint(old, result, loose)[0] == 0
    assert _tree_snapshot(tmp_path) == before


def test_current_provenance_with_missing_digests_is_not_legacy(tmp_path, source_pair):
    analysis, source, result = source_pair
    draft = _reseal_draft(
        tmp_path / "incomplete", analysis.parent,
        task_digest="absent", provenance_digest="absent",
    )
    before = _tree_snapshot(tmp_path)
    assert _lint(draft, result, source)[0] == 2
    assert _tree_snapshot(tmp_path) == before


@pytest.fixture
def business_source(tmp_path):
    return _make_draft(tmp_path, "business")


def _formal_preflight(source, workspace, business):
    return subprocess.run([
        sys.executable, "-E", "-S", "-B", str(Path(run_pipeline.__file__)),
        "--input", str(source), "--validate-only", "--with-llm-tax",
        "--classification-results", str(workspace / "taxonomy.json"),
        "--with-business-insights", "--business-insight-results", str(business),
    ], capture_output=True, text=True, check=False)


@pytest.mark.parametrize("raw, excerpt, expected", [
    ("前排|内容分析", "内容分析", 0),
    (" #前排 ; #内容分析 ", "内容分析", 0),
    ("前排|内容分析", "内容", 2),
    ("前排|内容分析", "前排|内容分析", 2),
    (["前排|内容分析"], "前排|内容分析", 0),
    (["前排|内容分析"], "内容分析", 2),
], ids=["pipe", "trim-hash", "substring", "joined", "literal-pipe", "inside-literal"])
def test_business_hashtag_evidence_matches_pipeline(tmp_path, raw, excerpt, expected):
    posts = _posts()
    posts[0]["hashtags"] = raw
    collection = _other_collection(tmp_path, posts=posts, task_overrides={"requested_limit": len(posts)})
    analysis, source, result = _make_draft(tmp_path, "business", collection=collection)
    payload = json.loads(result.read_bytes())
    payload["topic_ideas"][0]["evidence"] = [
        {"post_id": "01", "source_field": "hashtags", "excerpt": excerpt},
    ]
    result.write_text(json.dumps(payload), encoding="utf-8")
    before = _tree_snapshot(tmp_path)
    formal = _formal_preflight(source, tmp_path, result)
    implicit = _lint(analysis, result, None)
    code, report = _lint(analysis, result, source)
    assert _tree_snapshot(tmp_path) == before
    assert formal.returncode == implicit[0] == expected
    assert code == expected, report
    if expected:
        assert "not source-bound" in formal.stderr
        assert any("not source-bound" in error for error in report["errors"])


def _next_business_source(tmp_path):
    _, digest = _other_collection(
        tmp_path, name="next", posts=_posts(), task_overrides={"task_id": "next-task"},
    )
    return digest


def _rewrite_business_draft(target, analysis, context):
    with ImmutableWorkspace.reserve(
        str(target), allowed_artifacts=ANALYSIS_ARTIFACTS,
    ) as draft:
        for name, data in _tree_snapshot(analysis.parent).items():
            if name not in ANALYSIS_ARTIFACTS:
                continue
            with draft.open_binary(name) as stream:
                stream.write(json.dumps(context).encode() if name == "business-context.json" else data)
        draft.commit()
    return target / "analysis.json"


@pytest.mark.parametrize("with_collection", [False, True], ids=["draft-only", "with-source"])
def test_half_moved_business_context_cannot_bind_source(tmp_path, business_source, with_collection):
    analysis, source, result = business_source
    partial = tmp_path / "partial"
    partial.mkdir()
    loose_analysis = shutil.copyfile(analysis, partial / "analysis.json")
    key = "collection_commit_sha256"
    other_digest = _next_business_source(tmp_path)
    for origin, dest in [
        (analysis.with_name("business-context.json"), partial / "business-context.json"),
        (result, partial / "business.json"),
    ]:
        metadata = json.loads(origin.read_bytes())
        metadata[key] = other_digest
        dest.write_text(json.dumps(metadata), encoding="utf-8")
    before = _tree_snapshot(tmp_path)
    assert _formal_preflight(source, tmp_path, partial / "business.json").returncode == 2
    code, report = _lint(loose_analysis, partial / "business.json", source if with_collection else None)
    assert _tree_snapshot(tmp_path) == before
    assert code == 2
    assert report["valid"] is False and report["error_count"] == 1
    assert report["errors"][0].startswith("collection:")


@pytest.mark.parametrize("with_collection", [False, True], ids=["draft-only", "with-source"])
@pytest.mark.parametrize("key", ["collection_commit_sha256", "classification_results_sha256"])
def test_business_context_must_agree_with_verified_origin(tmp_path, business_source, with_collection, key):
    analysis, source, result = business_source
    context = json.loads(analysis.with_name("business-context.json").read_bytes())
    payload = json.loads(result.read_bytes())
    if key == "collection_commit_sha256":
        unrelated = _next_business_source(tmp_path)
    else:
        # A re-export of precisely the same taxonomy has different original bytes.
        unrelated = hashlib.sha256(_classification_payload() + b"\n").hexdigest()
    assert context[key] == payload[key] and context[key] != unrelated
    context[key] = payload[key] = unrelated
    other_analysis = _rewrite_business_draft(tmp_path / "reassembled", analysis, context)
    result.write_text(json.dumps(payload), encoding="utf-8")
    before = _tree_snapshot(tmp_path)
    formal = _formal_preflight(source, tmp_path, result)
    assert formal.returncode == 2 and f"{key} binding is invalid" in formal.stderr
    code, report = _lint(other_analysis, result, source if with_collection else None)
    assert _tree_snapshot(tmp_path) == before
    assert code == 2
    assert report["valid"] is False and report["error_count"] == 1
    assert key in report["errors"][0]


def test_business_result_without_selected_collection_still_uses_verified_digests(tmp_path, business_source):
    analysis, source, result = business_source
    before = _tree_snapshot(tmp_path)
    assert _formal_preflight(source, tmp_path, result).returncode == 0
    assert _lint(analysis, result, None)[0] == 0
    assert _lint(analysis, result, source)[0] == 0
    assert _tree_snapshot(tmp_path) == before
    key = "classification_results_sha256"
    payload = json.loads(result.read_bytes())
    payload[key] = hashlib.sha256(_classification_payload() + b"\n").hexdigest()
    result.write_text(json.dumps(payload), encoding="utf-8")
    before = _tree_snapshot(tmp_path)
    assert _formal_preflight(source, tmp_path, result).returncode == 2
    code, report = _lint(analysis, result, None)
    assert code == 2 and any(key in error for error in report["errors"])
    assert _tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("with_collection", [False, True], ids=["draft-only", "with-source"])
def test_pending_business_context_is_not_completed_classification(tmp_path, business_source, with_collection):
    analysis, source, result = business_source
    pending = tmp_path / "pending"
    run_pipeline.run_pipeline(
        str(source), str(pending), template_text=_minimal_template(),
        with_taxonomy_prompt=True, with_business_insights=True,
    )
    assert json.loads((pending / "business-context.json").read_bytes())["classification_results_sha256"] is None
    assert json.loads((pending / "analysis.json").read_bytes())["classification_status"] == "pending-model"
    before = _tree_snapshot(tmp_path)
    code, report = _lint(pending / analysis.name, result, source if with_collection else None)
    assert _tree_snapshot(tmp_path) == before
    assert code == 2
    assert report["valid"] is False and report["error_count"] == 1
    assert "completed classification" in report["errors"][0]


@pytest.mark.parametrize("with_collection", [False, True], ids=["draft-only", "with-source"])
def test_unbound_legacy_business_context_keeps_preview(tmp_path, business_source, with_collection):
    analysis, source, result = business_source
    detached = tmp_path / "legacy"
    detached.mkdir()
    copied = shutil.copyfile(analysis, detached / "analysis.json")
    ctx_path = analysis.with_name("business-context.json")
    context = json.loads(ctx_path.read_bytes())
    context.pop("collection_commit_sha256")
    (detached / ctx_path.name).write_text(json.dumps(context), encoding="utf-8")
    before = _tree_snapshot(tmp_path)
    assert _lint(copied, result, source if with_collection else None)[0] == 0
    assert _tree_snapshot(tmp_path) == before


def test_business_context_is_not_needed_as_digest_authority(tmp_path, business_source):
    analysis, source, result = business_source
    context = json.loads(analysis.with_name("business-context.json").read_bytes())
    payload = json.loads(result.read_bytes())
    key = "collection_commit_sha256"
    context.pop(key)
    context.pop("classification_results_sha256")
    reexport = _rewrite_business_draft(tmp_path / "reexport", analysis, context)
    assert _lint(reexport, result, source)[0] == 0
    payload[key] = _next_business_source(tmp_path)
    result.write_text(json.dumps(payload), encoding="utf-8")
    before = _tree_snapshot(tmp_path)
    assert _formal_preflight(source, tmp_path, result).returncode == 2
    assert _lint(reexport, result, source)[0] == 2
    assert _tree_snapshot(tmp_path) == before
