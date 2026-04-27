# Langfuse Eval Reviewer — Product Document

**定位：** 产品概念、设计心智模型、核心洞察。持续更新，反映当前最新状态。
**不是：** 用户手册（见 README）、变更日志（见 CHANGELOG）、执行指令（见 SKILL.md）。

---

## 为什么存在

Langfuse 是我们的 AI 评测基础设施。每次 eval run 之后，团队需要回答：

- 这次 run 质量怎么样？哪些 item 失败了？
- 失败是随机的还是有规律的？
- 下一步该改什么？

当前的做法是打开 langfuse-viewer（本地 web UI），手动逐条看 trace。问题是：
1. **人力密集**：50 个 item 逐条看要花很长时间
2. **模式识别弱**：人眼难以在大量数据中自动发现规律
3. **无法沉淀**：每次分析结论停留在对话里，没有结构化输出

这个 skill 的目标：**把 eval run 分析从"人工查看"变成"AI 辅助诊断"**，10 分钟内产出一份可分享的质量报告。

---

## 核心概念模型

### 数据来源：langfuse-viewer 缓存

本 skill 不直接调用 Langfuse API，而是读取 langfuse-viewer 的本地缓存（`data/` 目录）。这是一个刻意的设计选择：

- **V1 简单性**：人工控制数据范围，避免 API 鉴权复杂度
- **离线可用**：缓存后无需网络连接
- **可验证**：人可以在 web UI 里确认数据，再触发分析

代价是需要两步操作（先拉数据，再分析）。V2 可以合并。

### 凭证管理与 Langfuse SDK 初始化

**凭证来源层级**（优先级从高到低）：
1. 同目录 `.env` → `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`
2. `~/.caw-eval/.env` → 同上变量名（与 CAW eval 共享凭证）
3. 自动发现 `sdk/skills/caw-eval/scripts/.env` （相对于工具目录）
4. 环境变量 → `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`
5. 可选的 `LANGFUSE_DATASET_*` 前缀覆盖（如需单独的 dataset API 凭证）

**Langfuse 实例特性**（自托管）：
- Host: `https://langfuse.1cobo.com`
- 32 字符十六进制 trace ID（无连字符），非标准 UUID 格式
- 支持 legacy `api.legacy.observations_v1` 用于观察数据
- `trace.output` 字段通常为 null；agent 输出在最后的 GENERATION observation 里
- 自定义 metadata 字段通过 `score.metadata` 传递（而非 trace metadata）

### Langfuse SDK API 文档

我们使用 **Langfuse Python SDK v4.0+**，提供两层 API：

**高层 API（用户友好）：**
- `lf.get_dataset(dataset_name, fetch_items_page_size=200, version=None)` — 按名称获取 dataset（预加载所有 items）
- `lf.get_dataset_run(dataset_name, run_name)` — 按名称获取 dataset run（预加载 run items）
- `lf.get_dataset_runs(dataset_name, page=None, limit=None)` — 列出 dataset 的所有 run（分页）

**低层 API（灵活性高）：**
- `lf.api.datasets.list(page, limit)` — 列出所有 datasets（分页，limit=50 推荐）
- `lf.api.datasets.get_runs(dataset_name, page, limit)` — 列出特定 dataset 的 runs（分页）
- `lf.api.trace.get(trace_id, fields=None)` — 获取单条 trace（带所有 observations 和 scores）
- `lf.api.trace.list(session_id=None, user_id=None, tags=None, from_timestamp=None, to_timestamp=None, page=1, limit=50, fields=None, filter=None, order_by=None)` — 列出 traces（可多维度过滤）
- `lf.api.scores.get_many(trace_id=None, session_id=None, dataset_run_id=None, page=1, limit=100, fields=None, filter=None)` — 获取分数元数据（不含完整 trace）
- `lf.api.legacy.observations_v1.get_many(trace_id, page=1, limit=100)` — 获取分页观察数据（自托管兼容性）

**字段选择（reduce payload）：**
- `fields="core"` — 仅返回 id, name, timestamp, userId 等元数据（不含 observations, scores）
- `fields="io"` — 包含 input/output（不含 observations 细节）
- `fields="scores"` — 仅包含 scores，不含 trace 数据
- 默认（无参数）— 完整响应

