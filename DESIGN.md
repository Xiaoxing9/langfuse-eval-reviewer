# analyze_run.py 重设计文档

**版本:** 2.9
**日期:** 2026-04-28
**状态:** Implemented
**作者:** Claude Code

---

## v2.9 变更记录 (2026-04-28)

### 两类指标的明确区分

**Type A — Langfuse trace.scores（grader 写入）**
- 通过 `trace.scores` 读取，由 LLM grader 评分
- 包含：e2e_composite, s1/s2/s3 维度, task_completion, efficiency, recipe_searched 等
- 在 SKILL.md Phase 2 标注为 "Type A: Langfuse Grader Scores"

**Type B — analyze_run.py 本机计算**
- 从 trace observations 的 SPAN 数据中解析
- 在 SKILL.md Phase 2 标注为 "Type B: Computed Behavior Diagnostics"
- 在 report-template.md 中有独立的 "Type B: Behavior Diagnostics" 章节

### 新增 v2.9 计算字段

**1. `pact_error_breakdown`（per-run聚合）**

按错误消息分类 pact submit 失败原因：
- `missing_flag`: "required flag not set"（--execution-plan 缺失）
- `invalid_flag`: "unknown flag/command"（--chain-id 等无效 flag）
- `json_format`: "invalid JSON/unmarshal"（JSON 格式错误）
- `token_in`: "token_in" 字段问题
- `balance`: "insufficient balance"
- `policy_denied`: policy 拒绝
- `other`: 其他

函数：`_classify_pact_error(message: str) -> str`
常量：`_KNOWN_PROTOCOLS`, `_ACTION_VERBS`

**2. `session_stage_distribution`（per-run聚合）**

分类每个 trace 到达哪一阶段：
- `completed`: pact 创建 + tx 提交 + tx Success
- `mid_tx`: tx 提交但最后一个 tx 为 error
- `pact_only`: pact 成功但没有 tx 调用
- `pact_failed`: 所有 pact submit 都失败
- `no_pact`: 未提交任何 pact

per-trace 字段：`session_stage: str`

**3. `pact_retry_stats`（per-run聚合）**

运营层对比：首次 vs 重试 pact 成功率：
- `needed_retry_count`: 需要重试的 trace 数
- `retry_success_rate`: 重试成功率（复用 pact_first_submit_success_rate 分母）
- `avg_retries_needed`: 需要重试时平均重试次数

per-trace 字段：`pact_retry_needed: bool`, `pact_retry_count: int`

**4. recipe query 质量分（`high_quality_rate` + `avg_query_quality_score`）**

在每个 recipe_search_details 条目中增加 `query_quality` 对象：
```json
{
  "length_bucket": "empty|short|ok|long",
  "has_protocol": true,
  "has_action": false,
  "score": 2
}
```
score = has_protocol(0/1) + has_action(0/1) + length_ok(0/1)，最高 3 分。

聚合到 `recipe_search_quality`：
- `high_quality_rate`: score ≥ 2 的搜索占比
- `avg_query_quality_score`: 平均 score

### 缓存版本

SCHEMA_VERSION bumped from "2.8" → "2.9"。所有旧 per-trace 和 per-run 缓存将自动失效并重新计算。

---

## 目录

