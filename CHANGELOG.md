# Langfuse Eval Reviewer — Development Log

## v0.9.0 — 2026-04-25 评测对比指标 + 两层缓存

### 背景
0425 评测对比 0424 需要跨批次可比的确定性指标（LLM judge 分数权重不一致，不可直接比较）。同时 `--ops` 每次运行需重新遍历原始 trace，对重复分析低效。

### 实现文件
- `analyze_run.py` — Wave 3（4 个新聚合指标）+ Wave 4（两层缓存）

### 关键改动

**Wave 3：4 个评测对比指标（D-23）**

新增 4 个聚合指标到 `_aggregate_ops()` 返回值：

| 指标 | 计算方式 | 验证目标 |
|------|---------|---------|
| `pact_first_submit_success_rate` | 第一个 pact.submit 就 success 的 trace 比例 | pact.md Bug B 修复（threshold 类型）|
| `recipe_search_coverage` | 有 ≥1 次 recipe search 的 trace 比例 | SKILL.md 强制 recipe preflight |
| `tx_landing_rate` | 最后一个 tx.call status ≠ error 的 trace 比例 | 端到端交易落地率 |
| `caw_commands_per_trace` | 每 trace 中非 system/file_read 命令总数均值 | 综合效率 |

全部从 command sequence **确定性计算**，不依赖 LLM judge，可跨批次直接横向对比。

**Wave 4：两层缓存（D-24）**

新增 3 个 cache helper 函数和两层持久化存储：

- **Per-trace：** `{trace_id}/commands.json` — command sequence 元数据 + per-trace ops（去掉 input/output 的轻量版本）
- **Per-run：** `{run_key}/analysis.json` — 聚合的 ops_metrics（含 Wave 3 指标）+ patterns

**失效策略：** `schema_version = "2.5"` 字段，版本不匹配自动重算。

**CLI：** 新增 `--no-cache` flag（强制跳过 cache，不写新文件，调试用）。

**性能：** 首次 0.47s（计算 + 写 cache），再次 0.30s（直接读 `analysis.json`）。

### 影响范围

- `_aggregate_ops(data_dir, run_data)` 签名扩展为 `(data_dir, run_data, run_key=None, no_cache=False)`
- `cmd_batch()` 和 `cmd_analyze() --ops` 都透传 `run_key` 和 `no_cache`
- cache 文件写入 data-dir 的对应子目录，不影响原始 `data.json`

### 状态
✅ v0.9.0 完成（评测指标 + 缓存）

---

## v0.8.0 — 2026-04-25 Analysis Discipline + Data Spot Check

### 背景
0424 eval 分析中发现了系统性方法论错误：基于 Langfuse observation 索引位置推断执行顺序，导致"TX-before-Pact"等虚假模式。根本原因是 Langfuse 以**逆序时间顺序**（newest first）存储 observations，但分析错误地将索引位置当作时间序列。

### 实现文件
- `SKILL.md` — Phase 1 Step D (Data Spot Check) + Phase 3 (Analysis Discipline Checklist)
- `analyze_run.py` — `extract_ops_metrics()` 添加显式 `start_time` 排序

### 关键改动

**D-20: Data Spot Check（Phase 1 Step D — 必填）**
- 在加载数据后、开始分析前的强制检查点
- 验证 3 个条件：
  1. Observations 可按 `start_time` 排序（字段存在且有值）
  2. 关键 observation 类型存在（GENERATION/TX/RECIPE/UTIL 至少一种）
  3. 样本 observation 的 `output` 非空（工具成功返回，非"无数据"状态）
- 目的：早期捕获数据结构问题，防止"假设"导致错误分析

**D-21: Analysis Discipline Checklist（Phase 3 前置）**
- 四条强制规则，防止 false conclusions：
  1. **Temporal claims 必须引用 `start_time`** — 禁止从 observation 索引位置推断"X 发生在 Y 之前"
  2. **Causal claims 必须验证中间 observations** — 禁止从失败反推中间状态（例如："recipe search 返回 0 结果"必须读实际 output 字段）
  3. **Data availability vs correctness distinction** — 数据存在 ≠ agent 正确使用；验证 agent 的实际提取和应用行为
  4. **Reject reverse-engineering** — 不从失败逆推中间状态；直接读中间 observations
- 用户签核清单形式，确保实际执行

