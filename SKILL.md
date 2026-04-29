---
name: langfuse-eval-reviewer
description: "Analyze a cached Langfuse eval run from langfuse-viewer. Produces AI-driven quality report: pass rate, tier breakdown (PASS/PARTIAL/FAIL), violation patterns, and improvement directions. Also supports run-vs-run comparison to detect regressions. MUST use when: user says 'analyze eval run', 'review langfuse run', 'eval report', 'compare runs', 'did this improve', or provides a dataset/run name."
---

# Langfuse Eval Reviewer

**Turns a cached Langfuse eval run into an actionable quality report.**

## Credentials

Langfuse credentials are stored in:
```
~/.claude/skills/langfuse-viewer/script/.env
```

This file contains `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_HOST`.
The MCP server (`langfuse-gateway-v2`) reads these automatically — no manual setup needed per session.
If MCP calls fail with auth errors, verify this file exists and is not empty.

## ⚠️ Critical Data Note: Observations are Reverse Chronological

Langfuse stores trace observations in **reverse chronological order** (newest index = oldest timestamp).
**Never use observation index position to determine execution order.**
Always sort by `start_time` before any sequence/flow analysis.
The `extract_ops_metrics()` function in `analyze_run.py` handles this correctly.

## ⚠️ Analysis Discipline Rules

To prevent false conclusions, follow these rules when analyzing traces:

1. **All temporal claims must cite `start_time`** — Never infer "X happened before Y" from observation index position. Always extract and compare actual timestamps.

2. **All causal claims must verify intermediate observations** — When concluding "X caused Y," check the actual `input` and `output` fields of X's observation. Do NOT infer X's state from Y's failure. Example: Do not conclude "recipe search returned 0 results" without reading the actual `output` field of the recipe search observation.

3. **Distinguish between available data and agent behavior** — Just because recipe data is available does not mean the agent used it correctly. Verify what the agent actually extracted and how it used the values, not just what was provided.

## When to Use / When NOT to Use

✅ Use when:
- User says "analyze eval run", "review langfuse run", "eval report", "what's the quality of this run"
- User says "compare runs", "did this change help", "regression check", "run A vs run B"
- User provides a `dataset/run_name` or cache key
- User wants to understand failure patterns or improvement directions

❌ Do NOT use for:
- Single trace analysis (use wallet-session-insights instead)
- User hasn't fetched data yet: suggest `browse.py --fetch DATASET_NAME/RUN_NAME` first

---

## 🚨 Critical Rules

1. **Execute phases in order: 1 → 2 → 3 → 4 → 5 for both single-run and compare mode. Do not skip or reorder.** (Phase 2 content differs by mode — see below.)
2. **Announce each phase before starting it.** Print a header like:
   ```
   ━━ Phase 1 / 5 — Discover & Load ━━
   正在发现可用 run 并加载数据…
   ```
   The header must show the phase number, total phases, and a one-line description of what this phase does.
3. **Phase 4 is skipped entirely when `--silent` is passed.**
4. **Ask questions one at a time** in Phase 4 — wait for each answer before the next.
5. **Never invent failure patterns** — only report what `failure_signals` and item data show.
6. **Cap failing item drill-down at 10 items** — prioritize by lowest primary score.

---

## Quick Reference

**Single run:**
```
/langfuse-eval-reviewer [--data-dir <path>] [<key>] [--primary-score <name>] [--report-dir <path>] [--ops] [--silent]
```

**Compare two runs:**
```
/langfuse-eval-reviewer --compare <key1> <key2> [--data-dir <path>] [--primary-score <name>] [--report-dir <path>] [--silent]
```

**Multi-model batch (no report, outputs JSON array):**
```
/langfuse-eval-reviewer --batch <key1> <key2> ... [--data-dir <path>] [--ops]
```

