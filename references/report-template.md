# Report Template

**Output path:** `<REPORT_DIR>/YYYY-MM-DD-<run_name>.md`
(sanitize run_name: replace `/` and spaces with `-`)

---

```markdown
# Eval Run Report: <dataset_name> / <run_name>

**Grade: <grade>**  ·  Pass rate: <pass_rate>%  ·  <pass_count>/<total_items> items passing

**Date:** <today>  |  **Primary Score:** <primary_score>  |  **Fetched:** <fetched_at>
*(Coverage: <traces_cached>/<total_items> traces cached — <traces_missing> items missing trace data)*

---

## Executive Summary

<Narrative Summary Prompt output — 3–5 sentences, flowing prose>

---

## Score Distribution

| Score | Mean | Median | Min | Max | Pass (≥0.5) | Fail | Grade |
|-------|------|--------|-----|-----|-------------|------|-------|
<one row per score_name; Grade column shows letter grade for primary score, "—" for others>

**Distribution chart (<primary_score>):**
```
0.0 – 0.2  │ <bar>  <count>
0.2 – 0.5  │ <bar>  <count>
0.5 – 0.8  │ <bar>  <count>
0.8 – 1.0  │ <bar>  <count>
```
(bar = "█" × count, max 40 chars; if count = 0, show empty bar "·")

---

## Failure Analysis

**<failing_count> failing items** of <total_items> total (<traces_missing> missing trace data).

| Dimension | Breakdown |
|-----------|-----------|
| Operation Type | <by_operation_type: "transfer: 3, swap: 2"> |
| Difficulty | <by_difficulty: "hard: 5, medium: 2, easy: 1"> |
| Chain | <by_chain: "ETH: 4, SOL: 2, unknown: 2"> |

**Patterns:**
<Failure Pattern Analysis Prompt output — bullet list, 3–5 patterns>

---

## Failing Items

| Item ID | <primary_score> | <other scores…> | Operation | Difficulty | Chain | Input |
|---------|-----------------|-----------------|-----------|------------|-------|-------|
<one row per failing item, sorted by primary score ascending>
<input_summary truncated to 60 chars; add "…" if truncated>

<for each failing item where trace_cached == true, after the table:>

### <item_id>
**Agent output:** <trace_output_summary, truncated to 300 chars>
<if score.comment non-empty: **Judge reasoning:** <comment>>
<if secondary score anomaly (non-primary score > 0.6 on failing item): ⚠️ <score_name>=<value>>

---

## Improvement Directions

<Improvement Directions Prompt output — numbered P1–P5 list>

---

## Appendix: All Items

| Item ID | <primary_score> | Passing | Operation | Difficulty | Chain |
|---------|-----------------|---------|-----------|------------|-------|
<failing items first, then passing items, each group sorted by primary score ascending>
<passing items: metadata shown as "—" (slimmed to reduce context)>
```

---

---

## Compare Report Template (use when COMPARE_MODE=true)

**Report filename:** `<REPORT_DIR>/YYYY-MM-DD-compare-<base_run_sanitized>-vs-<compare_run_sanitized>.md`

```markdown
# Eval Comparison Report: <base_run> → <compare_run>

**Date:** <today>  |  **Primary Score:** <primary_score>

---

## Verdict

<1–2 sentences: improvement / regression / mixed / no change with key evidence>

---

## Score Delta

| Score | Before (mean) | After (mean) | Δ Mean | Before pass% | After pass% | Δ pp | Trend |
|-------|--------------|-------------|--------|-------------|------------|------|-------|
<one row per score in score_deltas; mark primary with *; use ↑↓→ for Trend>

**Items changed:** +<now_passing> now passing  |  −<now_failing> now failing  |  ↑<moved_up> score up  |  ↓<moved_down> score down

---

## Anomalies

<list each anomaly as "**type**: description"; if none, write "None detected.">

---

## Failure Dimension Changes

| Dimension | Value | Before | After | Δ | Trend |
|-----------|-------|--------|-------|---|-------|
<rows for operation_type, difficulty, chain where delta != 0>

---

## Failing Items (new run)

<same as single-run Failing Items section, using KEY2's data>

---

## Improvement Directions

<Improvement Directions Prompt output, incorporating comparison context>

---

## Appendix: All Items (new run)

<same as single-run Appendix, using KEY2's data>
```

---

## Completion Message

After writing the report, print to conversation:

**Single run:**
```
✓ Report written to <report_path>
  Run: <dataset_name> / <run_name>
  Grade: <grade>  Pass rate: <pass_rate>%  (<pass_count>/<total_items>)
  Failures: <failing_count> items  |  Top pattern: <top dimension and value from failure_signals>
  Missing traces: <traces_missing>
```

**Compare mode:**
```
✓ Comparison report written to <report_path>
  <base_run> → <compare_run>
  Pass rate: <before_pass_rate>% → <after_pass_rate>%  (<pass_rate_delta_str>)
  Mean score: <before_mean> → <after_mean>  (<primary_score_delta_str>)
  Anomalies: <count>  |  Items changed: +<now_passing> / −<now_failing>
```
