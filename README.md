# Langfuse Eval Reviewer

分析 Langfuse eval run，产出质量报告：通过率、PASS/PARTIAL/FAIL 三态、violation 模式、行为模式分析、改进方向。

---

## 快速开始

### 方式 A — 直接触发 Skill（推荐）

```
/langfuse-eval-reviewer
```

Skill 自动执行 5 个阶段，每个阶段开始时会显示进度标记：

```
━━ Phase 1 / 5 — Discover & Load ━━
━━ Phase 2 / 5 — Summary ━━
━━ Phase 3 / 5 — Failure Drill-Down ━━
━━ Phase 4 / 5 — Questions ━━
━━ Phase 5 / 5 — Write Report ━━
```

### 方式 B — 直接调用脚本

适合需要精确控制输出格式，或在 CI/脚本中使用。

```bash
DATA_DIR=~/.claude/skills/langfuse-viewer/script/data

# 分析单个 run
python3 analyze_run.py --data-dir $DATA_DIR --key <run_key>

# 加上行为模式分析
python3 analyze_run.py --data-dir $DATA_DIR --key <run_key> --ops

# 提取命令序列（用于自定义分析）
python3 analyze_run.py --data-dir $DATA_DIR --extract-commands <run_key>

# 对比两个 run（基线 vs 新版本）
python3 analyze_run.py --data-dir $DATA_DIR --compare <key_baseline> <key_new>

# 批量分析多个 run（输出 JSON 数组）
python3 analyze_run.py --data-dir $DATA_DIR --batch <key1> <key2> <key3> --ops

# 列出所有已缓存的 run
python3 analyze_run.py --data-dir $DATA_DIR --list
```

---

## 前置条件

### 凭证配置

凭证存储在：

```
~/.claude/skills/langfuse-viewer/script/.env
```

内容：

```bash
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_HOST=https://langfuse.1cobo.com
```

### 拉取数据

Skill 依赖本地缓存（`langfuse-viewer` 的 `data/` 目录）。如果目标 run 未缓存，先拉取：

```bash
python3 ~/.claude/skills/langfuse-viewer/script/browse.py \
  --fetch <dataset_name>/<run_name>
```

---

## 所有命令行参数

| 参数 | 说明 |
|------|------|
| `--list` | 列出所有已缓存的 dataset run（key / name / item count） |
| `--key <key>` | 分析单个 run，输出 JSON |
| `--extract-commands <key>` | 提取所有 trace 的时序命令序列（JSON），用于自定义分析 |
| `--compare <key1> <key2>` | 对比两个 run，key1=基线，key2=新版本 |
| `--batch <key...>` | 批量分析，输出 JSON 数组，适合多模型横向对比 |
| `--ops` | 在 `--key` / `--batch` 输出中附加 `ops_metrics`（含行为模式） |
| `--no-cache` | 忽略 cache，强制从原始 trace 重新计算（**不写新 cache**，调试用） |
| `--primary-score <name>` | 指定主评分（默认自动选择最低均值的评分） |
| `--data-dir <path>` | 数据目录（默认 `~/.claude/skills/langfuse-viewer/script/data`）|
| `--report-dir <path>` | 报告输出目录（默认 `<data-dir>/../reports/`） |
| `--silent` | 跳过 Phase 4 问答，直接出报告 |
| `--from-scores` | MCP 路径：从 stdin 读取评分 JSON，不需要本地文件 |

---

## 缓存机制（Wave 4）

`--ops` 模式默认启用两层本地 cache，避免重复遍历原始 trace：

```
data/
├── {trace_id}/
│   ├── data.json          ← 原始 trace（Langfuse 拉取）
│   └── commands.json      ← command sequence 提取结果（自动生成）
│
└── {run_key}/
    ├── data.json          ← 原始 run 元数据
    └── analysis.json      ← 聚合的 ops_metrics + patterns（自动生成）
```

**行为：**
- 首次运行：计算后自动写入 cache（秒级以上）
- 再次运行同一 run：直接读 `analysis.json`（~0.3s）
- `schema_version` 字段控制失效：脚本版本升级时自动重算

**`--no-cache`：** 跳过 cache 强制重算（但不写新 cache），适合调试或验证结果。

---

## --ops 输出：行为模式分析

加上 `--ops` 后，`ops_metrics` 中包含 `patterns` 字段：

```json
{
  "ops_metrics": {
    "pact_submits_per_trace": 1.14,
    "schema_queries_per_trace": 0.86,
    "help_queries_per_trace": 0.57,
    ...
    "patterns": {
      "help_schema": 0.14,
      "error_then_help": 0.43,
      "repeated_same_args": 0.29,
      "halt_point": 0.0
    },
    "pact_first_submit_success_rate": 0.86,
    "recipe_search_coverage": 0.80,
    "tx_landing_rate": 0.71,
    "caw_commands_per_trace": 20.5
  }
}
```

**4 个评测对比指标（跨批次比较用）：**

