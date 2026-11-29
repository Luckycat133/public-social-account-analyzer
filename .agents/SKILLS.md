# Project Skill routing

The shipped analysis Skill lives in [skill/](../skill/SKILL.md). Development Skills live in [skill/claude-code-skills/](../skill/claude-code-skills/). A fresh checkout exposes each through a relative link in `.codex/skills/`. Other clients can read these sources or add their own ignored aliases under `.agents/skills/` or `.claude/skills/`.

| Skill | Use here for |
|---|---|
| `public-social-account-analyzer` | End-to-end public social account analysis workflow, CLI invocation contracts, evidence gates, and deliverable format |
| `python-stdlib` | Python 3.9+ stdlib-only scripts, pyproject packaging, type hints, package configuration, import paths |
| `pytest` | Pytest regression tests, mock platform transport, URL validation, stop_reason semantics, immutable workspace boundaries, report escaping |
| `social-media-analysis` | Platform adapters (Bilibili/Douyin/Weibo/Xiaohongshu), content classification, business insights, taxonomy drafts, immutable analysis workspaces |
| `web-scraping` | Public web scraping, collection adapters, Cookie handling, URL allowlist/canonicalization, browser fallback, rate limiting, retry strategies |

## Distribution

Use the [repository packaging checklist](../docs/guides/deployment-package-checklist.md) for the released `.skill` archive. Commit `d689457` introduced aliases for `github-release` and `python-pypi-package-builder` targeting local installations under `.agents/skills/`. Their source was never tracked in this repository. Version 0.9.8 removed those checkout aliases; developers may continue using their own installations.