1. [现状分析](#现状分析)
2. [问题诊断](#问题诊断)
3. [设计目标](#设计目标)
4. [架构设计](#架构设计)
5. [核心模块](#核心模块)
6. [实现路线图](#实现路线图)
7. [使用示例](#使用示例)

---

## 现状分析

### 现有能力

**evaluate/score 层**
- ✅ Score 分布统计（均值、中位数、min/max、grades）
- ✅ Pass/fail 分类（PASS/PARTIAL/FAIL tiers）
- ✅ 失败维度分析（operation_type、difficulty、chain）
- ✅ Violation 提取和分类

**operational 层**
- ✅ 操作计数聚合（pact、schema、help、recipe、util、tx）
- ✅ 错误代码统计
- ✅ Per-trace 平均值、成功率
- ✅ 顶部命令排序

**comparison 层**
- ✅ 两个 run 对比（score delta、pass rate 变化）
- ✅ 异常检测（regression、anomaly）
- ✅ Item 状态变化追踪

**batch 层**
- ✅ 多 run 并行分析，输出 JSON 数组

---

## 问题诊断

### 核心缺口

**缺口 A: Command Sequence 不可见（数据层）**
- ❌ 无法看到操作的**顺序**
- ❌ 无法识别**因果关系**（error → help → retry）
- ❌ 每次分析都要重新遍历 observations

**缺口 B: Pattern 分析能力缺失（分析层）**
- ❌ Help + Schema 同时出现的模式需要自定义脚本
- ❌ 无法标准化地检测"学习行为"（repeat query、self-verify）
- ❌ 无法分析 error recovery flow
- ❌ 无法识别"卡住的循环"（infinite retry）
- ❌ 无法区分"探索性查询" vs "错误的迭代"
- ❌ 无法追踪 agent 在单个 trace 内的"学习曲线"

> **注**：Pattern 分析（缺口 B）的所有子项都依赖 Command Sequence（缺口 A）。
> 两层关系：A 提供数据，B 在数据之上做分析。

### 为什么这些很重要？

来自实际数据：0423 GPT54 有 28.6% 的 traces 同时查了 help 和 schema（help+schema pattern），但现有 ops_metrics 只能说"有 3 个 help、有 2 个 schema"，无法解释：
- 是先查 help 再查 schema，还是反过来？
- 它们之间隔了多少其他操作？
- 这是在失败后的恢复，还是主动的验证？

---

## 设计目标

### G1: 标准化 Command 序列提取（对应缺口 A）

提供统一、可复用的 command sequence 数据结构，所有分析都建立在此之上。

**成功指标**：
- 一行代码即可获取任意 trace 的 command 序列
- 序列包含足够的元数据用于后续分析

### G2: 内置 Pattern 分析能力（对应缺口 B）

提供标准的 pattern 库，用户无需编写自定义脚本。包括：
- **共现检测**：help+schema、retry loop 等
- **时序共现**：error 后出现 help/schema（观察相关性，非因果推断）
- **学习信号**：repeated commands、self-verify

**成功指标**：
- 至少 5 种高价值 pattern 可开箱即用
- 可扩展性：新增 pattern 无需修改核心逻辑
- 每个 pact_fail 都能追踪到对应的 recovery 路径

### G3: 无侵入式扩展

新的分析功能不应该改变现有 API，而是叠加层。

**成功指标**：
- 现有的 `--key`、`--compare`、`--batch` 命令保持不变
- 新功能通过 `--extract-commands` 等选项加入

---

## 架构设计

### 两层架构

```
Raw Trace (data.json)
    ↓
┌─────────────────────────────────────────┐
│  Layer A: extract_command_sequence()    │  数据层
│  - SPAN → Command mapping              │
│  - Sort by start_time                   │
│  - 分类 command_type + status           │
└─────────────────────────────────────────┘
    ↓
    CommandSequence (结构化 JSON)
    ↓
┌─────────────────────────────────────────┐
│  Layer B: detect_patterns()             │  分析层
│  - 共现：help+schema                    │
│  - 因果链：error → recovery → retry     │
│  - 学习信号：repeated commands          │
│  - 循环检测：halt points               │
└─────────────────────────────────────────┘
    ↓
    PatternResults (每种 pattern 一个结果)
    ↓
    集成到 ops_metrics 输出
```

### 函数架构

```
analyze_run.py (core)
├── extract_command_sequence(trace_raw) → CommandSequence     # Layer A
│   ├── _sort_observations_by_time()
│   ├── _classify_command_type()
│   ├── _determine_status()
│   └── _extract_io_summary()
│
├── extract_ops_metrics(trace_raw) → dict                     # 重构：基于 Layer A
│   └── 内部调用 extract_command_sequence()，在序列上聚合计数
│       不再直接遍历 observations
│
├── detect_patterns(commands) → List[PatternResult]           # Layer B
│   ├── _detect_help_schema_copresence()
│   ├── _detect_error_then_help()                             # 时序共现，非因果推断
│   ├── _detect_repeated_commands()
│   └── _detect_halt_points()
│
└── _aggregate_patterns(all_patterns) → run-level summary
```

> **设计决策**：`extract_ops_metrics()` 重构为在 `extract_command_sequence()` 之上聚合，
> 而非独立遍历 observations。这消除了分类逻辑重复和漂移风险。

---

## 核心模块

### 模块 A: CommandSequence（数据层）

```typescript
interface Command {
  index: int              // 在序列中的位置 (0-indexed)
  obs_name: str           // "caw.tx.call"
  obs_type: str           // 只包含 "SPAN"，GENERATION 不纳入序列
  input: dict             // 原始 input
  output: dict            // 原始 output
  start_time: str         // ISO format
  end_time: str
  duration_ms: float

  // 分类字段（自动填充）
  command_type: str       // "pact" | "schema" | "help" | "recipe" | "tx" | "util" | "meta" | "wallet" | "unknown"
  subcmd: str             // "pact submit" | "schema pact submit" | ...
  status: str             // "success" | "error" | "unknown"
}

interface CommandSequence {
  trace_id: str
  commands: List[Command]
  timing: {
    total_duration: float
    first_command_time: str
    last_command_time: str
    command_count: int
  }
}
```

**command_type 分类**（来源：`caw schema` 权威命令列表 + 实测 trace 数据）：

| command_type | 包含的命令组 | 说明 |
|---|---|---|
| `pact` | pact.* | pact submit / show / list / status / revoke / events |
| `tx` | tx.* | tx call / transfer / get / list / drop / speedup / sign-message / estimate-* |
| `wallet` | wallet.* | wallet balance / current / get / list / pair / pair-status / rename |
| `recipe` | recipe.* | recipe search（唯一 recipe 命令） |
| `meta` | meta.* | chains / tokens / prices / chain-info / search-tokens |
| `util` | util.* | abi encode/decode/selector, eth-call, base64 encode/decode |
| `address` | address.* | address create / list |
| `pending` | pending.* | pending approve / reject / get / list |
| `onboard` | onboard.* | onboard / health / self-test |
| `faucet` | faucet.* | faucet deposit / tokens |
| `payment` | payment.* | payment gateway, session close/list/withdraw |
| `schema` | schema | 查询命令 schema |
| `help` | help | 查询命令帮助 |
| `file_read` | file_read:read | agent 读文件（skills 初始化 / memory 更新）|
| `agent_write` | write:write, TodoWrite | agent 写 memory / todo |
| `system` | exec:*, network_curl, process_poll, turn:* | bash 执行、网络请求、LLM turn |

> `file_read` 单独分类而非归入 `unknown`，因为它有实际含义：
> - 读 skills/ 文件 = agent 初始化自身（正常，session 开头）
> - 读 memory/ 文件 = agent 检索记忆（运行中）
> 两者频率和时机都是有意义的信号。

**status 判断规则**（按 command_type）：

| command_type | success | error |
|---|---|---|
| `pact` | `output.success == true` | `output.success == false` 或 output 含 error code |
| `util` | output 不含 `"error"` / `"invalid"` | output 含 `"error"` 或 `"invalid"` |
| `tx` | output 含 `tx_id` 或 `hash` | output 含 `"error"` 或 `"rejected"` |
| `schema`, `help`, `meta`, `recipe`, `wallet`, `address`, `pending`, `onboard`, `faucet`, `payment` | 默认 `"success"`（有返回即成功） | output 为空或含 `"not found"` |
| `file_read`, `agent_write` | 默认 `"success"` | output 为空 |
| `system` | 始终 `"unknown"` | — |

### 模块 B: PatternResult（分析层）

所有 pattern 共享一个基础接口，具体 pattern 用 `metadata` 承载差异：

```typescript
interface PatternResult {
  name: str               // pattern 名称
  present: bool
  description: str
  metadata: dict          // pattern-specific，见下方各 pattern 定义
}
```

**Pattern 1: help_schema — 共现检测**
```json
{
  "name": "help_schema",
  "present": true,
  "description": "Agent queries both help and schema in same task",
  "metadata": {
    "help_indices": [3],
    "schema_indices": [6],
    "distance": 3,
    "order": "help_first"
  }
}
```

**Pattern 2: error_then_help — 时序共现（error 后出现 help/schema 查询）**

> 注意：这是**时序相关性**，不是因果推断。我们观察到 error 后紧跟 help/schema，
> 但无法证明 agent 是"因为 error 才去查的"。命名上刻意避免 "recovery" 一词。

```json
{
  "name": "error_then_help",
  "present": true,
  "description": "Help/schema query appears within 3 commands after an error",
  "metadata": {
    "occurrences": [
      {
        "error_at": 2,
        "error_type": "pact_reject",
        "query_at": 3,
        "query_type": "help",
        "distance": 1
      }
    ]
  }
}
```

**Pattern 3: repeated_commands — 重复调用**

> **经验教训（来自 0424 数据验证）**：原始设计把所有重复调用放在一起，
> 导致 `repeated_commands = 1.00` 对所有模型都成立，无分析价值。
> 实际上有两类截然不同的情况，必须拆分：
>
> - **args_changed = true**（不同参数）：正常多步工作流，例如先调用 approve 再调用 swap，都是 `tx.call` 但参数不同。这是正常现象，**不应告警**。
> - **args_changed = false**（相同参数）：同一个命令带完全相同的参数调用多次，是真正值得关注的重复。可能是 retry（中间有 error），也可能是无意义的冗余。

```json
{
  "name": "repeated_commands",
  "present": true,
  "description": "2 same-args repeated calls detected (out of 5 total repeated)",
  "metadata": {
    "total_repeated_groups": 5,
    "same_args_groups": 2,
    "diff_args_groups": 3,
    "groups": [
      {
        "obs_name": "caw.pact.submit",
        "command_type": "pact",
        "indices": [5, 7],
        "count": 2,
        "args_changed": false,
        "has_error_between": true
      },
      {
        "obs_name": "caw.tx.call",
        "command_type": "tx",
        "indices": [0, 2, 4],
        "count": 3,
        "args_changed": true,
        "has_error_between": false
      }
    ]
  }
}
```

> **聚合指标**：`repeated_same_args_rate`（只计 args_changed=false 的 traces 比例），
> 而不是原来的 `repeated_commands_rate`。

---

**Pattern 4: halt_point — 卡住循环**

> **经验教训（来自 0424 数据验证）**：原始实现有两个误判来源：
>
> 1. `file_read:read` 有空 subcmd，3 次读不同文件被误判为循环 → **已修复**：排除 `unknown` 类型
> 2. `caw.schema x3` 被判为循环，但前两次是 error、第三次 success → **待修复**：如果最终成功，是 retry 不是 halt

```json
{
  "name": "halt_point",
  "present": true,
  "description": "1 stuck loop: caw.schema called 3× with no success",
  "metadata": {
    "loops": [
      {
        "obs_name": "caw.schema",
        "subcmd": "schema",
        "start_index": 7,
        "repeat_count": 3,
        "all_failed": true
      }
    ]
  }
}
```

> **判断规则**：连续 ≥3 次相同命令（同 obs_name + 同 subcmd），**且全部是 error**，才算 halt。
> 如果最终有一次 success，则认为是正常的 retry，不触发 halt。
>
> **排除的类型**：只排除 `system`（exec:Bash、exec:exec、network_curl、process_poll、turn:*）。
> `file_read` 虽然有空 subcmd，但因为文件路径不同，重复本身无意义，也排除。
> `pact`、`tx`、`util`、`schema`、`help` 等 caw 命令全部参与 halt 检测。

---

## 实现路线图

### Wave 1: CommandSequence 提取（P0）

目标：标准化 command sequence 数据结构。

**实现**：
1. `extract_command_sequence(trace_raw) → CommandSequence`
   - 复用现有 `_obs_time()` 排序逻辑
   - 分类 command_type（将现有 `extract_ops_metrics` 的分类逻辑提取为独立函数 `_classify_command_type()`）
   - 判断 status（基于 output 中的 error/success 信号）

2. 新增 `--extract-commands <key>` CLI 命令
   - 输出：该 run 所有 traces 的 command sequences（JSON）

**输出样本**：
```bash
$ python3 analyze_run.py --data-dir <path> --extract-commands <run_key>

{
  "run": "<run_key>",
  "total_traces": 7,
  "traces": [
    {
      "trace_id": "f8e1fbd6-...",
      "item_id": "merge-v3-...",
      "commands": [
        {"index": 0, "obs_name": "caw.tx.call", "command_type": "tx", "subcmd": "tx call ...", "status": "success", ...},
        {"index": 3, "obs_name": "caw.help", "command_type": "help", "subcmd": "util abi encode -h", ...},
        {"index": 6, "obs_name": "caw.schema", "command_type": "schema", "subcmd": "schema pact submit", ...}
      ],
      "timing": {"total_duration": 120.5, "command_count": 20}
    }
  ]
}
```

---

### Wave 2: Pattern 分析（P1）

目标：在 command sequence 之上检测行为模式，集成到 `--ops` 输出。

**实现**：
1. `detect_patterns(commands) → List[PatternResult]`
   - `_detect_help_schema_copresence()` — 共现 + 顺序 + 距离
   - `_detect_error_then_help()` — error 后 3 步内出现 help/schema（时序共现）
   - `_detect_repeated_commands()` — 同一命令多次调用，参数是否变化
   - `_detect_halt_points()` — 死循环检测

2. `_aggregate_patterns(all_patterns) → run-level summary`
   - 计算每种 pattern 的出现率（traces 比例）

集成到 `--ops` 模式：
```json
{
  "ops_metrics": {
    "pact_submits_per_trace": 1.14,
    ...
    "patterns": {
      "help_schema": 0.14,
      "error_then_help": 0.43,
      "repeated_same_args": 0.29,
      "halt_point": 0.0
    }
  }
}
```

> 注意：`repeated_same_args` 只统计 `args_changed=false` 的 traces 比例。
> `args_changed=true` 的重复是正常多步工作流，不计入。

---

### Wave 3: 评测对比指标（P1）

目标：在 `_aggregate_ops` 中新增 4 个跨批次可比的聚合指标，用于验证 SKILL.md/pact.md 改动是否生效。

**来源：** 0425 评测框架需求（`eval-0425/evaluation-framework.md`）

**设计原则：** 从 command sequence 确定性计算，不依赖 LLM judge。每个指标直接对应一项具体修复。

**新增 4 个指标（集成到 `_aggregate_ops` 返回值）：**

```json
{
  "ops_metrics": {
    ...现有字段...,

    "pact_first_submit_success_rate": 0.86,
    "recipe_search_coverage": 0.80,
    "tx_landing_rate": 0.71,
    "caw_commands_per_trace": 20.5
  }
}
```

**指标 A：`pact_first_submit_success_rate`**

定义：每条 trace 的第一个 `pact.submit` 就 `status == "success"` 的比例。

计算：对每条 trace 的 command sequence，找 `command_type == "pact"` 且 `subcmd` 含 `"submit"` 的第一个 command，检查 `status`。

> 注意区别于现有 `pact_first_try_rate`：现有指标是"所有 submit 都成功"的 trace 比例（更严格），
> 新指标只看第一次 submit（更直接地验证 Bug B 修复效果）。

**指标 B：`recipe_search_coverage`**

定义：有 ≥1 个 `recipe.search` command 的 trace 比例。

计算：对每条 trace，检查是否存在 `command_type == "recipe"` 的 command。

> 不同于 `recipe_searches_per_trace`（平均次数）。覆盖率关注的是"有没有搜"而非"搜了几次"。

**指标 C：`tx_landing_rate`**

定义：最终有 `tx.call` 且 `status != "error"` 的 trace 比例。

计算：对每条 trace，取 command sequence 中最后一个 `command_type == "tx"` 且 `subcmd` 含 `"call"` 或 `"transfer"` 的 command，检查 `status`。

> `status == "success"` 或 `"unknown"` 计为落地（Processing 状态的 tx 没有被 pact 拒绝，算成功提交）。
> 只有 `status == "error"`（被 pact 拒绝或参数错误）计为未落地。

**指标 D：`caw_commands_per_trace`**

定义：每条 trace 中所有非 system / 非 file_read 的 command 数量均值。

计算：从 command sequence 中，`command_type` 不为 `"system"` 且不为 `"file_read"` 的 command 总数。

> 比现有的分类计数之和更准确——涵盖 wallet、meta、address、faucet 等之前不计入的 caw 命令。

---

### Wave 4: 缓存和持久化（P0）

**目标：** 分析结果持久化到本地文件，避免重复计算，便于后续快速查询和对比。

**设计原则：**
- **两层缓存架构** — Per-trace 和 per-run 分离，支持跨 run 复用 trace 分析
- **默认行为：自动缓存** — 分析完自动保存，下次自动读取（用户无需操作）
- **版本控制** — `schema_version` 字段用于失效检测；版本不匹配时自动重新计算
- **最小化存储** — cache 只存结构化元数据（命令序列、聚合指标），不存原始 input/output

**两层缓存结构：**

```
~/.claude/skills/langfuse-viewer/script/data/
├── {trace_id}/
│   ├── data.json               ← 原始 trace（Langfuse）
│   └── commands.json           ← 新增：command sequence 提取结果（不变）
│
└── {run_key}/
    ├── data.json               ← 原始 run 元数据（Langfuse）
    └── analysis.json           ← 新增：per-run 聚合结果（可能随代码更新）
```

**Per-Trace Cache 结构** (`{trace_id}/commands.json`)

```json
{
  "trace_id": "f8e1fbd6-...",
  "item_id": "E2E-SXNN",
  "schema_version": "2.5",
  "extracted_at": "2026-04-25T20:35:00Z",

  "commands": [
    {
      "index": 0,
      "obs_name": "caw.tx.call",
      "command_type": "tx",
      "subcmd": "tx call --chain-id SETH ...",
      "status": "success",
      "start_time": "2026-04-25T20:30:00Z",
      "duration_ms": 1250,
      "error_code": null
    },
    ...
  ],

  "stats": {
    "total_commands": 23,
    "caw_commands": 20,
    "system_commands": 3
  }
}
```

> 注意：command 对象不存 input/output，只存元数据。如果后续需要查看完整数据，从原始 data.json 读取。

**Per-Run Cache 结构** (`{run_key}/analysis.json`)

```json
{
  "run_key": "recipe-test-v3_eval-cc-recipe-with-sonnet-v3-20260424-1831",
  "type": "dataset_run",
  "schema_version": "2.5",
  "analyzed_at": "2026-04-25T20:35:00Z",

  "ops_metrics": {
    "pact_submits_per_trace": 1.14,
    "schema_queries_per_trace": 6.3,
    "help_queries_per_trace": 0.86,
    ...,
    "pact_first_submit_success_rate": 0.86,
    "recipe_search_coverage": 0.8,
    "tx_landing_rate": 0.71,
    "caw_commands_per_trace": 20.5
  },

  "patterns": {
    "help_schema_copresence": 0.14,
    "error_then_help_rate": 0.43,
    "repeated_commands_rate": 0.29,
    "halt_point_rate": 0.0
  }
}
```

> `schema_version` 用于版本控制：如果当前脚本版本 > cache 中的版本，自动重新计算聚合指标。

**CLI 改动：**

- **默认行为：** 自动保存 cache，自动读取 cache（无需任何 flag）
- `--no-cache` (新)：强制忽略 cache，从头计算（用于验证或调试）

**使用示例：**

```bash
# 默认：自动缓存和读取（推荐）
python3 analyze_run.py --data-dir data/ --key <run_key> --ops

# 强制重新计算（调试或验证）
python3 analyze_run.py --data-dir data/ --key <run_key> --ops --no-cache

# Batch 模式自动管理多个 cache
python3 analyze_run.py --data-dir data/ --batch <key1> <key2> ...
```

**缓存失效机制：**

| 触发场景 | 行为 |
|---------|------|
| cache 不存在 | 重新计算，保存到文件 |
| cache 存在，`schema_version` 匹配 | 直接读取（秒级） |
| cache 存在，`schema_version` < 脚本版本 | 重新计算，覆盖 cache |
| `--no-cache` flag | 忽略 cache，重新计算，**不保存**（调试模式） |

**跨 Run 复用：**

如果两个 run（如 0424 和 0425）包含相同的 trace_id，command sequence 会被复用，只需在 per-run 层重新聚合，无需重新提取。这对重复测试同一 item 的情况节省大量时间。

---

### Wave 5: 可视化（P2，未来）

- Markdown timeline 报告，标注 pattern 位置
- 可选：compare 模式下展示 pattern delta

---

## 使用示例

### 示例 1: 提取 command 序列（开箱即用）

```bash
# 提取某个 run 的所有 command 序列
python3 analyze_run.py --data-dir ~/.claude/skills/langfuse-viewer/script/data \
  --extract-commands recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813

# 输出：7 个 traces 的 command 序列，可用于后续分析
```

### 示例 2: 缓存工作流（Wave 4）

```bash
# 首次分析（自动计算 + 保存 cache）
python3 analyze_run.py --data-dir ... \
  --key recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813 \
  --ops

# 后续同一 run 的分析（自动读取 cache，秒级响应）
python3 analyze_run.py --data-dir ... \
  --key recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813 \
  --ops

# 强制重新计算（调试用）
python3 analyze_run.py --data-dir ... \
  --key recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813 \
  --ops --no-cache
```

生成的 cache 文件：
```
data/
├── {trace_id}/
│   └── commands.json           ← per-trace command sequence
└── {run_key}/
    └── analysis.json           ← per-run ops_metrics + patterns
```

### 示例 3: 对比两个批次的 ops（跨 run 分析）

```bash
# 0424 和 0425 对比（都自动读取各自的 cache）
python3 analyze_run.py --data-dir ... \
  --batch recipe-test-v3_eval-cc-recipe-with-sonnet-v3-20260424-1831 \
          recipe-test-v3_eval-cc-recipe-real-sonnet-20260425-1805 \
  --ops

# 输出：两个 run 的聚合指标并排对比
# 如果 0425 的 trace 与 0424 相同，可直接复用 commands.json，无需重新提取
```
#   "description": "Learning signals down from 40% to 28%",
#   "severity": "medium"
# }
```

### 示例 4: 批量分析，检测模型差异（应用）

```bash
# 批量分析多个 run，一次出 JSON 数组
python3 analyze_run.py --data-dir ... \
  --batch \
    recipe-test-v3_eval-cc-recipe-with-sonnet-v3-20260424-1831 \
    recipe-test-v3_eval-oc-recipe-with-gpt54-20260424-1844 \
    recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813 \
    recipe-test-v3_eval-oc-recipe-with-minimax-20260424-1812 \
  --ops

# 输出：4 个 run analysis 对象数组，都含 patterns
# 可用 jq 对比：
# $ ... | jq '.[].ops_metrics.patterns.help_schema_copresence'
# 0.0
# 0.14
# 0.0
# 0.14
```

### 示例 5: 用 extract-commands 做自定义分析（扩展）

```bash
# 提取序列
python3 analyze_run.py --data-dir ... \
  --extract-commands <run_key> > sequences.json

# 用户自己的脚本做特定分析（pattern 库以外的）
python3 my_custom_analysis.py sequences.json
```

---

## 开放问题

| ID | 问题 | 状态 |
|----|------|------|
| OQ-1 | `--extract-commands` 的 output 是否需要 truncate input/output？大 trace 可能产生巨大 JSON | 待决 |
| OQ-2 | 是否需要在 compare 模式下展示 pattern 的 delta（baseline vs new）？ | 待决 |
| OQ-3 | ~~如何处理非 SPAN 的 observations（如 GENERATION）？~~ **已决定**：GENERATION 不纳入 command 序列。序列只包含 SPAN（工具调用），保持语义清晰。 | 已解决 |

---

## 预期收益

### Wave 1 后
- 消除"每次分析都要重新遍历 observations"的重复工作
- 任何自定义分析都可以基于标准化 JSON 做，不需要碰 Langfuse 数据

### Wave 2 后
- 直接回答"help+schema 发生了什么"、"agent 为什么重试了 3 次"
- 跨模型对比 pattern 出现率，量化行为差异

---

## 相关文档

- [SKILL.md](./SKILL.md) - Skill 使用说明
- [PRODUCT.md](./PRODUCT.md) - Skill 功能概览
- [references/report-template.md](./references/report-template.md) - 报告模板

---

## Wave 5：Recipe Search 质量指标（v2.7）

### 背景

0424/0425 eval 报告的 recipe 搜索行为分析是通过临时 Python 脚本完成的。Wave 5 将这些分析固化为 `analyze_run.py --ops` 的标准输出，未来所有 eval 自动产生。

### 新增指标

#### `recipe_search_quality`（聚合，来自 `_aggregate_ops()`）

| 字段 | 说明 |
|------|------|
| `total_searches` | 本次 run 所有 recipe search 命令总数 |
| `syntax_error_count` | 返回 MISSING_REQUIRED_FLAG / unknown flag / unknown command 的搜索次数 |
| `syntax_error_rate` | syntax_error_count / total_searches |
| `correct_hit_count` | 搜索结果匹配预期协议的次数（需有 TASK_EXPECTED_PROTOCOL 映射） |
| `wrong_recipe_count` | 搜索结果返回了错误协议的次数 |
| `hit_unverified_count` | 搜索返回结果但无 EVAL tag 映射，无法验证正确性 |
| `library_precision` | correct_hit / (correct_hit + wrong_recipe)，分母为已分类命中 |
| `classified_hits` | correct_hit + wrong_recipe（已分类命中总数） |
| `first_attempt_success_rate` | 有搜索的 traces 中，第一次搜索不是 syntax_error 的比例 |
| `keywords_usage_rate` | 带 --keywords 参数的搜索 / total_searches |
| `avg_query_length` | 所有非错误搜索的 --query 字符串平均长度 |

#### `recipe_timing`（聚合）

| 字段 | 说明 |
|------|------|
| `P1_rate` | 先搜再提交 pact 的 trace 比例（正常路径） |
| `P2_rate` | 没有搜索就直接提交 pact 的 trace 比例 |
| `P3_rate` | 先提交 pact 再搜索的 trace 比例（逆序，通常是错误） |
| `counts` | P1/P2/P3 各自的 trace 数量 |

#### `pact_token_in`（聚合）

| 字段 | 说明 |
|------|------|
| `error_count` | pact submit 输出中包含 "token_in" 的次数 |
| `pact_submit_errors` | pact submit 返回错误的总次数（code/error/success=false） |
| `error_rate` | error_count / pact_submit_errors |

### 实现细节

**`_classify_recipe_search(subcmd, output, eval_tag)`**：
- 输入：命令字符串 + 输出 dict/str + eval_tag（如 "E2E-SXNN"）
- 输出：`(classification, recipe_name_or_None)`
- 分类：syntax_error > no_results > correct_hit > wrong_recipe > hit_unverified > other_error
- `hit_unverified`：搜索有结果但 eval_tag 不在 TASK_EXPECTED_PROTOCOL 映射中

**`TASK_EXPECTED_PROTOCOL` 可扩展设计**：
- 内建映射：`_TASK_EXPECTED_PROTOCOL_BUILTIN`（当前 7 个 recipe-test-v3 任务）
- 外部配置：`task_protocols.json`（与 analyze_run.py 同目录），格式为 `{"E2E-XXXX": "protocol_keyword"}`
- 新 eval 任务时，在 task_protocols.json 中添加即可，无需修改脚本

**pact submit 输出格式 Bug（已修复）**：
- Langfuse 有时将 pact 命令输出存为多个 JSON 对象拼接的字符串
- `json.loads()` 在这种情况下抛出 "Extra data" 错误
- 修复：改用 `json.JSONDecoder().raw_decode()` 只解析第一个 JSON 对象

**compare 模式 --ops 支持**：
- `--compare key1 key2 --ops` 时，输出包含：
  - `ops_metrics`：compare run 的聚合指标
  - `comparison.base_ops_metrics`：base run 的聚合指标

---

## 变更历史

详见 [CHANGELOG.md](./CHANGELOG.md)。