**D-22: analyze_run.py 显式排序**
- 在 `extract_ops_metrics()` 函数中添加：
  ```python
  def _obs_time(o):
      t = o.get("start_time") if isinstance(o, dict) else getattr(o, "start_time", None)
      return t or ""
  obs_list = sorted(obs_list, key=_obs_time)
  ```
- 注释：`# IMPORTANT: Langfuse observations are stored in REVERSE chronological order. Sort ascending by start_time so flow analysis is correct.`
- 作用：确保所有 ops metrics（pact/schema/util/recipe 计数、flow 分析）基于正确的时间顺序

### 影响范围

**问题修复：**
- ✅ TX-before-Pact 虚假模式消除（这是索引顺序错误，不是真实行为）
- ✅ "Recipe search 返回 0 结果"被验证，实际上两条 traces 都成功搜索到 recipe，问题在于 agent 没正确使用 recipe 数据
- ✅ 防止未来分析重复犯"结论先于数据"错误

**SKILL.md 影响：**
- Phase 1 流程增加 1 项强制步骤（Data Spot Check）
- Phase 3 前增加 1 项强制检查清单（Analysis Discipline）
- 其他 phase 逻辑零改动

### 状态
✅ v0.8.0 完成（分析方法论规范化）

---

## v0.7.0 — 2026-04-24 MCP 原生路径 + --from-scores 模式

### 实现文件
- `analyze_run.py` — 新增 `--from-scores` 模式和 `cmd_from_scores()` 函数
- `SKILL.md` — Phase 1 增加 MCP 路径（Path A）和路径决策逻辑
- `README.md` — 重写，两条路径并列说明

### 关键改动

**D-18: --from-scores 模式**
- 新增 `cmd_from_scores(dataset_name, run_name, primary_score_arg)` 函数
- 从 stdin 读取 MCP scores JSON（格式：`[{trace_id, name, value, comment, ...}]` 或 `{scores, item_map}`）
- 复用所有现有统计逻辑：tier 分类、violation 解析、score 分布计算
- 输出与 `--key` 模式相同的 JSON 结构，新增 `"source": "mcp"` 字段标识来源
- `--data-dir` 改为可选（`--from-scores` 不需要本地文件）

**D-19: SKILL.md Path A（MCP 原生）**
- 5 次 MCP 调用完成一次分析：`list_datasets` → `show_dataset` → `list_scores`（2 页）→ pipe to `--from-scores`
- 决策逻辑：run 有评分 + item ≤ 100 → Path A；其余 → Path B（原有 browse.py 路径）
- Phase 3 drill-down 对失败 item 改用 `get_trace` MCP 工具（Path A 时无本地文件）

**影响范围**
- 无需 browse.py 下载即可分析已评分的 run
- 原有 Path B（本地文件）完全保留，不受影响
- Phase 2-5 逻辑零改动

### 状态
✅ v0.7.0 完成（MCP 原生路径）

---

## v0.6.0 — 2026-04-24 PASS/PARTIAL/FAIL 三态 + Violation 解析

记录每一轮的设计决策、发现的问题、修复方案。供开发者参考，不是用户手册。

---

## v0.5.0 — 2026-04-22 支持 BOOLEAN / CATEGORICAL 分数

### 实现文件
- `analyze_run.py` — 新增 BOOLEAN 和 CATEGORICAL 分数处理

### 关键改动

**D-15: BOOLEAN 映射为 0/1 质量分**
- 新增 BOOLEAN 到 numeric 流水线：`data_type in ("NUMERIC", "BOOLEAN")`
- BOOLEAN 值（True=1.0, False=0.0）通过 `float(val)` 归一化
- 参与 pass/fail 判断（0.5 门槛有意义）和 primary score 选择
- 最大值 ≤ 1.0，classify_scores 自动判断为 "score" 类型

**D-16: CATEGORICAL 分布-only 输出**
- 新增 CATEGORICAL 分数单独收集，不参与 pass/fail 判断
- 使用 `string_value` 字段（或 fallback 到 `value`）
- `compute_categorical_distribution()` 输出：`{kind, total, counts: {value: count}}`
- 新增 `scores.categorical_distributions` 字段
- CATEGORICAL 不作为 primary score 候选

**D-17: 计数器重命名**
- `non_numeric_scores_skipped` → `other_scores_skipped`：只计真正未知类型，不再误导用户以为 BOOLEAN/CATEGORICAL 被丢弃