| Parameter | Required | Default | Description |
|---|---|---|---|
| `<key>` | No | (interactive) | Filesystem key of the run. If omitted, list and ask. |
| `--compare KEY1 KEY2` | No | — | Compare two runs. KEY1 = baseline, KEY2 = new run. |
| `--batch KEY1 KEY2 …` | No | — | Analyze multiple runs side-by-side; output JSON array |
| `--ops` | No | false | Append `ops_metrics` (Type B computed diagnostics: pact health, session progress, recipe quality). **CAW eval only** — Type B metrics are specific to Cobo Agentic Wallet CLI runs; use only when evaluating `caw`-based agents. |
| `--data-dir` | No | `~/.claude/skills/langfuse-viewer/script/data` | Path to data directory |
| `--primary-score` | No | (auto-selected) | Score name to use as primary pass/fail signal |
| `--report-dir` | No | `<data-dir>/../reports/` | Directory to write the markdown report |
| `--silent` | No | false | Skip Phase 4 questions, go straight to report |

**When to use `--ops`:** Add when you want operational diagnostics alongside quality scores — pact first-try rate, schema query volume, util fail rate, recipe utilization. Automatically included when SKILL detects a multi-model eval batch (Phase 1 Step B).

**Recipe evals always require `--ops`:** If the run key contains `recipe` or `score_names` includes `caw.recipe_searched`, always add `--ops`. Recipe search quality metrics (`library_precision`, `timing patterns`, etc.) are only available with `--ops` — omitting it silently hides core quality signals for these evals.

**When to use `--batch`:** Use instead of running `--key` 4–5 times and manually comparing. SKILL reads the array and renders Phase 2 as a multi-model summary table rather than a single-run stats block.

---

## Phase 1 — Discover and Load

**Print before starting:**
```
━━ Phase 1 / 5 — Discover & Load ━━
正在发现可用 run 并加载数据…
```

**Set variables:**
```
SKILL_BASE_DIR = <shown at top of this file>
DATA_DIR       = --data-dir value, or default: ~/.claude/skills/langfuse-viewer/script/data
REPORT_DIR     = --report-dir value, or default: <DATA_DIR>/../reports
COMPARE_MODE   = true if --compare was provided, false otherwise
MCP_PROJECT    = caw-sandbox  (default; override with --project if specified)
```

**Step A — Discover what's available**

First, determine whether MCP (`langfuse-gateway-v2`) is available in this session.

**If MCP is available**, check both sources in parallel:

*MCP:*
Use `list_datasets` MCP tool on `<MCP_PROJECT>` to show available datasets and their item counts.

*Local cache (if exists):*
```bash
python3 <SKILL_BASE_DIR>/analyze_run.py --data-dir <DATA_DIR> --list
```

**If MCP is NOT available** (no `langfuse-gateway-v2` server configured), use browse.py instead:

```bash
# List all datasets from Langfuse API directly
python3 <SKILL_BASE_DIR>/../browse.py --list-datasets

# List runs in a specific dataset
python3 <SKILL_BASE_DIR>/../browse.py --list-runs <DATASET_NAME>

# Check local cache
python3 <SKILL_BASE_DIR>/analyze_run.py --data-dir <DATA_DIR> --list
```

Show the combined list. Ask: "Which dataset/run do you want to analyze?"

**Step B — Choose load path**

Once the user picks a run, decide which path to use:

| Condition | Path |
|-----------|------|
| MCP not available | **Path B (local)** — always; skip Path A entirely |
| Run has scores in MCP AND item count ≤ 100 | **Path A (MCP-native)** — no local files needed |
| Local cache exists for this run | **Path B (local)** — faster, uses cached data |
| Run not yet scored, or item count > 100 | **Path B (local)** — fetch with browse.py first |

To check if MCP scores exist: call `list_scores(project, name=<grader_name>, limit=1)` and check `total > 0`.

**Step B1 — Path A: MCP-native load**

```
1. show_dataset(project=<MCP_PROJECT>, name=<DATASET_NAME>, include_items=true)
   → collect all item trace_ids → ITEM_TRACE_IDS (list)

2. list_scores(project=<MCP_PROJECT>, name=<GRADER_NAME>)
   → paginate until all scores fetched (use page/limit)
   → filter to scores whose trace_id is in ITEM_TRACE_IDS → SCORES_LIST

3. Build scores JSON:
   {
     "scores": <SCORES_LIST>,
     "item_map": {<trace_id>: <item_id>}  ← from show_dataset items
   }

4. Pipe to analyze_run.py:
   echo '<scores_json>' | python3 <SKILL_BASE_DIR>/analyze_run.py \
     --from-scores --dataset <DATASET_NAME> --run <RUN_NAME> \
     [--primary-score <NAME>]
```

