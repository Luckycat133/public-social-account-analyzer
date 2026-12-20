# 部署与打包清单

离线打包器要求分发目录及其公开成员来自普通文件和目录。生成 `.skill` 前，将分发范围内的符号链接替换为要交付的实际文件。

本文件只处理 dev 与发布制品的同步。运行合同在 `skill/`，仓库级回归在 `tests/`；不要把两者混为同一个发布包。

## 两类制品

| 制品 | 包含内容 | 用途 |
| --- | --- | --- |
| `.skill` | `SKILL.md`、`VERSION`、`agents/`、`scripts/`、`references/`、`assets/` | 安装到 Agent 运行时 |
| 仓库 ZIP | 上述内容加 `tests/`、`skill/evals/`、`docs/`、`tools/` | 回归、审计与维护 |

标准 `.skill` 打包器会排除根级 `evals/`；因此不能把它当作"包含完整测试环境"的发布物。`skill/scripts/analysis/{analyze,normalize,render_report}.py` 是 `run_pipeline.py` 与 `collect.py` 在运行时实际 `from analysis.X import ...` 进来的分析引擎子包（通过 `sys.path` 指向 `scripts/` 目录加载）；0.9.2 由旧的 `scripts/legacy/` 改名而来，目录名现在反映真实职责。`scripts/README.md` 在 0.9.2 起已删除（与 SKILL.md 重复）。

项目维护 Skill、评测数据和仓库测试保留在检出目录中。具体模块见[架构清单](../architecture/STRUCTURE.md)。运行时归档成员由 [tools/package_skill.py](../../tools/package_skill.py) 的允许目录决定。

## 发布前检查

运行时与 `.skill` 打包/解包使用 Python 3.9+ 标准库。完整 pytest 验收使用 Python 3.10+ 开发环境；开发依赖不随运行时包分发。

从仓库根目录运行：

```bash
uv sync --locked --python 3.10
source .venv/bin/activate
python3 tools/check_markdown_links.py
python3 tools/skill_eval/split_dataset.py --verify
python3 -m pytest tests/ -q
git diff --check
```

完整 pytest 包含实际归档检查。线上平台可访问性、字段人工准确率、真实 OAuth 和运营试用需要各自的验收证据。

## 打包与解包验收

以下命令使用 Python 标准库打包，并在临时目录核对归档、版本和两个离线 CLI 入口。打包器要求新的输出路径。

```bash
package_tmp=$(mktemp -d)
package="$package_tmp/public-social-account-analyzer.skill"
python3 tools/package_skill.py "$package"
unzip -t "$package"
unzip -q "$package" -d "$package_tmp"
cmp skill/VERSION "$package_tmp/skill/VERSION"
mv "$package_tmp/skill" "$package_tmp/public-social-account-analyzer"
python3 "$package_tmp/public-social-account-analyzer/scripts/collect.py" --help
python3 "$package_tmp/public-social-account-analyzer/scripts/run_pipeline.py" --help
```

归档根为 `skill/`。对于按目录名发现 Skill 的客户端，使用与 frontmatter `name` 一致的解包目录 `public-social-account-analyzer/`。`pyproject.toml`、`uv.lock` 的本项目版本与包内 `VERSION` 应一致。仓库级 ZIP 另以 `public-social-account-analyzer-v<version>.zip` 命名。

## Python 打包边界

`pyproject.toml` 供 Python 开发工具使用；生成的 wheel 只收录 `skill/scripts/` 及其实际读取的 `VERSION`、`SKILL.md`、`assets/report-template.html`，排除评测夹具和开发 Skill。它没有新增 console-script，也不替代包含 agents 与 references 的正式 `.skill` 安装包。不要用伪造版本或空合同绕过安装缺文件错误。

CI 的 Python 3.9 作业实际构建并安装 wheel，在仓库之外核验版本与合同摘要，运行两个 CLI 的帮助入口以及已封存的 B 站离线夹具管线。该检查不用模型或真实平台，也不把开发依赖带入运行环境。

## 部署同步

优先让运行时入口软链接到开发目录，而不是维护手工副本。每次安装或更新后，确认运行时找到的是当前 `SKILL.md`，并运行：

```bash
python3 <installed-skill>/scripts/collect.py --help
```

独立副本必须重新执行“发布前检查”和“打包”两节。不要从历史 Skill 目录或旧工作区回填缺少的脚本；版本、`SKILL.md` 与引用文件必须来自同一包。

## 发生漂移时

| 现象 | 处理 |
| --- | --- |
| CLI 缺参数或引用文件缺失 | 重新安装当前 `.skill` 或修复软链接后再验证。 |
| 版本不一致 | 同步 `pyproject.toml` 与 `skill/VERSION`；采集入口从包内 `VERSION` 读取版本，不保留第二份代码常量。 |
| 测试失败 | 在仓库修复后重新打包；不在部署副本直接修改。 |
| 已存在旧 workspace | 保留为历史证据；新任务使用新输出目录，不能覆盖或把旧字节伪装成当前提交。 |