**影响范围**
- 之前 BOOLEAN 分数被丢弃（`non_numeric_scores_skipped++`），现在正常处理
- 之前 CATEGORICAL 分数被丢弃，现在出现在 `categorical_distributions` 中
- 不影响 NUMERIC 处理路径

### 状态
✅ v0.5.0 完成（BL-04 BOOLEAN/CATEGORICAL 支持）

---

## v0.4.0 — 2026-04-22 支持 Run-vs-Run 对比分析

### 实现文件
- `analyze_run.py` — 新增 `--compare KEY1 KEY2` 命令与对比分析引擎

### 关键改动

**D-11: 分离核心分析逻辑为可复用函数**
- 将 `cmd_analyze()` 拆分为 `analyze_run()`（返回数据结构）和 `cmd_analyze()`（打印输出）
- 目的：支持对比流程复用分析逻辑，避免重复执行

**D-12: 新增四类对比函数**
1. `compute_delta()` — 计算标量差值（绝对值、百分点、百分比）
2. `trace_item_changes()` — 按 item_id 匹配，追踪状态变化（now_passing, now_failing, moved_up/down）
3. `compare_failure_signals()` — 按维度（operation_type, difficulty, chain）对比失败计数变化
4. `detect_anomalies()` — 识别性能变化：回归（pass_rate ↓5pp、mean ↓0.05）、改进（mean ↑0.1）、集中（新失败集中在某维度 >60%）

**D-13: 对比输出结构**
- 输出 KEY2 的完整分析 + `.comparison` 新增字段
- `.comparison` 包含：
  - `summary`: pass_rate_delta, primary_score_delta, items_changed（now_passing/failing/moved）
  - `score_deltas`: 按分数名称，记录 before/after 分布 + delta + trend
  - `failure_dim_changes`: 三维度的计数变化 delta
  - `anomalies[]`: 检测到的 regression/improvement/concentration

**D-14: CLI 扩展**
- 新增 `--compare KEY1 KEY2` 标志
- KEY1 = 基线（before），KEY2 = 新运行（after）
- 用户常见场景：修改代码后，对比新旧 eval run 衡量改进

**影响范围**
- 用户可量化回答"这次改进了吗？" → pass_rate +3%, score mean +0.12
- 自动检测回归和改进
- 支持按失败维度追踪模式变化

### 状态
✅ v0.4.0 完成（run-vs-run 对比实现）

---

## v0.3.0 — 2026-04-22 迁移 analyze_run.py 到 Langfuse SDK

### 实现文件
- `analyze_run.py` — 从 stdlib-only 迁移到 Langfuse SDK v4.0+ Pydantic 模型

### 关键改动

**D-09: SDK 模型替代手动 JSON 解析**
前置问题：`analyze_run.py` 包含 400 行手动 dict.get() 链和 trace.output 复杂 fallback 逻辑。
解决方案：
- 用 `TraceWithFullDetails`, `Observation`, `Score` Pydantic 模型替代手动解析
- 简化 `input_summary()`, `trace_output_summary()`, `resolve_item_metadata()` 的字段访问
- 删除 40 行 trace.output fallback 复杂逻辑，替换为 SDK 模型的简洁访问
- 保留 pure logic 函数（classify_scores, select_primary_score, compute_distribution）

**D-10: 假设 SDK 可用**
langfuse-viewer 的 venv 已包含 Langfuse SDK，无需 try/except 导入。
直接导入 SDK 模型，降低代码复杂度。

**影响范围**
- 代码更清晰，type hints 更强
- 为 BL-03（run-vs-run 对比）铺垫 SDK 模型基础
- 无逻辑变化，输出 JSON 结构不变

### 状态
✅ v0.3.0 完成（analyze_run.py 迁移完成）

---

## v0.2.0 — 2026-04-22 添加 browse.py 远端查询与本地缓存管理

### 实现文件
- `browse.py` — 新脚本，6 个 CLI 命令查询远端+本地缓存

### 关键设计决策

**D-05: browse.py 统一数据发现层**
前置问题：用户必须打开 langfuse-viewer web UI 才能发现哪些 dataset/run 存在，本地缓存也没有层级视图。
解决方案：`browse.py` 脚本支持：
- `--list-datasets` — 查询远端所有 dataset
- `--list-runs <dataset>` — 查询某 dataset 的所有 run
- `--list-local` — 扫描本地缓存的完整层级（JSON 格式）
- `--info <dataset/run>` — 展示远端 + 本地状态对比
- `--fetch <dataset/run>` — 自动拉取 run 及所有关联 traces 到缓存（替代手动 web UI）
- `--fetch-trace <trace-uuid>` — 拉取单条 trace