**分页约定：**
- 所有 list 操作从 `page=1` 开始（非 0 索引）
- 终止条件：`len(resp.data) < limit`（正常返回少于 limit 条记录 = 最后一页）
- `resp.meta.total_items` 可用时，也可用于验证

**错误处理：**
- `NotFoundError` — 404，资源不存在（dataset/run/trace 名称错误）
- `UnauthorizedError` — 401，凭证无效或过期
- 网络超时 — 自托管实例返回 502 或连接超时
- SDK 设置 `timeout=60` 和 `tracing_enabled=False` 以避免反馈循环

### 数据结构的关键陷阱

Langfuse 的 `dataset_run` 缓存只包含 run_items（每条 item 的 trace_id），**分数不在 run_items 里**。

```
dataset_run/data.json
  └── run_items[]
        ├── trace_id: "uuid-..."   ← 只有指针
        └── (no scores)

trace/data.json                    ← 分数在这里
  └── trace.scores[]
        ├── name: "caw.s2_pact"
        ├── value: 0.38
        ├── data_type: "NUMERIC"
        └── metadata: {item_id, operation_type, difficulty, chain, ...}
```

这意味着分析一个 run 必须同时缓存 dataset_run 和所有关联 trace。分数通过 `run_item.trace_id == score.trace_id` 关联。

### 两类 NUMERIC 分数

eval 框架把所有 NUMERIC 分数放在一起，但实际上有两种完全不同的东西：

| 类型 | 例子 | 含义 | pass/fail 有意义吗？ |
|------|------|------|----------------------|
| **Quality Score** | `s2_policies_correctness=0.20` | LLM judge 给出的归一化质量分（0–1） | ✅ 是，0.5 是合理门槛 |
| **Operational Metric** | `caw_command_count=18` | agent 执行过程的计数/测量 | ❌ 否，18 命令不代表"通过" |

**识别规则（v0.1.1）：**
- 名称以 `_count / _seconds / _duration / _source` 结尾 → Metric
- max 值 > 1.0 → Metric（多 item run 的兜底）
- 其余 → Quality Score

只有 Quality Score 参与 pass/fail 判断和 grade 计算。Operational Metric 单独展示，用于 benchmark 对比。

### 分析的五个阶段

```
Phase 1: Discover & Load    ← 选择 run，运行预处理脚本
Phase 2: Global Summary     ← 通过率、分数分布、失败维度
Phase 3: Failure Drill-down ← 逐条分析失败 item + judge 评语
Phase 4: Questions          ← 向用户确认关键判断
Phase 5: Write Report       ← 输出 markdown 报告文件
```

Phase 2-3 是分析的核心。Phase 2 回答"总体怎样"，Phase 3 回答"具体哪里错了"。Phase 4 的问题帮助区分"预期失败"（如故意测 hard case）和"真正的回归"。

---

## 关键设计决策

### D-01：预处理脚本 + SKILL.md 分离

参考 `wallet-session-insights` 的架构：
- **预处理脚本**（`analyze_run.py`）负责数据压缩和结构化，输出紧凑 JSON
- **SKILL.md**（Claude）负责推理和叙事

这个分离解决了上下文溢出问题：50+ item 的原始 JSON 可能几 MB，直接喂给 Claude 会撑爆上下文。预处理脚本把它压缩到几 KB 的结构化摘要。

### D-02：primary score 自动选择

多个 Quality Score 并存时，脚本按优先级自动选 primary：
1. 用户用 `--primary-score` 显式指定
2. 名称匹配 `["task_success", "success", "pass"]`（CAW eval 的约定俗成）
3. 均值最低的 score（最有失败信号）

这个设计允许新的 eval run 无需配置就能工作，但允许用户覆盖。

### D-03：失败 item 的 trace 按需读取

预处理脚本只加载 run_items 和每条 item 对应的 trace 摘要（scores + input_summary）。Phase 3 才对失败 item 读取完整 trace（用于展示 agent output 和 judge 评语）。

这避免了一次性加载所有 trace 的上下文压力。

### D-04：agent output 的 fallback 读取

