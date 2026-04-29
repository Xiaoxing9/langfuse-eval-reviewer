# Langfuse Eval Reviewer — Development Log

## v2.9.1 — 2026-04-29 Bug Fixes & Doc Cleanup

### Fixed
- **`_classify_pact_error()` missing `token_in` branch** (code bug, not just docstring): messages containing `"token_in"` were silently falling through to `"other"`. Added the missing check between `json_format` and `balance`.
- **SKILL.md `--ops` description outdated**: now lists v2.9 fields and explicitly marks Type B metrics as CAW-only.
- **SKILL.md Compare Ops Delta used stale field path**: `pact_health.error_count` → `pact_error_breakdown.token_in` (v2.9 renamed this field).
- **`report-template.md` Session Completion bar hardcoded `total = 17`**: replaced with "sum of all stage counts" to work for any dataset size.
- **Compare report template missing Type B section**: added Pact Health comparison table and Session Completion bar chart to Compare Report Template.

### Removed
- `references/recipe-slug-mapping-pending.md`: content fully superseded by `task_protocols.json` (the machine-readable source of truth). The "pending" entries had already been added to the JSON.

---

## v2.9 — 2026-04-28 Type A/B Separation + 4 New Computed Metrics

### Background
Previous reports mixed LLM grader scores and locally computed behavior metrics without distinguishing their origin, making it unclear which metrics were authoritative versus diagnostic.

### Added
- **Type A / Type B metric distinction**: SKILL.md Phase 2 and report-template.md now clearly label Langfuse grader scores (Type A) vs locally computed behavior diagnostics (Type B).
- **`pact_error_breakdown`** (Type B, per-run): classifies pact submit errors into 7 buckets — `missing_flag`, `invalid_flag`, `json_format`, `token_in`, `balance`, `policy_denied`, `other`. Uses new `_classify_pact_error()` helper.
- **`session_stage_distribution`** (Type B, per-run): classifies each trace into one of 5 stages — `completed`, `mid_tx`, `pact_only`, `pact_failed`, `no_pact`. Per-trace field: `session_stage`.
- **`pact_retry_stats`** (Type B, per-run): `first_submit_failed_count`, `needed_retry_count`, `retry_success_rate` (retry succeeded / first failed), `avg_retries_needed`.
- **Recipe query quality scoring** (Type B, per-search): `query_quality` object added to each `recipe_search_details` entry — `length_bucket` (empty/short/ok/long), `has_protocol`, `has_action`, `score` (0–3). Aggregated into `recipe_search_quality.high_quality_rate` and `avg_query_quality_score`.
- New constants `_KNOWN_PROTOCOLS` and `_ACTION_VERBS` for vocabulary-based query scoring.
- Type B section added to report-template.md: Pact Health, Session Completion (bar chart), Recipe Quality.

### Schema Version
`SCHEMA_VERSION` bumped from `2.8` → `2.9`. Existing caches auto-invalidate and recompute.

---

## v1.0.0 — 2026-04-27 Recipe Search Quality Metrics + Compare ops_delta

### Background
The 0424/0425 recipe eval report required ad-hoc Python scripts to analyze recipe search behavior. This release codifies those analyses as standard `--ops` output and fixes the missing delta in compare mode.

### Added
- **`recipe_search_quality`** (in `--ops`): `library_precision`, `syntax_error_rate`, `first_attempt_success_rate`, `keywords_usage_rate`, `avg_query_length`
- **`recipe_timing`** (in `--ops`): P1 (search before pact submit) / P2 (no search) / P3 (reversed) trace rates
- **`pact_token_in`** (in `--ops`): `token_in` error count and its share of all pact submit errors
- **`comparison.ops_delta`** (in `--compare --ops`): before/after/delta/trend for recipe metrics, pact health, and core ops rates — no manual subtraction needed
- **`task_protocols.json` external config**: `TASK_EXPECTED_PROTOCOL` can be extended via a JSON file in the same directory as the script, without modifying the script
- **Recipe eval auto-detection**: SKILL.md now mandates `--ops` when run key contains `recipe` or `score_names` includes `caw.recipe_searched`
- **`hit_unverified` classification**: recipe searches with results but no task-protocol mapping — excluded from `library_precision` denominator to avoid false precision

### Fixed
- **pact submit output with multiple concatenated JSON objects caused `json.loads()` "Extra data" error**: switched to `raw_decode()` to parse only the first JSON object; `pact_submit_errors` now counts correctly (was always 0)
- **`wrong_recipe_count` trend direction was inverted**: higher is worse, corrected to "regression" on positive delta

### Schema Version
`SCHEMA_VERSION` bumped from `2.6` → `2.7`. Existing caches auto-invalidate and recompute.

---

## v0.9.0 — 2026-04-25 Eval Comparison Metrics + Two-Layer Cache

### Background
The 0425 vs 0424 eval comparison required cross-batch deterministic metrics (LLM judge scores are not directly comparable across runs). Additionally, `--ops` re-traversed raw traces every run, making repeated analysis slow.