Capture full JSON output into `RUN_DATA`. If `list_scores` returns 0 scores, fall back to Path B.

**Step B2 — Path B: Local load**

*If local cache missing, fetch first:*
```bash
python3 <SKILL_BASE_DIR>/../browse.py --fetch <DATASET>/<RUN_NAME> --data-dir <DATA_DIR>
```

*Load:*
```bash
# Compare mode:
python3 <SKILL_BASE_DIR>/analyze_run.py --data-dir <DATA_DIR> --compare <KEY1> <KEY2> [--primary-score <NAME>]

# Single run:
python3 <SKILL_BASE_DIR>/analyze_run.py --data-dir <DATA_DIR> --key <KEY> [--primary-score <NAME>]
```

Capture full JSON output into `RUN_DATA`. Stop if script exits non-zero.

**Step C — Pre-flight checks**

- If `RUN_DATA.meta.traces_missing > 0`: warn that results will be incomplete.
- If `RUN_DATA.scores.score_names` is empty: warn no numeric scores found, ask whether to continue with item-only analysis.
- Note whether `--silent` was passed.

**Step D — Data Spot Check (Required)**

Before proceeding to analysis, spot-check the data structure to catch missing traces and verify key observation types exist. Do NOT assume observation names or fields without checking raw data.

For a sample of 2–3 failing traces (if any), verify:
1. Observations are sortable by `start_time` (check that field exists and is populated)
2. Critical observation names are present: at least one of `GENERATION`, `TX`, `RECIPE`, `UTIL` (depending on task type)
3. A sample observation's `output` field is non-empty (indicating the tool ran and returned results, not just "no data")

**Why:** Previous analyses failed by assuming "0 results" without reading actual observation output fields. This spot check catches data structure issues early.

---

## Phase 2 — Summary

**Print before starting:**
```
━━ Phase 2 / 5 — Summary ━━
正在计算通过率、失败分布和行为模式…
```

Phase 2 shows different content depending on mode. Both then continue to Phase 3.

### Single-run summary

Display this stats block:

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Eval Run: <dataset_name> / <run_name>
Fetched:  <fetched_at>
Items:    <total_items> total  |  <traces_cached> traced  |  <traces_missing> missing

Primary Score: <primary_score>  (<primary_score_reason>)
Grade:  <grade>   Pass rate: <pass_rate>%  (<pass_count> pass / <fail_count> fail)

Result breakdown:   (only if meta.has_grader_results == true)
  ✅ PASS:    <tiers.pass>   (<pct>%)
  ⚠️ PARTIAL: <tiers.partial>  (<pct>%)
  ❌ FAIL:    <tiers.fail>   (<pct>%)

── Type A: Langfuse Grader Scores ──  (source: trace.scores written by LLM grader)
  <score_name>  mean=<mean>  [<bar>]  pass=<pass_rate>%  grade=<grade or "—">
  (bar = "█"×round(mean*10) + "░"×(10-round(mean*10)))
  (show all scores with kind=="score"; omit kind=="metric")

Failures by dimension:
  operation_type: <top 3, sorted desc>
  difficulty:     <sorted desc>
  chain:          <sorted desc>

── Type A: Langfuse Count Metrics ──  (source: trace.scores, kind=="metric")
  <name>  mean=<mean>  min=<min>  max=<max>