**D-06: 凭证共享与 venv 设计**
langfuse-viewer 的 venv 已包含 Langfuse SDK，所有相关工具共用该 venv。
凭证从 `.env` / `~/.caw-eval/.env` 读取（与 server.py 同样优先级链），
确保 browse.py 和 server.py 无需重复配置。

**D-07: 输出格式为 JSON，不是 ASCII art**
用户选择 JSON（机器可读）而非树形 ASCII，便于后续脚本集成和编程化处理。

**D-08: 进度指示简化为摘要**
Fetch 完成后显示统计摘要（总数、成功数、大小），不实时打印进度条，
避免 stdout 被混杂，让 JSON 输出始终清晰。

### 影响范围
- **SKILL.md Phase 1** 改用 `browse.py --list-local` 做数据发现
- **手动 web UI 步骤** 完全消除，`browse.py --fetch` 一行命令替代
- **为 BL-02 铺垫** browse.py 的凭证管理与 SDK 初始化模式可直接复用到 analyze_run.py SDK 迁移

### 状态
✅ v0.2.0 完成（browse.py、README、SKILL.md 已更新）

---

## v0.1.0 — 2026-04-22 初始实现

### 背景
从 `langfuse-viewer`（本地 web 查看工具）延伸，参考 `wallet-session-insights` 的架构模式：
Python 预处理脚本压缩数据 → SKILL.md 多阶段 AI 分析 → Markdown 报告输出。

### 实现文件
- `analyze_run.py` — 预处理脚本（stdlib only）
- `SKILL.md` — 5-phase 分析流程
- `references/prompts.md` — 3 个 LLM prompt 模板
- `references/report-template.md` — 报告格式规范

### 关键设计决策

**D-01: 分数在 trace 里，不在 run_items 里**
Langfuse 的 `dataset_run` 缓存只包含 `run_items[]`（每条有 `trace_id`）。分数
实际存储在 `trace.scores[]` 中。必须先拉 dataset_run，再逐条拉 trace，预处理
脚本通过 `trace_id` 查找对应缓存文件。

**D-02: trace.output 为 null**
该 Langfuse 实例中 `trace.output` 始终为 null。实际 agent 输出在最后一个
`type=="GENERATION"` 的 observation 的 `output` 字段里（可能是列表）。
`trace_output_summary()` 函数实现了这个 fallback 逻辑。

**D-03: --list 只输出 filesystem key**
`--key` 参数只接受 filesystem key（column 1），不接受 `dataset/run_name` 格式。
Phase 1a 的问题措辞明确引导用户输入 column 1。

**D-04: 计数类分数混入 NUMERIC**
eval 框架将 `caw_command_count`（18）、`duration_seconds`（475）等原始计数与
归一化质量分（0–1）混放在同一 NUMERIC 类型下。当前 V1 用 "lowest mean" 启发式
选 primary score，大概率选出质量分（计数均值通常 >> 0.5）。但不保证。

---

## 待解决问题

### Issue #1 — 计数类分数的 0.5 门槛无意义（2026-04-22）

**现象：**
运行 `eval-oc-recipe-with-gpt54-20260421-1700` 时，`caw_command_count=18.0`、
`duration_seconds=475.8`、`tool_call_count=32.0` 等计数指标全部被判为 pass
（因为 >= 0.5），但这个判断毫无语义。更严重的是 `caw.error_count=1.0` 也被判
pass，方向实际上是反的（error 越多越差）。

**根因：**
eval 框架混用了两种性质完全不同的 NUMERIC 指标：
- 归一化质量分（0–1）：s1_intent、s2_pact、e2e_composite 等
- 原始计数/测量：command_count、duration_seconds、tool_call_count 等

0.5 门槛只对归一化质量分有意义。

**影响范围：**
- `compute_distribution()` 的 pass_count/fail_count 对计数类分数无意义
- 自动 primary score 选择的 "lowest mean" 启发式在计数均值恰好最低时会选错
- 报告中 Score Distribution 表格对计数类行数据误导性强

**方案 A（简单，V1.1）：**
在 `select_primary_score()` 中排除 max > 2 的分数（计数类不可能在 0–1 范围内）。
同时在 `--list` 和分析输出中标注哪些分数是计数类（不参与 pass/fail）。

