# 项目结构与模块清单

本文档说明 `public-social-account-analyzer` 的目录组织、各模块职责与依赖关系。优化目标：分层清晰、无循环依赖、命名规范一致、便于维护与扩展。

## 目录

- [目录树](#目录树)
- [分层架构](#分层架构)
- [模块清单](#模块清单)
  - [编排层](#编排层)
  - [适配器层](#适配器层)
  - [共享层](#共享层)
- [命名规范](#命名规范)
- [采集流水线](#采集流水线)
- [边界与约束](#边界与约束)
- [测试](#测试)
- [参见](#参见)

## 目录树

```text
public-social-account-analyzer/
├── README.md                              # 项目主说明（Standard Readme）
├── USAGE.md                               # 使用指南与故障排查
├── CHANGELOG.md                           # 变更日志（Keep a Changelog v1.1.0）
├── ROADMAP.md                             # 历史路线图与当前能力状态
├── pyproject.toml                         # Python 项目与 pytest 配置
├── TESTING.md                             # 分层测试与发布前验证方法
├── .claude/workflows/                     # Claude Code 本地开发工作流
│   └── social-smoke-test.js               # 四平台公开采集、事实交付与泄漏检查
├── docs/                                  # 文档总目录（导航见 docs/README.md）
│   ├── README.md                         # 文档地图与命名规范
│   ├── architecture/                     # 架构、模块与依赖
│   │   └── STRUCTURE.md               # 本文件：目录结构与模块清单
│   ├── acceptance/                      # 长期保留的验收摘要与记录索引
│   ├── guides/                          # 使用、部署、运营指南
│   └── prd/                            # PRD 正本与当前需求实现状态
├── tests/                                 # pytest 回归与人工验收工具；数量以发布日志为准
│   ├── conftest.py                        # 注入 skill/scripts/ 的测试导入配置
│   ├── test_*.py                          # 采集、分析、报告、安全和工作区合同
│   └── manual_accuracy_check.py           # AC-03 / AC-06 外部人工真值工具
├── tools/                                 # 开发辅助工具
│   ├── demo/                              # 冻结报告的本地 Ollama 演示 runner
│   └── skill_eval/                        # Skill 行为聚合与自然提示触发工具
│       ├── codex_trigger.py               # Terra/low 临时上下文触发评测器
│       ├── runner.py                      # 有/无 Skill 隔离运行器
│       ├── aggregate.py                   # 重复运行与评分聚合器
│       └── split_dataset.py               # 评测数据划分与清单校验（不随 Skill 发布）
├── dist/                                  # 当前分发包；Git 忽略，可由 skill/ 再生
├── archive/                               # 本地敏感原始对照；Git 忽略，不参与发布
├── workspace/                             # 任务执行时按需生成，不属于源码
└── skill/                                 # AI Agent 纯净技能包（Agent Skills 规范）
    ├── SKILL.md                           # 精简入口、触发边界、安全门与按需参考路由
    ├── VERSION                            # Skill 语义版本
    ├── agents/openai.yaml                 # Codex UI 元数据与默认调用提示
    ├── scripts/                           # Python 执行脚本
    │   ├── collect.py                     # 通用采集入口；平台级范围默认值
    │   ├── bounded_attempt_runner.py      # 完整模式的有界重试与最佳证据选择
    │   ├── collect_bilibili_complete.py  # B站完整采集与有界重试编排
    │   ├── collect_douyin_complete.py    # 抖音完整采集与有界重试编排
    │   ├── collect_douyin_authorized.py   # 抖音账号本人 OpenAPI 入口
    │   ├── import_index_snapshot.py       # 抖音公开索引证据导入
    │   ├── analysis/                      # 离线归一化、分析与报告
    │   │   ├── normalize.py               # 归一化（FR-008）
    │   │   ├── analyze.py                 # 指标/模型合同编排与兼容导出
    │   │   ├── business.py                # 业务洞察证据、模板与外部结果合同
    │   │   ├── comments.py                # 评论证据、采样和外部语义结果校验
    │   │   ├── evidence.py                # 作品证据 URL、来源与完整性
    │   │   ├── numeric.py                 # 分位数与有限数值舍入
    │   │   ├── compare.py                 # 多份冻结分析比较
    │   │   ├── pattern_library.py         # 跨分析内容模式汇总
    │   │   ├── render_report.py           # Markdown + HTML 报告渲染
    │   │   ├── _report_performance.py     # 高低表现组、双轴与审计表的双格式渲染
    │   │   └── report_charts.py           # 报告图表与仪表盘
    │   ├── run_pipeline.py                # 推荐的不可变分析编排入口
│   ├── _pipeline_helpers.py           # 流水线纯负载解析与读取辅助
│   ├── _pipeline_stages.py            # 流水线阶段状态、报告与校验辅助
│   ├── _pipeline_cli.py               # 流水线 CLI 参数解析与分发
    │   ├── immutable_workspace.py         # create-only 提交与核验协议
    │   ├── execution_timing.py            # 结构化总耗时与阶段耗时
    │   ├── skill_metadata.py              # 包内 VERSION 与 SKILL.md 摘要
    │   ├── csv_contract.py                # 规范 CSV 合同
    │   ├── task_contract.py               # 任务状态与停止原因合同
    │   └── collectors/                    # 平台采集适配器子包
    │       ├── __init__.py                # 包标识（空）
    │       ├── base.py                    # BaseCollector 抽象基类
    │       ├── _constants.py              # 共享常量（时区 + stop_reason 枚举）
    │       ├── _utils.py                  # 共享纯函数
    │       ├── _cookie_http.py            # 微博/小红书 Cookie HTTPS 首跳与拒绝重定向
    │       ├── _cookie_storage.py         # Cookie 缓存的原子私有写入
    │       ├── adapter_registry.py        # 可选平台适配器注册
    │       ├── cookie_loader.py           # 平台 Cookie 路由
    │       ├── bilibili.py                # B站业务层（BilibiliCollector + 字段构建）
    │       ├── douyin.py                  # 抖音适配器（DouyinCollector）
    │       ├── douyin_cookies.py          # 用户授权 Cookie 文件的有界解析与净化
    │       ├── douyin_openapi.py          # 抖音账号本人官方接口适配器
    │       ├── _douyin_browser_transport.py # 抖音临时浏览器公开传输
    │       ├── _douyin_detail_contract.py # 抖音作品详情身份合同
    │       ├── url_policy.py              # 跨平台 URL 安全策略
    │       ├── weibo.py                   # 微博公开 AJAX 适配器（默认启用）
    │       ├── xiaohongshu.py             # 小红书新旧主页状态与批量卡片适配器
    │       ├── platform_cookies.py         # 微博/小红书 Cookie 有界解析与请求头组装
    │       └── browser_backend.py         # 标准库 CDP 临时浏览器后端
    ├── references/                        # 领域数据模型与分析规则规范
    │   ├── workflow.md                    # 真实采集、模型分工与 final 交付工作流
    │   ├── analysis-rules.md              # 分析规则路由
    │   ├── metrics-and-sampling.md        # 样本、节奏与指标
    │   ├── model-insights.md              # 分类、高低表现与业务洞察
    │   ├── comment-insights.md            # 评论证据与语义
    │   ├── data-schema.md                 # 数据合同路由
    │   ├── artifact-contract.md           # 工作区、Task 与覆盖账本
    │   ├── collection-schema.md           # Profile/Post/Metrics/枚举
    │   ├── analysis-schema.md             # 分析输出 JSON 合同
    │   ├── exceptions.md                  # stop_reason 决策表与异常语义
    │   └── platforms/                     # 按平台按需加载的采集知识库
    │       ├── bilibili.md
    │       ├── douyin.md
    │       ├── weibo.md
    │       └── xiaohongshu.md
    ├── assets/
    │   └── report-template.html           # HTML 仪表盘模板
    └── evals/                             # 评估与验收测试用例
        ├── README.md                      # 评估分层与运行边界
        ├── evals.json                     # 评估配置
        ├── description_train.json         # 描述优化训练集（60%，仅此集驱动修改）
        ├── description_validation.json    # 描述优化留出验证集（40%）
        └── datasets/                      # 分层随机划分的数据集与使用规范
            ├── README.md                  # 数据集说明与治理边界
            ├── CHANGELOG.md               # 数据集语义版本记录
            ├── config.example.json        # 路径配置示例
            ├── source/                    # 主数据池
            ├── test_data/                 # held-out 留出验收集
            ├── validation_data/           # 开发迭代集
            └── manifest.json              # 校验和与划分清单
```

## 分层架构

系统按职责分为四层，代码依赖保持单向，**无循环依赖**：

```text
┌─────────────────────────────────────────────────────────┐
│  编排层（entry scripts）                                  │
│  collect.py · complete wrappers · run_pipeline.py · authorized/import entries │
└────────────────────────┬────────────────────────────────┘
                         │ collect.py 加载具体 collectors；其余脚本消费任务产物
┌────────────────────────▼────────────────────────────────┐
│  适配器层（collectors/）                                  │
│  bilibili.py · douyin.py · douyin_openapi.py · weibo.py · xiaohongshu.py │
│  _douyin_browser_transport.py · browser_backend.py       │
└────────────────────────┬────────────────────────────────┘
                         │ from ._constants / ._utils / .base
┌────────────────────────▼────────────────────────────────┐
│  共享层（collectors/_*）                                  │
│  _constants.py（时区 + stop_reason 枚举）                 │
│  _utils.py（now_iso / parse_int / ts_to_iso / hashtags） │
│  base.py（BaseCollector ABC）                            │
└─────────────────────────────────────────────────────────┘
                         │
┌────────────────────────▼────────────────────────────────┐
│  规范层（references/ — 文档，非代码）                      │
│  schema/rule routers · focused contracts · platforms/   │
└─────────────────────────────────────────────────────────┘
```

**依赖规则**：
- 上层可依赖下层，下层不得反向依赖上层
- 适配器层通过 `BaseCollector` 抽象基类实现多态；`collect.py` 负责显式加载具体适配器
- `bilibili.py` 是 B站采集、HTTP/WBI 传输、错误映射与任务级断路器的单一实现；平台保护响应不会触发浏览器降级
- 采集工作区与分析工作区分别提交；`run_pipeline.py` 只读核验前者，再创建后者
- taxonomy、business-insight 与 comment-insight 输入由执行 Agent 在已提交目录外生成，脚本只负责严格校验、摘要绑定和封存

## 模块清单

### 编排层（skill/scripts/）

| 模块 | 职责 | 关键符号 |
|:---|:---|:---|
| `collect.py` | 采集入口：根据 URL 路由到适配器，采集资料与内容列表/详情；省略范围时 B站/抖音使用有界完整模式，微博/小红书默认 30 条；支持增量续采、密封中断 checkpoint 与日期过滤 | `run()` · `main()` · `_load_adapters()` · `_write_collection_checkpoint()` · `_merge_incremental()` |
| `collect_bilibili_complete.py` | B站默认完整采集编排；每个 attempt 新建不可变工作区，对受控平台保护结果执行 30/60 秒重试并选择最佳证据 | `run_attempts()` · `main()` |
| `collect_douyin_complete.py` | 抖音默认完整采集编排；支持用户授权 Cookie 文件，仅对根级频控/访问限制执行有界重试 | `run_attempts()` · `main()` |
| `collect_douyin_authorized.py` | 账号本人授权入口：同次 OAuth 的 token + open_id 身份回证与官方公开视频分页 | `run()` · `main()` |
| `import_index_snapshot.py` | 将 Agent 已核验的公开索引证据导入为非穷尽、可审计采集提交 | `run()` · `main()` |
| `run_pipeline.py` | 推荐分析入口：只读核验采集提交，在新目录完成归一化、分析、渲染、验证与提交 | `run_pipeline()` · `main()` |
| `_pipeline_helpers.py` | 流水线 JSON/JSONL 负载解析与读取辅助 | `_helper_json_object()` · `_helper_read_results_bytes()` |
| `_pipeline_stages.py` | 流水线阶段状态、交付摘要、报告生成与校验辅助 | `_stage_run_phase()` · `_stage_validate_output_payloads()` |
| `_pipeline_cli.py` | 流水线 CLI 参数解析与分发 | `build_pipeline_parser()` · `dispatch_pipeline_cli()` |
| `analysis/normalize.py` | 各平台原始字段 → 统一数据模型；内存 API 由流水线使用，legacy CLI 不修改已密封工作区 | `normalize_in_memory()` · `normalize_post()` · `dedup_posts()` |
| `analysis/analyze.py` | 确定性指标，以及 taxonomy、business-insight 与 comment-insight prompt/result 严格合同；无 LLM、无网络 | `analyze_in_memory()` · `build_taxonomy_prompt()` · `validate_business_insight_results()` · `validate_comment_insight_results()` |
| `analysis/render_report.py` | 从已校验对象生成同合同的 Markdown 与 HTML 报告 | `render_in_memory()` · `build_metrics_dashboard()` · `build_strategy()` |
| `immutable_workspace.py` | create-only 工作区、manifest SHA-256、`.complete` 提交与 identity-bound 读取 | `ImmutableWorkspace` · `VerifiedWorkspaceReader` |
| `execution_timing.py` | 带时区起止时间、monotonic 总耗时和固定阶段累计 | `ExecutionTimer` |

### 分析域（skill/scripts/analysis/）

`analyze.py` 保留原函数、常量导入接口并编排分析；纯领域模块不反向导入它。依赖为 `analyze → comments/business → evidence → numeric`，`analyze` 也直接调用证据与数值函数。`evidence` 仅复用 `collectors.url_policy` 的纯 URL 校验，不启动采集或网络请求。

| 模块 | 职责 | 关键符号 |
|:---|:---|:---|
| `business.py` | 业务证据目录、严格 JSON 合同、模板与 prompt；依赖共享字段/证据合同，无 I/O | `validate_business_insight_results()` · `build_business_context()` · `build_business_insights_prompt()` |
| `comments.py` | 严格 JSONL、父作品绑定、采样账本、代表评论与外部语义结果合同；每个父作品单遍保留一个最优代表，排序及同分首次优先规则不变 | `analyze_comments_in_memory()` · `validate_comment_insight_results()` · `build_comment_insights_prompt()` |
| `evidence.py` | 统一作品与搜索索引证据解析，以及采集时间、链接和指标完整性判定 | `_resolve_post_evidence()` · `_evidence_coverage()` |
| `numeric.py` | 无状态数值原语，统一分位数插值与 NaN/Infinity 舍入规则 | `percentile()` · `rnd()` |

### 适配器层（skill/scripts/collectors/）

| 模块 | 职责 | 关键符号 |
|:---|:---|:---|
| `base.py` | `BaseCollector` 抽象基类，声明统一接口：`supports` / `check_access` / `collect_profile` / `collect_post_list` / `collect_post_detail` / `collect_comments` | `BaseCollector` |
| `bilibili.py` | B站适配与传输单一实现：公开资料/投稿/动态/合集、WBI、任务级断路器与部分结果保留 | `BilibiliCollector` · `Session` · `BilibiliError` · `enc_wbi()` |
| `douyin.py` | 抖音适配器：直连解析页面内嵌 `RENDER_DATA`，合并资料时披露公开计数冲突，无明确限制时可选浏览器传输降级；如实上抛风控 stop_reason | `DouyinCollector` · `DouyinError` |
| `douyin_openapi.py` | 账号本人官方 userinfo / video.list 客户端与严格身份绑定 | `DouyinOpenAPIClient` |
| `weibo.py` | 微博适配器：默认启用公开 AJAX 端点；显式停用时抛 `ADAPTER_UNAVAILABLE` | `WeiboCollector` · `WeiboError` |
| `xiaohongshu.py` | 小红书适配器：解析直接公开主页的新旧状态；批量卡片缺真实 ID 时保留为披露的 `PARTIAL` 本地记录；受限时安全停止 | `XiaohongshuCollector` · `XiaohongshuError` |
| `_douyin_browser_transport.py` | 抖音公开列表/资料/详情的账号绑定、候选验证、被动 CDP、限制枚举和有界滚动；不主动发起页内列表请求 | `collect_account_page()` · `collect_post_page()` |
| `browser_backend.py` | 按稳定顺序探测系统及已有 Playwright 缓存浏览器并提供标准库 WebSocket/CDP 会话；隐式候选可在同一总超时内回退，每次使用隔离临时 profile | `BrowserSession` · `find_browsers()` · `find_browser()` |

### 共享层（skill/scripts/collectors/_*）

| 模块 | 职责 | 关键符号 |
|:---|:---|:---|
| `_constants.py` | 跨采集器共享常量：时区、停止原因枚举与已知集合 | `BEIJING_TZ` · `STOP_LOGIN` · `STOP_VERIFICATION` · `STOP_RATE_LIMITED` · `STOP_ACCESS_RESTRICTED` |
| `_cookie_storage.py` | 以临时文件、`0600`、`fsync` 和原子替换保存本地 Cookie 缓存 | `write_private_json()` |
| `_utils.py` | 跨采集器共享工具函数：`now_iso` / `parse_int`（支持「万/亿/+」后缀）/ `ts_to_iso` / `extract_hashtags` | `now_iso()` · `parse_int()` · `ts_to_iso()` · `extract_hashtags()` |

## 命名规范

| 类别 | 规范 | 示例 |
|:---|:---|:---|
| 模块文件 | `snake_case.py`；私有模块以 `_` 前缀 | `bilibili.py` · `_constants.py` · `_utils.py` |
| 类 | `PascalCase` | `BilibiliCollector` · `BaseCollector` · `BrowserSession` |
| 函数/变量 | `snake_case`；私有以 `_` 前缀 | `collect_post_list()` · `_build_profile_raw()` |
| 常量 | `UPPER_SNAKE_CASE`；stop_reason 枚举以 `STOP_` 前缀 | `BEIJING_TZ` · `STOP_LOGIN` · `MIXIN_KEY_ENC_TAB` |
| stop_reason 值 | `UPPER_SNAKE_CASE` 字符串，迁移语义见 [`references/exceptions.md`](../../skill/references/exceptions.md) §1，枚举见 `collection-schema.md` §9.2 | `"LOGIN_REQUIRED"` · `"RATE_LIMITED"` · `"ACCESS_RESTRICTED"` |

## 采集流水线

```text
collect.py / authorized / index importer
     └─→ 不可变采集工作区（source/* + task + manifest + .complete）
             │ 只读核验
             ▼
run_pipeline.py ─→ normalize ─→ deterministic analysis ─→ render ─→ validate
             └─→ 独立不可变分析工作区（source + normalized + analysis/report + provenance + manifest + .complete）

策略任务在同一个 collection 上依次创建 taxonomy draft → business draft → final；只有 final 同时封存 classification 与 business-insight JSON，才能声明完整策略分析。评论语义任务另以 comment-insight draft → final 执行；final 必须封存与评论源摘要、规范语义输入摘要及逐评论证据一致的严格 JSON。
```

采集步骤访问公开平台页面，抖音在无明确限制且 SSR 不足时可用隔离临时浏览器作实验性传输降级；其余主流水线步骤离线执行。`normalize.py`、`analyze.py`、`render_report.py` 和 `run_pipeline.py` 不访问网络，也不在脚本内部调用 LLM。执行 Agent 在提交目录外填写 prompt 规定的严格 JSON，再由新一次流水线提交校验并封存。

## 边界与约束

下列边界由现有实现与合同保证，任何新增模块不得突破：

- **双工作区隔离**：采集工作区与分析工作区分别提交；`run_pipeline.py` 只读核验采集提交，再创建独立的分析工作区，二者不混写。
- **离线确定性分析**：`normalize.py`、`analyze.py`、`render_report.py` 与 `run_pipeline.py` 不访问网络，也不在脚本内部调用 LLM；确定性指标与分析离线执行。
- **公开与本人授权隔离**：匿名公开路径只采集无需登录即可查看的内容；抖音本人授权路径使用同次 OAuth 的 `access_token` + `open_id`，不读取登录态 / Cookie，也不以登录态抓取冒充公开采集。
- **浏览器降级仅实验性**：抖音公开浏览器传输（`_douyin_browser_transport.py`）为隔离临时 profile 的实验性降级，仅在 SSR 不足且无明确限制时启用；只观察目标主页已发生的响应与可见 DOM，不主动调用页内作品列表接口。B站平台保护响应不会触发浏览器降级。
- **LLM 内容在提交目录外生成**：taxonomy、business-insight 与 comment-insight 的语义输入由执行 Agent 在已提交目录外填写严格 JSON，脚本只负责校验、摘要绑定与封存，不生成语义结论。
- **合规产物合约**：仅含 `.complete` 与 `manifest.json`（含 SHA-256）的提交视为已提交采集；legacy 产物（无 `.complete` / `manifest.json`）不可作为 `--resume` 输入。

## 测试

```bash
python3 -m pytest tests/ -q
python3 -m pytest tests/test_douyin.py -q
```

测试覆盖适配器路由、字段映射、限制断路器、去重/增量续采/密封 checkpoint、指标、归一化、不可变提交、taxonomy/business/comment 合同、报告安全、结构化耗时与人工验收工具。用例数与耗时以当次发布日志为准。

## 参见

- [`../README.md`](../README.md) — 文档地图与命名规范。
- [`../prd/需求实现状态与抖音能力边界.md`](../prd/需求实现状态与抖音能力边界.md) — 当前实现审计与抖音能力边界。
- [`../../skill/references/data-schema.md`](../../skill/references/data-schema.md) — 按问题路由制品、采集和分析合同。
- [`../../skill/references/exceptions.md`](../../skill/references/exceptions.md) — `stop_reason` 决策表与异常语义。
- [`../../skill/references/analysis-rules.md`](../../skill/references/analysis-rules.md) — 按问题路由指标、模型和评论规则。