── Type B: Computed Behavior Diagnostics ──  (only if --ops used; source: analyze_run.py from observations)

  Pact Health:
    first_submit_success: <pact_first_submit_success_rate*100>%
    retry_needed: <pact_retry_stats.needed_retry_count> traces  retry_success: <pact_retry_stats.retry_success_rate*100>%
    error breakdown: missing_flag=<N>  invalid_flag=<N>  json_format=<N>  token_in=<N>  balance=<N>  other=<N>
    (only show error breakdown if pact_token_in.pact_submit_errors > 0)

  Session Progress:
    completed: <N>  mid_tx: <N>  pact_only: <N>  pact_failed: <N>  no_pact: <N>
    tx_landing_rate: <tx_landing_rate*100>%

  Recipe Quality:  (only if recipe_search_quality.total_searches > 0)
    coverage: <recipe_search_coverage*100>%  precision: <library_precision*100>%  (<correct_hit_count>/<classified_hits>)
    query quality: high_quality=<high_quality_rate*100>%  avg_score=<avg_query_quality_score>
    timing: P1=<P1_rate*100>%  P2=<P2_rate*100>%  P3=<P3_rate*100>%
    ⚠️ Precision is substring match — sanity-check recipe_search_details[].recipe_returned

  Execution:
    caw_cmds/trace: <caw_commands_per_trace>  duration: <distributions.duration_seconds.mean>s
    util_fail_rate: <util_fail_rate*100>%  help/trace: <help_queries_per_trace>  schema/trace: <schema_queries_per_trace>
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

Write 1–2 sentences on the most notable pattern.

**Then, if `failure_signals.violation_distribution` is non-empty** (grader used `[P1]`/`[P2]` tags):

```
Top Violation Types:
  <violation_type>: <count>  (<pct>% of non-passing items)
  ...  (sorted desc)
```

Spot-check the top 2 violation types: read 1–2 example items and verify the grader reasoning holds. If a violation looks like a false positive, flag it:
> ⚠️ Possible grader over-trigger: `<violation_type>` — item `<item_id>` may be a false positive.

This catches test design bugs and grader bugs **before** spending time in Phase 3.

### Compare-mode summary

Display this stats block:

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Run Comparison: <base_run> → <compare_run>

Primary Score: <primary_score>
  Pass rate:  <before>% → <after>%  (<delta_str>)  [↑/↓/→]
  Mean score: <before_mean> → <after_mean>  (<delta_str>)

Items: <run1_total> → <run2_total>
  Now passing: +<now_passing>  |  Now failing: −<now_failing>
  Score moved up: <moved_up>  |  Score moved down: <moved_down>

Score deltas:
  <score_name>: <before_mean> → <after_mean>  (<delta_str>)  pass: <before_pr>% → <after_pr>%  [↑/↓/→]
  (* = primary score)

Failure dimension changes:
  operation_type: <changed dims with delta>
  difficulty:     <changed dims with delta>
  chain:          <changed dims with delta>

Anomalies:
  <type>: <description>  (or "none detected")

Ops Delta:  (only if --ops used)
  recipe precision: <base ops_metrics.recipe_search_quality.library_precision> → <compare>  (Δ <delta>)  [↑/↓/→]
  pact token_in errors: <base ops_metrics.pact_error_breakdown.token_in> → <compare>  (Δ <delta>)
  pact_first_submit_success_rate: <delta>  [↑/↓/→]
  tx_landing_rate: <delta>  [↑/↓/→]
  session_stage_distribution: highlight any stage that shifted by ≥2 traces
  (only show fields where delta != 0 or trend != neutral)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

Write 1–2 sentences on the verdict: improvement / regression / mixed / no change.

---

## Phase 3 — Failure Drill-Down

**Print before starting:**
```
━━ Phase 3 / 5 — Failure Drill-Down ━━
正在逐条分析失败 item，识别 violation 模式…
```

**Before analyzing, check the Analysis Discipline Checklist:**

- [ ] **Temporal claims**: Any "X happened before Y" is backed by `start_time` comparison, NOT observation index order. Sort observations ascending by start_time before determining sequence.
- [ ] **Causal claims**: Any "X caused Y" is backed by reading the actual `input` and `output` fields of observation X, NOT inferred from Y's failure. Example: Never conclude "recipe search returned 0 results" without reading the actual recipe search observation's output field.
- [ ] **Data availability vs correctness**: Distinguish between "data was provided" vs "agent used it correctly." If a recipe is present, verify the agent actually extracted and applied its parameters correctly.
- [ ] **Reject reverse-engineering**: Don't assume intermediate state from failure. Read intermediate observations directly.

