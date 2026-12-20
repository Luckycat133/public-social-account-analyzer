"""Manifest and split verification helpers for split_dataset.py."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def verify_splits(
    source_dir: str,
    val_dir: str,
    test_dir: str,
    manifest_path: str,
    *,
    datasets: Dict[str, str],
    eprint: Callable[..., None],
    read_jsonl: Callable[[str], List[Dict[str, Any]]],
    read_json_object: Callable[[str], Dict[str, Any]],
    validate_dataset_rows: Callable[[str, List[Dict[str, Any]], str], List[str]],
    validate_partition_ids: Callable[
        [str, List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]],
        List[str],
    ],
    validate_partition_groups: Callable[
        [str, List[Dict[str, Any]], List[Dict[str, Any]]], List[str]
    ],
    validate_p0_catalog: Callable[[Dict[str, Any]], List[str]],
    validate_p0_coverage: Callable[[Dict[str, Any], List[Dict[str, Any]]], List[str]],
    sha256_of_file: Callable[[str], str],
) -> int:
    """校验现有划分的 schema、ID 完整性、数量与文件校验和。"""
    if not os.path.exists(manifest_path):
        eprint(f"[ERROR] 未找到 manifest：{manifest_path}，请先执行一次划分。")
        return 2
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    datasets_list = manifest.get("datasets")
    if not isinstance(datasets_list, list):
        eprint("[INVALID] manifest datasets 清单必须是数组")
        print(json.dumps({"verify": "FAIL"}, ensure_ascii=False, indent=2))
        return 1
    names = [ds.get("dataset") for ds in datasets_list if isinstance(ds, dict)]
    expected_names = set(datasets)
    actual_names = set(names)
    if (
        len(names) != len(datasets_list)
        or len(names) != len(expected_names)
        or actual_names != expected_names
    ):
        missing = sorted(expected_names - actual_names)
        extra = sorted(name for name in actual_names - expected_names if isinstance(name, str))
        eprint(
            "[INVALID] manifest datasets 清单必须且只能覆盖 "
            f"{sorted(expected_names)}；缺失={missing}，额外={extra}"
        )
        print(json.dumps({"verify": "FAIL"}, ensure_ascii=False, indent=2))
        return 1

    entry_errors: List[str] = []
    for ds in datasets_list:
        name = ds["dataset"]
        for field in ("total", "validation_count", "test_count"):
            if field not in ds:
                entry_errors.append(f"{name} 字段 {field} 缺失")
                continue
            value = ds[field]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                entry_errors.append(f"{name} 字段 {field} 必须是非负整数")
        for field in ("source_sha256", "validation_sha256", "test_sha256"):
            if field not in ds:
                entry_errors.append(f"{name} 字段 {field} 缺失")
                continue
            value = ds[field]
            if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
                entry_errors.append(f"{name} 字段 {field} 必须是 64 位十六进制")
    if entry_errors:
        for error in entry_errors:
            eprint(f"[INVALID] {error}")
        print(json.dumps({"verify": "FAIL"}, ensure_ascii=False, indent=2))
        return 1

    governance = manifest.get("p0_governance")
    governance_errors: List[str] = []
    if not isinstance(governance, dict):
        governance_errors.append("manifest 缺少 p0_governance")
    else:
        root = os.path.dirname(source_dir)
        for path_field, hash_field in (
            ("requirements_path", "requirements_sha256"),
            ("coverage_path", "coverage_sha256"),
        ):
            relative_path = governance.get(path_field)
            expected_hash = governance.get(hash_field)
            if not isinstance(relative_path, str) or not relative_path:
                governance_errors.append(f"p0_governance {path_field} 无效")
                continue
            if not isinstance(expected_hash, str) or not _SHA256_RE.fullmatch(expected_hash):
                governance_errors.append(f"p0_governance {hash_field} 无效")
                continue
            full_path = os.path.join(root, relative_path)
            if not os.path.exists(full_path):
                governance_errors.append(f"P0 治理文件缺失: {full_path}")
            elif sha256_of_file(full_path) != expected_hash.lower():
                governance_errors.append(f"P0 治理文件校验和不匹配: {full_path}")
    if governance_errors:
        for error in governance_errors:
            eprint(f"[INVALID] {error}")
        print(json.dumps({"verify": "FAIL"}, ensure_ascii=False, indent=2))
        return 1

    ok = True
    for ds in datasets_list:
        name = ds["dataset"]
        source_path = os.path.join(source_dir, f"{name}.jsonl")
        validation_path = os.path.join(val_dir, f"{name}.jsonl")
        test_path = os.path.join(test_dir, f"{name}.jsonl")
        paths = [source_path, validation_path, test_path]

        if any(not os.path.exists(path) for path in paths):
            for path in paths:
                if not os.path.exists(path):
                    eprint(f"[MISMATCH] 文件缺失：{path}")
            ok = False
            continue

        source_rows = read_jsonl(source_path)
        validation_rows = read_jsonl(validation_path)
        test_rows = read_jsonl(test_path)
        schema_errors: List[str] = []
        schema_errors.extend(validate_dataset_rows(name, source_rows, source_path))
        schema_errors.extend(
            validate_dataset_rows(name, validation_rows, validation_path)
        )
        schema_errors.extend(validate_dataset_rows(name, test_rows, test_path))
        integrity_errors = list(schema_errors)
        if not schema_errors:
            integrity_errors.extend(
                validate_partition_ids(name, source_rows, validation_rows, test_rows)
            )
            integrity_errors.extend(
                validate_partition_groups(name, validation_rows, test_rows)
            )
            if name == "p0_cases":
                catalog_path = os.path.join(
                    os.path.dirname(source_dir), "p0_requirements.json"
                )
                if not os.path.exists(catalog_path):
                    integrity_errors.append(
                        f"{name} 缺少 P0 目录: {catalog_path}"
                    )
                else:
                    catalog = read_json_object(catalog_path)
                    integrity_errors.extend(validate_p0_catalog(catalog))
                    integrity_errors.extend(
                        validate_p0_coverage(catalog, source_rows)
                    )

        expected_counts = {
            "total": len(source_rows),
            "validation_count": len(validation_rows),
            "test_count": len(test_rows),
        }
        for field, actual in expected_counts.items():
            expected = ds[field]
            if expected != actual:
                integrity_errors.append(
                    f"{name} {field} 记录为 {expected}，实际为 {actual}"
                )

        for error in integrity_errors:
            eprint(f"[INVALID] {error}")
        if integrity_errors:
            ok = False

        checks = [
            (validation_path, ds["validation_sha256"].lower()),
            (test_path, ds["test_sha256"].lower()),
            (source_path, ds["source_sha256"].lower()),
        ]
        for path, expected in checks:
            if not os.path.exists(path):
                eprint(f"[MISMATCH] 文件缺失：{path}")
                ok = False
                continue
            actual = sha256_of_file(path)
            status = "OK" if actual == expected else "MISMATCH"
            if actual != expected:
                ok = False
                eprint(f"[{status}] {path}\n           期望 {expected}\n           实际 {actual}")
            else:
                eprint(f"[OK] {os.path.relpath(path)}")
    if ok:
        print(json.dumps({"verify": "PASS", "manifest": os.path.relpath(manifest_path)},
                         ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"verify": "FAIL"}, ensure_ascii=False, indent=2))
    return 1