| 指标 | 含义 | 验证什么 |
|------|------|---------|
| `pact_first_submit_success_rate` | 第一次 pact.submit 就成功的 trace 比例 | pact.md Bug B 修复效果（threshold 类型）|
| `recipe_search_coverage` | 有 ≥1 次 recipe search 的 trace 比例 | SKILL.md 强制 recipe search 改动 |
| `tx_landing_rate` | 最后一个 tx.call status ≠ error 的 trace 比例 | 端到端交易完成率 |
| `caw_commands_per_trace` | 每 trace 非 system/file_read 命令总数 | 综合效率（比分类计数更准确）|

这 4 个指标从 command sequence **确定性计算**，不依赖 LLM judge，适合跨批次直接对比。

**4 种 pattern 说明：**

| pattern | 含义 | 如果高说明什么 |
|---------|------|----------------|
| `help_schema` | help 和 schema 在同一 trace 中都出现 | Agent 在验证自己不确定的命令 |
| `error_then_help` | error 后 3 步内出现 help/schema 查询（时序相关，非因果） | Agent 遇错后尝试查文档 |
| `repeated_same_args` | 相同参数的命令被调用 ≥2 次 | Agent 有冗余重复行为（注意区分 retry vs 无意义重复） |
| `halt_point` | 同一命令连续调用 ≥3 次且全部失败 | Agent 卡住，无法从错误中恢复 |

---

## --extract-commands 输出

提取每个 trace 的完整时序命令序列：

```bash
python3 analyze_run.py --data-dir $DATA_DIR \
  --extract-commands recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813
```

输出：

```json
{
  "run": "recipe-test-v3_eval-oc-recipe-with-doubao-...",
  "total_traces": 7,
  "traces": [
    {
      "trace_id": "f8e1fbd6-...",
      "item_id": "merge-v3-...",
      "commands": [
        {
          "index": 0,
          "obs_name": "caw.recipe.search",
          "command_type": "recipe",
          "subcmd": "recipe search --query ...",
          "status": "success",
          "start_time": "2026-04-24T10:14:41.017Z"
        },
        ...
      ],
      "timing": {
        "total_duration": 120.5,
        "command_count": 20
      }
    }
  ]
}
```

可以管道到自定义脚本做进一步分析：

```bash
python3 analyze_run.py --data-dir $DATA_DIR \
  --extract-commands <run_key> > sequences.json

python3 my_analysis.py sequences.json
```

---

## 批量对比多模型

```bash
python3 analyze_run.py --data-dir $DATA_DIR \
  --batch \
    recipe-test-v3_eval-cc-recipe-with-sonnet-v3-20260424-1831 \
    recipe-test-v3_eval-oc-recipe-with-gpt54-20260424-1844 \
    recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813 \
    recipe-test-v3_eval-oc-recipe-with-minimax-20260424-1812 \
  --ops | jq '.[].ops_metrics.patterns'
```

---

## 分析输出结构（5 个阶段）

| 阶段 | 内容 |
|------|------|
| Phase 1: Discover & Load | 发现可用 run，加载数据（MCP 或本地缓存） |
| Phase 2: Summary | 通过率、PASS/PARTIAL/FAIL 三态、分数分布、行为模式、失败维度 |
| Phase 3: Failure Drill-Down | 最多 10 条失败 item：score、violations、input 摘要、judge 评语 |
| Phase 4: Questions | 1-3 个聚焦问题（`--silent` 跳过） |
| Phase 5: Write Report | 写 `reports/YYYY-MM-DD-<run>.md` |

---

## 常见问题

**Q: `--list` 没有输出？**
→ 只拉了 trace，没有拉 dataset run。运行 `browse.py --fetch dataset/run_name`。

**Q: 自动选的 primary score 不对？**
→ 加 `--primary-score caw.e2e_composite`（或其他分数名）。

**Q: 报告在哪里？**
→ `~/.claude/skills/langfuse-viewer/script/reports/`

**Q: 数据太旧，想重新拉取？**
→ 删除 `data/<run_key>/` 目录后重新 `browse.py --fetch`。

**Q: `pattern.halt_point` 总是 0？**
→ halt 只在"相同命令连续 ≥3 次且全部失败"时触发。大多数情况属于正常 retry，不会触发。

---

## 目录结构

```
langfuse-eval-reviewer/
├── SKILL.md            # Skill 执行指令（给 AI 看）
├── README.md           # 本文档（给人看）
├── PRODUCT.md          # 产品定位和设计心智
├── DESIGN.md           # analyze_run.py 架构设计文档
├── CHANGELOG.md        # 变更历史
├── analyze_run.py      # 核心分析脚本（1500+ 行）
├── browse.py           # 数据拉取工具
├── references/
│   ├── prompts.md      # Phase 3/5 用的 LLM prompt 模板
│   └── report-template.md  # 报告 Markdown 模板
└── reports/            # 生成的报告（.gitignore）
```

---

## 延伸阅读

- [DESIGN.md](./DESIGN.md) — `analyze_run.py` 的架构设计，包括两层架构（CommandSequence + Pattern Detection）、command_type 分类表、pattern 设计决策
- [PRODUCT.md](./PRODUCT.md) — 产品定位、Langfuse SDK 使用笔记、数据结构说明
- [CHANGELOG.md](./CHANGELOG.md) — 每次功能变更记录