Take all items where `passing == false` and `trace_cached == true`.
Sort by primary score ascending (lowest first). Cap at 10.

For each failing item, print:
```
── Item <item_id>  [<operation_type> | <difficulty> | <chain>]  tier=<tier>
   Score: <primary_score>=<value>  <other scores>
   Violations: <violations list, or "—">
   Input: <input_summary>
```

Then read `<DATA_DIR>/<trace_id>/data.json`:
- Show the agent's final output (check `data.trace.output` first; fall back to last `GENERATION` observation). Truncate to 300 chars.
- If `score.comment` non-empty: show it as judge reasoning.
- Flag secondary score anomalies (e.g., hallucination > 0.5).

**After all items**, use the **Failure Pattern Analysis Prompt** from `references/prompts.md` to cluster failures into 3–5 patterns.

---

## Phase 4 — Questions (skip if --silent)

**Print before starting (only if not --silent):**
```
━━ Phase 4 / 5 — Questions ━━
提几个问题帮助理解失败背景，跳过请说"skip"…
```

Ask **one at a time**, wait for each answer. Choose 1–3:

**Compare mode:**
1. 🔴 If any anomaly `type == "regression"`: "The comparison detected: `<description>`. Was this expected, or needs investigation?"
2. 🟡 If single dim shows >3 new failures: "`<dim>=<value>` has `<delta>` more failures. Is this a known area of change?"
3. ⚪ Fallback: "What changed between `<base_run>` and `<compare_run>`?"

**Single-run mode:**
1. 🔴 If any `by_*` dim accounts for >50% of failures: "`<count>` of `<failing_count>` failures are `<dim>=<value>`. Expected, or a regression?"
2. 🟡 If non-primary score mean > 0.6 on failing items: "`<score_name>` averages `<mean>` on failing items. Known issue?"
3. ⚪ Fallback: "What was the goal of this eval run, and does this result match expectations?"

Hold answers for Phase 5.

---

## Phase 5 — Write Report

**Print before starting:**
```
━━ Phase 5 / 5 — Write Report ━━
正在生成 Markdown 报告…
```

```bash
mkdir -p <REPORT_DIR>
```

**Filename:**
- Single run: `<REPORT_DIR>/YYYY-MM-DD-<run_name>.md`
- Compare: `<REPORT_DIR>/YYYY-MM-DD-compare-<base>-vs-<compare>.md`

**Sections:**
- Executive Summary → **Narrative Summary Prompt** from `references/prompts.md`
- Type A: Score Distribution → fill directly from `RUN_DATA.scores.distributions`
- Type A: Failure Analysis → fill from `RUN_DATA.failure_signals`
- Type A: Failing Items → read per-item from `RUN_DATA.items`
- **Type B: Behavior Diagnostics** (new, only if --ops) → fill from `RUN_DATA.ops_metrics`:
  - Pact Health: `pact_error_breakdown`, `pact_retry_stats`, `pact_first_submit_success_rate`
  - Session Progress: `session_stage_distribution` + bar chart
  - Recipe Quality: `recipe_search_quality` (including `high_quality_rate`, `avg_query_quality_score`)
- Improvement Directions → **Improvement Directions Prompt** from `references/prompts.md`

Follow `references/report-template.md` for structure and formatting.

**Print completion:**
```
✓ Report written to <report_path>
  Run: <dataset_name> / <run_name>
  Grade: <grade>  Pass rate: <pass_rate>%  (<pass_count>/<total_items>)
  Failures: <failing_count> items  |  Missing traces: <traces_missing>
```

---

## Troubleshooting

| Problem | Cause | Fix |
|---------|-------|-----|
| `data directory not found` | Data not fetched | Run `browse.py --fetch DATASET/RUN` |
| `No dataset_run entries found` | Only traces cached | Fetch a run first |
| `key not found` | Wrong key format | Use column 1 from `--list` output |
| `No numeric scores found` | Traces not cached or scores missing | Fetch traces by UUID |
| Script exits non-zero | Parse error | Show error, check data dir path |