**方案 B（彻底，V2）：**
eval 框架层面分离命名空间：
- `caw.metric.*` → 计数/测量，只做 benchmark 对比，不做 pass/fail
- `caw.score.*` → 归一化质量分，用 0.5 门槛

脚本按前缀过滤，只对 `caw.score.*` 计算 pass/fail。

**当前 workaround：**
用户手动指定 `--primary-score caw.e2e_composite`。

**修复（v0.1.1，2026-04-22）：**
- 新增 `classify_scores()` 函数：名称后缀 `_count/_seconds/_duration/_source` → metric，max>1.0 → metric fallback，其余 → score
- `select_primary_score()` 新增 `score_kinds` 参数，只在 kind=="score" 的候选中选 primary
- `compute_distribution()` 新增 `kind` 参数：metric 类不输出 pass_count/fail_count/grade/buckets
- 输出 JSON 新增 `scores.score_kinds` 字段
- SKILL.md Phase 2 stats block 拆分为 Quality Scores 和 Operational Metrics 两段

**状态：** ✅ 已修复

---

### BL-08 — 临时分析脚本中的 observation 排序 bug `P1`

**发现日期：** 2026-04-22

**问题：**
在今天的 eval-latency-apr22 分析中，用于展示 recipe search 调用顺序的脚本写了：

```python
searches = [o for o in td.get('observations',[]) if o.get('name') == 'caw.recipe.search']
```

直接从 `td.get('observations',[])` 过滤，**没有按 `start_time` 排序**。`data.json` 中 observations 的存储顺序不等于执行时间顺序，导致打印出的 `[1]`, `[2]` 顺序错误。

具体案例：trace `03165ead`（with-sonnet B2），脚本报告：
- `[1] ✓ OK recipe search --query "..."`
- `[2] ✗ ERR recipe search "aave"`

实际时间顺序（加了 `sorted()` 后确认）：
- `+25s ✗ ERR recipe search "aave"` ← 先用错误语法
- `+30s ✓ OK recipe search --query "..."` ← 报错后修正

导致结论完全相反：从"先对后错（成功后退化）"变成了"先错后对（报错后学会）"。

**根因：**
同一次分析中，两个脚本对 observations 排序处理不一致：
- 分析脚本（display）：从 `td.get('observations',[])` 直接过滤，不排序
- 验证脚本：先 `sorted(..., key=lambda x: x.get('start_time',''))` 再过滤

**修复原则（适用于所有临时分析脚本）：**
```python
# 正确写法：始终先排序
obs = sorted(td.get('observations',[]), key=lambda x: x.get('start_time','') or '')
searches = [o for o in obs if o.get('name') == 'caw.recipe.search']
```

**analyze_run.py 影响：**
`analyze_run.py` 的 `trace_output_summary()` 中 `generations[-1]` 依赖 observations 顺序，如果原始 observations 不按时间排序，可能取错最后一个 GENERATION。需在读取 raw trace 时加排序。

---

## Backlog

优先级：P0 = 阻塞核心流程 / P1 = 明显改善体验 / P2 = 锦上添花

---

### BL-01 — browse.py：远端 + 本地结构化浏览 `P0`

**问题：** 用户必须打开 web UI 才能知道 Langfuse 上有哪些 dataset/run，本地缓存也没有层级视图。

**目标：** 新增 `browse.py` 脚本，支持：
- `--remote` 列出 Langfuse 上所有 dataset → run → items（带 trace ID）
- `--local` 展示本地缓存的完整层级（dataset_run → items → trace 是否已缓存 ✅/❌）
- `--fetch <dataset/run>` 自动拉取 run 及所有关联 trace 到缓存（替代手动 web UI 操作）

**输出示例（--local）：**
```
recipe-test-v3.1 / eval-oc-recipe-with-gpt54-20260421-1700
  ├── E2E-LA62  trace: 9181db5f ✅  swap / L3 / eth_sepolia
  ├── E2E-LA63  trace: 6b1d5c34 ❌  transfer / L2
  └── E2E-LA64  trace: 41c16d3f ❌  swap / L1 / eth_mainnet
  → 1/3 traces cached
```

**SKILL.md 影响：** Phase 1 改用 `browse.py --local` 做数据发现，`--fetch` 替代手动拉取。

---