该 Langfuse 实例中 `trace.output` 始终为 null。实际 agent 输出在最后一个 `type=="GENERATION"` 的 observation 的 `output` 字段里（可能是 list）。

这是一个实例特定的 workaround，未来如果 `trace.output` 有值应优先使用。

### D-05：缓存管理与 browse.py 集成（V2 规划）

**当前（V0.1）:** langfuse-viewer web UI 手动拉取数据 → 本地缓存 → analyze_run.py 读缓存分析

**V2 规划：** `browse.py` 脚本自动化数据拉取过程
- `browse.py --list-datasets` — 查询远端所有 dataset
- `browse.py --list-runs DATASET_NAME` — 查询远端某 dataset 的所有 run
- `browse.py --list-local` — 扫描本地缓存树，JSON 格式输出（缓存状态）
- `browse.py --fetch DATASET_NAME/RUN_NAME` — 拉取 dataset_run + 所有关联 traces → 本地缓存
- `browse.py --fetch-trace TRACE_UUID` — 拉取单条 trace → 本地缓存

**缓存目录结构**（V0.1+ 已定义）：
```
~/.claude/skills/langfuse-viewer/script/data/
├── <dataset_run_key>/
│   ├── meta.json          # {"type": "dataset_run", "key", "id", "fetched_at"}
│   └── data.json          # {"dataset_name", "run_name", "run_items"}
└── <trace_uuid>/
    ├── meta.json          # {"type": "trace", "key", "id", "fetched_at"}
    └── data.json          # {"trace", "observations"}（scores 在 trace.scores 里）
```

**数据持久化策略**（V2 决策）：
- 元数据最小化：只存 API 响应的 JSON，通过 `_to_dict()` 转换（处理 Pydantic 模型和日期）
- 分页拉取：traces 按 limit=100 分页，避免单次超大响应
- 覆盖策略：重复 fetch 时清除旧 `data/<key>/` 后重新写入（简单，但丢失历史）
- 凭证复用：从 `.env` / `~/.caw-eval/.env` / 环境变量读取（与 server.py 同样逻辑）

**异常恢复**（V2 未实现）：
- 中断恢复：检测 `data/<trace_uuid>/` 部分存在，跳过已拉取
- 增量更新：仅 fetch 缺失的 traces（需记录上次 fetch 时间戳）
- 版本管理：历史快照（`data/<key>_TIMESTAMP/`），支持时间旅行对比

### D-09：SDK 模型替代手动 JSON 解析

**前置问题：** `analyze_run.py` 包含 400 行手动 JSON 解析逻辑：
- 层层 `dict.get()` 链访问嵌套字段
- `trace_output_summary()` 40 行复杂 fallback 逻辑（trace.output null 处理）
- 类型不确定，易出错

**解决方案（v0.3.0）：** 迁移到 Langfuse SDK v4.0+ Pydantic 模型
- 用 `TraceWithFullDetails`, `Observation`, `Score` 替代手动 dict 操作
- 简化 helpers：
  - `input_summary()`: `trace.input` 直接访问
  - `trace_output_summary()`: 40 → 25 行，fallback 逻辑更清晰
  - `resolve_item_metadata()`: `score.metadata` 对象访问，无需 .get() 链
- 保留 pure logic 函数（classify_scores, select_primary_score, compute_distribution）

**权衡：**
- ✅ 代码更清晰，type hints 更强
- ✅ 为 BL-03（run-vs-run 对比）铺垫 SDK 模型基础
- ✅ IDE 代码补全支持 (Pydantic 模型对象)
- ⚠️ 增加对 Langfuse SDK 的依赖（但 langfuse-viewer 的 venv 已包含）

**假设：** langfuse-viewer 的 venv 已有 Langfuse SDK，无需 try/except fallback 导入。

### D-10：本地缓存的 JSON → SDK 模型反序列化

**问题：** browse.py 存储的 JSON 文件如何高效反序列化为 Pydantic 模型？

**方案：**
```python
# browse.py 存储格式
data/trace_uuid/data.json = {"trace": {...}, "observations": [...]}

# analyze_run.py 读取和反序列化
trace_data_raw = load_json(trace_path)
trace = TraceWithFullDetails(**trace_data_raw.get("trace", trace_data_raw))
```

