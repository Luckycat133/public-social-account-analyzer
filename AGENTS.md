# Public Social Account Analyzer
Ship only skill/ (scripts, references, assets, evals). Keep tests, docs and generated workspace/ at the repository root. Use Python 3.9+ stdlib at runtime, pytest for development. Production never calls LLMs. Seal external classification and business insight JSON by digest.

## Verification & Smoke Commands

```bash
python3 -m pytest tests/ -q                          # full regression (must be 100% green before commit)
python3 -m pytest tests/test_douyin.py -q            # focused module test
python3 tools/skill_eval/split_dataset.py --verify   # eval dataset split contract
git diff --check
# real-network public smoke only (normalize/analyze/render stay 100% offline & deterministic):
python3 skill/scripts/collect.py "https://space.bilibili.com/123456" --limit 5 --out workspace/smoke
```

## Invariants

- **Single source of truth for task constants**: Always import `TASK_STATUSES`, `STOP_REASONS`, `LABEL_MISSING`, `LABEL_UNKNOWN`, `ANALYZABLE_TASK_STATUSES`, `safe_*_label`, `validate_analysis_goal`, `new_task_id` from `skill/scripts/task_contract.py`—redeclaring them causes silent status/stop-reason drift across adapters and reports.
- **Create-only immutable workspaces**: Collection (`collect.py`) and analysis (`run_pipeline.py`) are independent create-only commits (`--input` must be a sealed workspace; `--output` must not exist) so failed runs never overwrite or corrupt prior evidence. Legacy `normalize.py`/`analyze.py`/`render_report.py` intentionally reject sealed workspaces—use `run_pipeline.py`.
- **Two-phase model workflow**: `--with-llm-tax` → write `taxonomy-results.json` outside workspace → `--classification-results` (digest-verified & sealed) → `--with-business-insights` → write `business-insight-results.json` → `--business-insight-results`. Resume (`--resume --out`) requires matching platform + canonical URL passing `verify_committed_workspace`.
- **No fabricated success & strict credential isolation**: Missing/invalid `collection_status` degrades to `PARTIAL`; unit tests must mock network transport (never depend on live network). Never log or leak `DOUYIN_OPENAPI_ACCESS_TOKEN`, cookies, signed URLs, private raw data, or generated `workspace/` payloads; `browser_backend.py` is fallback-only and never persists cookies/headers/bodies.
- **New artifact registration**: Any new collected artifact path must be added to both `ANALYSIS_REQUIRED_ARTIFACTS`/`ANALYSIS_OPTIONAL_ARTIFACTS` in `skill/scripts/immutable_workspace.py` and `docs/guides/deployment-package-checklist.md` §1, otherwise strict delivery validation will reject it.

## Delivery
- Entry scripts → collectors → base.py, _constants.py, _utils.py. Use four spaces, public type hints and Conventional Commits.
- **PRD AC-01…AC-10 evidence**: AC-01/AC-02 require real sealed `workspace/<platform>-<id>-<date>/` (`.complete` + `manifest.json`); AC-03/AC-06 require `tests/manual_accuracy_check.py prepare|verify` bound to two immutable commits (source↔CSV self-consistency is NOT human truth); AC-10 uses `docs/guides/operations-trial-template.md`. Never mark AC PASS with placeholders.
- **Pre-release drift check**: Run [docs/guides/deployment-package-checklist.md](docs/guides/deployment-package-checklist.md) to verify the archive from a fresh checkout, its extracted CLI and the full `pytest` suite.

[Development skills](.agents/SKILLS.md) · [Architecture](docs/architecture/STRUCTURE.md) · [Analysis](skill/SKILL.md) · [Usage](USAGE.md) · [PRD](docs/prd/需求实现状态与抖音能力边界.md) · [Acceptance](docs/guides/prd-v1.0-acceptance-test-plan.md)