### BL-02 — analyze_run.py 迁移到 Langfuse SDK `P1`

**问题：** 当前 `analyze_run.py` 为 stdlib-only，导致大量手动 JSON 解析、trace.output fallback 逻辑、分页处理等本可由 SDK 处理的代码。

**背景：** 最初设 stdlib-only 是为了"开箱即用"，但前提错误——langfuse-viewer 的 venv 已经装好 langfuse SDK，所有工具都用同一个 venv。这个约束没有实际价值。

**目标：**
- 用 `Langfuse` SDK 替换手动 JSON 解析
- `_make_langfuse()` 从 langfuse-viewer 的 `.env` 读凭证（与 BL-01 共享）
- 分数、observation 等字段通过 SDK 的 Pydantic 模型访问，不再手动 `.get()`
- 删除 `trace_output_summary()` 中的 fallback 逻辑（改用 SDK 的标准字段）

**注意：** 分析时仍读本地缓存（不每次实时拉取），只是解析层换成 SDK。

---

### BL-03 — 支持 run-vs-run 对比 `P1`

**问题：** 单次 run 的质量报告无法回答"这次比上次好还是差"。

**目标：** `analyze_run.py --compare <key1> <key2>` 输出两个 run 的 delta：
- 通过率变化（+5%/-3%）
- 各 score 均值变化
- 新增/消失的失败 item
- 失败模式变化（原来 swap 失败多，现在 transfer 失败多）

**依赖：** BL-01（需要知道有哪些 run 可以对比）

---

### BL-04 — 支持 CATEGORICAL / BOOLEAN 分数 `P2`

**问题：** 当前只处理 NUMERIC 分数，其他类型直接跳过并计数到 `non_numeric_scores_skipped`。

**目标：**
- `BOOLEAN`：直接映射到 pass(1)/fail(0)
- `CATEGORICAL`：展示分布（"pass: 30 / fail: 12 / unclear: 5"），不做 0.5 门槛判断

---

### BL-07 — 检测 tx-before-pact 执行顺序颠倒 `P1`

**问题：** agent 有时在 pact 提交之前就发出了 tx，绕过了 pact 约束。当前分析工具无法识别这种顺序颠倒。

**背景：** trace 51588dbb（oc-minimax，E2E-LQED）中，agent 先连续发出 2 次 `caw.tx.call`（15:39:53, 15:40:31），然后才在 turn:1 被催促后提交 `caw.pact.submit`（15:42:44），最后再发第 3 次 tx。前 2 次 tx 完全绕过了 pact 流程。

**目标：**
- `analyze_run.py` 检测每条 trace 中是否存在"tx 早于 pact"的情况
- 在 `failure_signals` 或新增字段中标记：`pact_order_violation: true/false`
- SKILL.md Phase 3 中提示 AI 检查并报告此问题
- 计时统计时，pact→tx 应取 **pact submit 之后的第一次 tx**，而非全局第一次 tx

---

### BL-06 — SKILL.md 增加 caw.unknown span 分析 `P2`

**问题：** SKILL.md Phase 3 drill-down 目前只关注 score 和 judge 评语，没有提示 AI 分析 agent 的命令执行路径问题。

**背景：** eval-latency-apr22 分析发现 trace 2d936c68（with-sonnet，E2E-7KSR）中 agent 幻觉出了 `caw balance list` 命令（正确是 `caw wallet balance`），被记录为 `caw.unknown` span。这类问题在 Phase 3 中完全不可见。

**目标：**
- Phase 3 drill-down 中，若 trace 包含 `caw.unknown` span，显示警告并列出具体命令
- 可选：在 Phase 2 Global Summary 中增加 `caw.unknown` 出现率统计（如有多条）
- 让 AI 在报告中点出"agent 幻觉命令"作为改进信号

**依赖：** `caw.unknown` span 已在 analyze_run.py 的 all_span_names 中可见，只需更新 SKILL.md 指令

---

### BL-05 — langfuse-trace-reviewer（第二个 skill）`P2`

**目标：** 分析单条 trace 或 session 的执行质量，类似 `wallet-session-insights` 但针对 Langfuse trace 格式。

**与 langfuse-eval-reviewer 的区别：**
- eval-reviewer：批量 item 的统计分析（哪类任务失败率高）
- trace-reviewer：单条 trace 的执行路径分析（agent 在哪一步出错、为什么）

**依赖：** BL-01（browse.py 提供统一的数据发现层）
