"""Schema, partition, and P0 coverage validation helpers for split_dataset.py."""

from __future__ import annotations

from typing import Any, Dict, List

DATASET_SCHEMAS: Dict[str, Dict[str, type]] = {
    "behavior_cases": {
        "id": str,
        "name": str,
        "platform": str,
        "category": str,
        "account_type": str,
        "prompt": str,
        "expected_output": str,
        "assertions": list,
    },
    "p0_cases": {
        "id": str,
        "name": str,
        "primary_p0_id": str,
        "p0_ids": list,
        "source_ref": str,
        "platform": str,
        "scenario_type": str,
        "scenario_group": str,
        "verification_type": str,
        "prompt": str,
        "expected_output": str,
        "assertions": list,
    },
    "trigger_should": {
        "id": str,
        "label": str,
        "platform": str,
        "query": str,
    },
    "trigger_should_not": {
        "id": str,
        "label": str,
        "category": str,
        "reason": str,
        "query": str,
    },
}

TRIGGER_LABELS = {
    "trigger_should": "should_trigger",
    "trigger_should_not": "should_not_trigger",
}

EXPECTED_P0_IDS = {
    "FR-001", "FR-002", "FR-003", "FR-004", "FR-005", "FR-006",
    "FR-008", "FR-009", "FR-010", "FR-011", "FR-012", "FR-013",
    "FR-015",
    "NFR-001", "NFR-002", "NFR-003", "NFR-004", "NFR-005",
    "NFR-006", "NFR-007",
    "AC-01", "AC-02", "AC-03", "AC-04", "AC-05", "AC-06", "AC-07",
    "AC-08", "AC-09", "AC-10",
}


def validate_dataset_rows(
    name: str,
    rows: List[Dict[str, Any]],
    path_label: str,
) -> List[str]:
    """按数据集契约检查必需字段、字段类型与 id 唯一性。"""
    errors: List[str] = []
    schema = DATASET_SCHEMAS[name]
    seen = set()

    for lineno, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f"{path_label}:{lineno} 顶层必须是 JSON 对象")
            continue

        row_id = row.get("id")
        if isinstance(row_id, str) and row_id in seen:
            errors.append(f"{path_label}:{lineno} 重复 id: {row_id}")
        if isinstance(row_id, str):
            seen.add(row_id)

        for field, expected_type in schema.items():
            value = row.get(field)
            if expected_type is str:
                if not isinstance(value, str) or not value.strip():
                    errors.append(
                        f"{path_label}:{lineno} 字段 {field} 必须是非空字符串"
                    )
            elif expected_type is list:
                if (
                    not isinstance(value, list)
                    or not value
                    or any(
                        not isinstance(item, str) or not item.strip()
                        for item in value
                    )
                ):
                    errors.append(
                        f"{path_label}:{lineno} 字段 {field} 必须是非空字符串数组"
                    )

        expected_label = TRIGGER_LABELS.get(name)
        if expected_label and row.get("label") != expected_label:
            errors.append(
                f"{path_label}:{lineno} 字段 label 必须为 {expected_label}"
            )
    return errors


def validate_partition_ids(
    name: str,
    source_rows: List[Dict[str, Any]],
    validation_rows: List[Dict[str, Any]],
    test_rows: List[Dict[str, Any]],
) -> List[str]:
    """检查 validation/test 互斥且完整覆盖 source。"""
    source_ids = {row["id"] for row in source_rows}
    validation_ids = {row["id"] for row in validation_rows}
    test_ids = {row["id"] for row in test_rows}
    errors: List[str] = []

    overlap = sorted(validation_ids & test_ids)
    missing = sorted(source_ids - validation_ids - test_ids)
    unknown = sorted((validation_ids | test_ids) - source_ids)
    if overlap:
        errors.append(f"{name} validation/test 交叉污染: {', '.join(overlap)}")
    if missing:
        errors.append(f"{name} source id 未被划分: {', '.join(missing)}")
    if unknown:
        errors.append(f"{name} 划分包含 source 外 id: {', '.join(unknown)}")
    return errors


def validate_partition_groups(
    name: str,
    validation_rows: List[Dict[str, Any]],
    test_rows: List[Dict[str, Any]],
) -> List[str]:
    """阻止同一语义场景组同时出现在开发集和留出集。"""
    if name != "p0_cases":
        return []
    validation_groups = {row["scenario_group"] for row in validation_rows}
    test_groups = {row["scenario_group"] for row in test_rows}
    overlap = sorted(validation_groups & test_groups)
    if not overlap:
        return []
    return [f"{name} validation/test 场景组交叉污染: {', '.join(overlap)}"]