### Added

**Wave 3: 4 Cross-Batch Comparison Metrics**

Added to `_aggregate_ops()` return value:

| Metric | Computation | Validates |
|--------|-------------|-----------|
| `pact_first_submit_success_rate` | Fraction of traces where first pact.submit succeeded | pact.md Bug B fix (threshold type) |
| `recipe_search_coverage` | Fraction of traces with ≥1 recipe search | SKILL.md forced recipe preflight |
| `tx_landing_rate` | Fraction of traces where last tx.call status ≠ error | End-to-end tx completion |
| `caw_commands_per_trace` | Mean non-system/file_read commands per trace | Overall efficiency |

All four computed deterministically from command sequence — no LLM judge dependency.

**Wave 4: Two-Layer Cache**

Added 3 cache helper functions and two-layer persistent storage:

- **Per-trace:** `{trace_id}/commands.json` — command sequence metadata + per-trace ops (lightweight, no raw input/output)
- **Per-run:** `{run_key}/analysis.json` — aggregated `ops_metrics` + patterns
- `schema_version` field controls invalidation: version mismatch triggers automatic recompute
- `--no-cache` flag: skip cache and force recompute (does not write new cache)

### Fixed
- Pattern `halt_point` false positive: `file_read:read` with empty `subcmd` triggered loop detection when reading multiple different files. Fixed: `unknown` command type and `file_read` are excluded from halt detection.

---

## v0.8.0 — 2026-04-25 Pattern Detection (Wave 2)

### Added
Four behavior patterns built on top of command sequence:

| Pattern | Trigger |
|---------|---------|
| `help_schema` | Both help and schema queries in same trace |
| `error_then_help` | Help/schema appears ≤3 steps after an error (temporal co-occurrence) |
| `repeated_same_args` | Same command + same args called ≥2 times (excludes normal multi-step workflows with varying args) |
| `halt_point` | Same command called ≥3 consecutive times, all failing |

Integrated into `--ops` output as `patterns` aggregate rates.

**Design note on `repeated_same_args`:** Previous design grouped all repeated calls together, yielding `repeated_commands = 1.00` for all models with no diagnostic value. Split into `same_args` (potentially redundant) vs `diff_args` (normal workflow). Only `same_args` groups count toward `repeated_same_args_rate`.

**Design note on `halt_point`:** Must be ≥3 **consecutive** failures of the same command. If the command ultimately succeeds, it is treated as a normal retry, not a halt.

---

## v0.7.0 — 2026-04-24 MCP-Native Path

### Added
- `--from-scores` mode: reads scored JSON from stdin (MCP path), no local files required
- SKILL.md Path A: uses `list_scores` MCP tool to fetch scores, then pipes to `analyze_run.py --from-scores`
- Fallback to Path B (local cache) if MCP returns 0 scores

---

## v0.6.0 — 2026-04-24 Three-Tier Result Classification

### Added
- PASS / PARTIAL / FAIL three-tier classification (parses `Result:` tags in grader comments)
- Violation type extraction (`[P1]` and `[P2]` tags in grader comments)
- Phase 2 grader sanity check: spot-checks top 2 violation types to catch false positives

---

## v0.5.0 — 2026-04-22 BOOLEAN and CATEGORICAL Score Support

### Added
- BOOLEAN scores mapped to 0.0/1.0 quality scores
- CATEGORICAL scores output distribution (not pass/fail)
- `other_scores_skipped` field replacing `non_numeric_scores_skipped`

---

## v0.4.0 — 2026-04-22 Run Comparison (`--compare`)

### Added
- `--compare KEY1 KEY2`: side-by-side run comparison
- Score delta computation (mean, pass rate, median)
- Automatic regression/improvement detection
- Item state change tracking (now passing / now failing / score moved up/down)
- Anomaly detection with threshold-based triggers

---

## v0.3.0 — 2026-04-22 Migrate to Langfuse SDK Pydantic Models

### Changed
- `analyze_run.py` uses `TraceWithFullDetails`, `Observation`, `Score` Pydantic models
- Replaced 400 lines of manual `dict.get()` chains with typed model access
- `trace_output_summary()` simplified: 40 → 25 lines

---

## v0.2.0 — 2026-04-22 `browse.py` Data Fetching Tool

### Added
- `browse.py` script for remote dataset/run discovery and local cache management
- `--list-datasets`, `--list-runs`, `--list-local`, `--fetch`, `--fetch-trace` commands

---

## v0.1.1 — 2026-04-22 Score / Metric Classification Fix

### Fixed
- Issue #1: Operational metrics (e.g. `error_count`, `caw_command_count`) were being treated as quality scores. Fixed via name suffix detection and `max > 1.0` heuristic.
- Primary score selection now restricted to quality scores only.

---

## v0.1.0 — 2026-04-21 Initial Implementation

Initial release: 5-phase analysis, `analyze_run.py`, `SKILL.md`.

Features: score distributions, pass/fail classification, failure dimension breakdown, per-item drill-down, Phase 4 questions, report generation.