**特点：**
- SDK 模型天然支持 `model_validate()` 从 dict 反序列化
- 失败时 fallback 到原始 dict（兼容老数据格式）
- 零额外转换代码，直接 `**unpacking` 初始化

---

## 踩坑得来的认知

这些是从实际数据中发现的，不在任何文档里：

1. **score 在 trace 里，不在 run_items 里** — 反直觉。初始设计假设 run_items 包含分数，review 阶段发现错误。

2. **计数类指标混入 NUMERIC** — `error_count=1.0` 被 0.5 门槛判为"pass"，实际上 error 越多越差，方向是反的。需要名称识别。

3. **单次 run 里计数指标的值刚好 = 1.0** — 如果只靠"max > 1.0"判断，`pact_submit_count=1`、`tx_command_count=1` 会被误判为 quality score。名称优先规则更可靠。

4. **`score.metadata` 包含 item 的业务属性** — `operation_type`、`difficulty`、`chain` 等 item 元数据不在 run_items 里，而是由 eval 框架写进每个 score 的 metadata。这是按维度做失败分析的数据来源。

5. **`score.comment` 包含 LLM judge 的完整评语** — 这是 Phase 3 最有价值的内容，比 score 数字更能解释失败原因。初始实现没有利用，后来补上了。

---

## 当前局限性

| 局限 | 原因 | 预计解决版本 |
|------|------|-------------|
| 需要手动拉取数据 | V1 不调 API | V2 |
| 只支持 `dataset_run` 类型 | 聚焦核心场景 | V2+ |
| 只支持 NUMERIC 分数 | CATEGORICAL/BOOLEAN 边界复杂 | V2 |
| 2 traces 不在缓存时分析不完整 | 依赖手动拉取 | V2 |
| ~~run-vs-run 对比只在 SKILL.md 展示阶段手动集成~~ | ✅ 已实现：`--compare --ops` 输出完整 ops_delta | 已解决 (v2.7) |
| metric 识别靠名称后缀 | 没有 schema 可查 | 维持 V1 规则，除非 eval 框架改变命名 |

---

## 未来方向：langfuse-* skill 家族

本 skill 是更大家族的第一个成员。所有成员共享 langfuse-viewer 的数据缓存：

```
langfuse-eval-reviewer    ← 当前（dataset_run → 质量报告）
langfuse-trace-reviewer   ← 计划中（单条 trace → 执行路径分析）
langfuse-user-sessions    ← 计划中（生产 trace by user → 行为分析）
```

每个新 skill 只需要：
1. 一个新的预处理脚本（`analyze_*.py`）
2. 一个新的 SKILL.md
3. 共享的 references/ 模式

---

## 版本历史

| 版本 | 日期 | 核心变化 |
|------|------|---------|
| v0.7.0 | 2026-04-24 | MCP 原生路径：`--from-scores` 模式 + SKILL.md Path A；无需 browse.py 下载即可分析已评分 run |
| v0.6.0 | 2026-04-24 | PASS/PARTIAL/FAIL 三态分层（解析 grader comment 中的 `Result:` 标签）；violation 类型解析（`[P1]` 标签）；grader sanity check |
| v0.5.0 | 2026-04-22 | BL-04：BOOLEAN 映射为 0/1 质量分；CATEGORICAL 输出分布；`other_scores_skipped` 替代 `non_numeric_scores_skipped` |
| v0.4.0 | 2026-04-22 | run-vs-run 对比：`--compare KEY1 KEY2`；4 个对比函数；自动检测回归与改进 |
| v0.3.0 | 2026-04-22 | 迁移 analyze_run.py 到 SDK：Pydantic 模型替代手动 JSON 解析 |
| v0.2.0 | 2026-04-22 | 添加 browse.py：远端数据查询 + 本地缓存管理 |
| v0.1.1 | 2026-04-22 | 修复 Issue #1：score/metric 分类，primary score 只在 quality score 中选 |
| v0.1.0 | 2026-04-21 | 初始实现：5-phase 分析，analyze_run.py，SKILL.md |