def validate_p0_coverage(
    catalog: Dict[str, Any], rows: List[Dict[str, Any]]
) -> List[str]:
    """按 PRD 目录检查每项 P0 的数量、平台和场景覆盖门槛。"""
    requirements = catalog.get("requirements")
    if not isinstance(requirements, list):
        return ["P0 requirements 清单必须是数组"]

    errors: List[str] = []
    catalog_ids = {
        item.get("id") for item in requirements if isinstance(item, dict)
    }
    for row in rows:
        primary = row.get("primary_p0_id")
        p0_ids = row.get("p0_ids")
        if primary not in catalog_ids:
            errors.append(f"{row.get('id')} primary_p0_id 未在目录中: {primary}")
        if isinstance(p0_ids, list):
            unknown = sorted(set(p0_ids) - catalog_ids)
            if unknown:
                errors.append(
                    f"{row.get('id')} p0_ids 含未知编号: {', '.join(unknown)}"
                )
            if primary not in p0_ids:
                errors.append(
                    f"{row.get('id')} primary_p0_id 必须包含在 p0_ids 中"
                )

    for requirement in requirements:
        if not isinstance(requirement, dict):
            errors.append("P0 requirement 必须是对象")
            continue
        requirement_id = requirement.get("id")
        matched = [
            row for row in rows if requirement_id in row.get("p0_ids", [])
        ]
        min_cases = requirement.get("min_cases", 1)
        if len(matched) < min_cases:
            errors.append(
                f"{requirement_id} 缺少 P0 用例: 需要 {min_cases}，实际 {len(matched)}"
            )
        platforms = {row.get("platform") for row in matched}
        for platform in requirement.get("required_platforms", []):
            if platform not in platforms:
                errors.append(f"{requirement_id} 缺少平台覆盖: {platform}")
        scenario_types = {row.get("scenario_type") for row in matched}
        for scenario_type in requirement.get("required_scenario_types", []):
            if scenario_type not in scenario_types:
                errors.append(f"{requirement_id} 缺少场景覆盖: {scenario_type}")
    return errors


def validate_p0_catalog(catalog: Dict[str, Any]) -> List[str]:
    """校验目录精确覆盖 PRD V1.0 的全部 P0 编号。"""
    requirements = catalog.get("requirements")
    if not isinstance(requirements, list):
        return ["P0 requirements 清单必须是数组"]
    ids = [item.get("id") for item in requirements if isinstance(item, dict)]
    actual = set(ids)
    errors: List[str] = []
    missing = sorted(EXPECTED_P0_IDS - actual)
    extra = sorted(value for value in actual - EXPECTED_P0_IDS if isinstance(value, str))
    if missing:
        errors.append(f"P0 官方需求编号缺失: {', '.join(missing)}")
    if extra:
        errors.append(f"P0 目录包含非官方编号: {', '.join(extra)}")
    if len(ids) != len(actual):
        errors.append("P0 目录包含重复编号")
    for item in requirements:
        if not isinstance(item, dict):
            continue
        if item.get("priority") != "P0":
            errors.append(f"{item.get('id')} priority 必须为 P0")
    return errors


def build_p0_coverage_report(
    catalog: Dict[str, Any], rows: List[Dict[str, Any]], dataset_version: str
) -> Dict[str, Any]:
    """生成需求到用例的机器可读追踪矩阵，不冒充执行通过状态。"""
    requirement_rows: List[Dict[str, Any]] = []
    external_count = 0
    for requirement in catalog["requirements"]:
        requirement_id = requirement["id"]
        cases = [row for row in rows if requirement_id in row["p0_ids"]]
        verification_types = sorted(
            {row["verification_type"] for row in cases}
        )
        external = any(value.startswith("external_") for value in verification_types)
        if external:
            external_count += 1
        requirement_rows.append(
            {
                "id": requirement_id,
                "title": requirement["title"],
                "kind": requirement["kind"],
                "source_ref": requirement["source_ref"],
                "case_ids": [row["id"] for row in cases],
                "platforms": sorted({row["platform"] for row in cases}),
                "scenario_types": sorted(
                    {row["scenario_type"] for row in cases}
                ),
                "verification_types": verification_types,
                "execution_gate": (
                    "external_evidence_required" if external else "runnable_offline"
                ),
            }
        )
    covered = sum(1 for item in requirement_rows if item["case_ids"])
    required = len(requirement_rows)
    return {
        "schema": "public-social-account-analyzer/p0-coverage@1",
        "dataset_version": dataset_version,
        "coverage": {
            "required": required,
            "covered_by_cases": covered,
            "dataset_coverage_rate": round(covered / required, 4) if required else 0.0,
            "external_acceptance_required": external_count,
        },
        "status_semantics": {
            "dataset_coverage": "存在可执行或可填写的验收用例，不代表运行通过",
            "external_evidence_required": "必须由真实公开页面、人工真值或运营试用记录完成",
        },
        "requirements": requirement_rows,
    }
