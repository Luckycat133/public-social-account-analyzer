#!/usr/bin/env python3
"""Validate and import public Douyin Web-index evidence without network access.

The Skill/Agent obtains and verifies public evidence with the environment's Web
connector. This deterministic standard-library script validates the evidence
shape, allowed URLs, and field consistency, then writes artifacts consumed by
normalize.py, analyze.py and render_report.py.
It never logs in, launches a browser, calls Douyin, or fabricates metrics.
"""

from __future__ import annotations

from _import_index_snapshot_validation import (
    BEIJING,
    DIAGNOSTIC_CODE,
    EmptyEvidenceError,
    EvidenceError,
    SOURCE_KINDS,
    STOP_REASONS,
    _INDEX_ARTIFACTS,
    _PROFILE_FIELDS,
    _PROFILE_METRIC_FIELDS,
    _PUBLIC_COLLECTION_ARTIFACTS,
    _canonical_url,
    _date_bound,
    _date_window,
    _ensure_not_after,
    _is_douyin_host,
    _local_record_key,
    _nonnegative_int,
    _object,
    _optional_bool_or_text,
    _post_identity,
    _profile_freshness_baseline,
    _profile_identity,
    _text,
    _timestamp,
    _validate_account,
    validate_evidence,
)
from _import_index_snapshot_report import (
    _json_object_bytes,
    _json_text,
    _markdown_text,
    _merge_profile_overlay,
    _profile_overlay,
    _report_text,
    main,
    run,
)

__all__ = [
    "BEIJING",
    "DIAGNOSTIC_CODE",
    "EmptyEvidenceError",
    "EvidenceError",
    "SOURCE_KINDS",
    "STOP_REASONS",
    "main",
    "run",
    "validate_evidence",
]

if __name__ == "__main__":
    raise SystemExit(main())
