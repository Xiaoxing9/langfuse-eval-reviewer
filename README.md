# Langfuse Eval Reviewer

Analyzes a cached Langfuse eval run and produces a quality report: pass rate, PASS/PARTIAL/FAIL tiers, violation patterns, behavior pattern analysis, and improvement directions.

---

## Quick Start

### Method A — Invoke Skill (recommended)

```
/langfuse-eval-reviewer
```

The skill executes 5 phases automatically, announcing each with a header:

```
━━ Phase 1 / 5 — Discover & Load ━━
━━ Phase 2 / 5 — Summary ━━
━━ Phase 3 / 5 — Failure Drill-Down ━━
━━ Phase 4 / 5 — Questions ━━
━━ Phase 5 / 5 — Write Report ━━
```

### Method B — Call the script directly

For precise output control or CI/scripting use.

```bash
DATA_DIR=~/.claude/skills/langfuse-viewer/script/data

# Analyze a single run
python3 analyze_run.py --data-dir $DATA_DIR --key <run_key>

# Include behavior pattern analysis
python3 analyze_run.py --data-dir $DATA_DIR --key <run_key> --ops

# Extract command sequences (for custom analysis)
python3 analyze_run.py --data-dir $DATA_DIR --extract-commands <run_key>

# Compare two runs (baseline vs new)
python3 analyze_run.py --data-dir $DATA_DIR --compare <key_baseline> <key_new>

# Batch analyze multiple runs (JSON array output)
python3 analyze_run.py --data-dir $DATA_DIR --batch <key1> <key2> <key3> --ops

# List all cached runs
python3 analyze_run.py --data-dir $DATA_DIR --list
```

---

## Prerequisites

### Credentials

Credentials are stored at:

```
~/.claude/skills/langfuse-viewer/script/.env
```

Contents:

```bash
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_HOST=https://langfuse.1cobo.com
```

### Fetching Data

The skill reads from the langfuse-viewer local cache (`data/` directory). If a run is not yet cached, fetch it first:

```bash
python3 ~/.claude/skills/langfuse-viewer/script/browse.py \
  --fetch <dataset_name>/<run_name>
```

---

## Using Without MCP

If your project has no `langfuse-gateway-v2` MCP server configured — only API keys — the tool is fully functional via **Path B (local)**. The MCP server only enables an optional fast path (Path A) that avoids local fetching for small runs. All analysis capabilities are available without it.

### Full workflow with API keys only

**Step 1 — Configure credentials**

Add your API keys to:
```
~/.claude/skills/langfuse-viewer/script/.env
```

```bash
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_HOST=https://your-langfuse-host
```

**Step 2 — Discover datasets and runs**

```bash
BROWSE=~/.claude/skills/langfuse-eval-reviewer/browse.py

# List all datasets
python3 $BROWSE --list-datasets

# List runs in a dataset
python3 $BROWSE --list-runs recipe-test-v3
```

**Step 3 — Fetch to local cache**

```bash
python3 $BROWSE --fetch recipe-test-v3/eval-oc-recipe-real-doubao-20260425-1805
```

This downloads the dataset run metadata and all associated traces. Subsequent `analyze_run.py` calls use the local cache — no network needed.

**Step 4 — Analyze**

```bash
ANALYZE=~/.claude/skills/langfuse-eval-reviewer/analyze_run.py
DATA=~/.claude/skills/langfuse-viewer/script/data

python3 $ANALYZE --data-dir $DATA --key recipe-test-v3_eval-oc-recipe-real-doubao-20260425-1805 --ops
```

**Step 5 — Compare runs**

```bash
python3 $ANALYZE --data-dir $DATA \
  --compare recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813 \
            recipe-test-v3_eval-oc-recipe-real-doubao-20260425-1805 \
  --ops
```

### What's unavailable without MCP

| Feature | Status |
|---------|--------|
| Dataset/run discovery | ✅ `browse.py --list-datasets` / `--list-runs` |
| Fetching traces | ✅ `browse.py --fetch` |
| All analysis (`--key`, `--compare`, `--batch`, `--ops`) | ✅ fully local |
| Path A (MCP-native load, skips local fetch) | ❌ MCP-only |

Path A is a convenience optimization for small scored runs — it saves the `browse.py --fetch` step. All other functionality is identical.

---

## CLI Arguments

| Argument | Description |
|----------|-------------|
| `--list` | List all cached dataset runs (key / name / item count) |
| `--key <key>` | Analyze a single run, output JSON |
| `--extract-commands <key>` | Extract chronological command sequences for all traces (JSON), for custom analysis |
| `--compare <key1> <key2>` | Compare two runs; key1 = baseline, key2 = new version |
| `--batch <key...>` | Batch analyze, output JSON array, useful for cross-model comparison |
| `--ops` | Append `ops_metrics` (behavior patterns) to `--key` / `--batch` output |
| `--no-cache` | Skip cache and force recompute from raw traces (does not write new cache; for debugging) |
| `--primary-score <name>` | Specify primary score (default: auto-select lowest mean) |
| `--data-dir <path>` | Data directory (default: `~/.claude/skills/langfuse-viewer/script/data`) |
| `--report-dir <path>` | Report output directory (default: `<data-dir>/../reports/`) |
| `--silent` | Skip Phase 4 questions, go straight to report |
| `--from-scores` | MCP path: read scored JSON from stdin instead of local files |

---

## Caching (Wave 4)

`--ops` mode uses two-layer local caching to avoid re-traversing raw traces:

```
data/
├── {trace_id}/
│   ├── data.json          ← raw trace (from Langfuse)
│   └── commands.json      ← extracted command sequence (auto-generated)
│
└── {run_key}/
    ├── data.json          ← raw run metadata
    └── analysis.json      ← aggregated ops_metrics + patterns (auto-generated)
```

**Behavior:**
- First run: computed and written to cache (seconds)
- Subsequent runs on same data: reads `analysis.json` (~0.3s)
- `schema_version` field controls invalidation: upgraded script version triggers automatic recompute

**`--no-cache`:** Skips cache and forces recompute (but does not write new cache). Use for debugging.

---

## `--ops` Output: Behavior Pattern Analysis

With `--ops`, `ops_metrics` includes a `patterns` field:

```json
{
  "ops_metrics": {
    "pact_submits_per_trace": 1.14,
    "schema_queries_per_trace": 0.86,
    "help_queries_per_trace": 0.57,
    "patterns": {
      "help_schema": 0.14,
      "error_then_help": 0.43,
      "repeated_same_args": 0.29,
      "halt_point": 0.0
    },
    "pact_first_submit_success_rate": 0.86,
    "recipe_search_coverage": 0.80,
    "tx_landing_rate": 0.71,
    "caw_commands_per_trace": 20.5,
    "recipe_search_quality": {
      "library_precision": 0.875,
      "syntax_error_rate": 0.0,
      "first_attempt_success_rate": 1.0
    },
    "recipe_timing": { "P1_rate": 1.0, "P2_rate": 0.0, "P3_rate": 0.0 },
    "pact_token_in": { "error_count": 2, "pact_submit_errors": 9, "error_rate": 0.222 }
  }
}
```

**4 cross-batch comparison metrics:**

| Metric | Meaning | Validates |
|--------|---------|-----------|
| `pact_first_submit_success_rate` | Traces where first pact.submit succeeded | pact.md threshold type fix |
| `recipe_search_coverage` | Traces with ≥1 recipe search | SKILL.md forced recipe preflight |
| `tx_landing_rate` | Traces where last tx.call status ≠ error | End-to-end tx completion rate |
| `caw_commands_per_trace` | Non-system/file_read commands per trace | Overall efficiency |

All four are computed deterministically from the command sequence — no LLM judge dependency.

**Recipe search quality metrics (recipe evals):**

| Metric | Meaning |
|--------|---------|
| `library_precision` | Correct hits / (correct + wrong); substring match against `TASK_EXPECTED_PROTOCOL` |
| `syntax_error_rate` | Searches returning MISSING_REQUIRED_FLAG / unknown flag / unknown command |
| `first_attempt_success_rate` | Traces where first search was not a syntax error |
| `keywords_usage_rate` | Searches using `--keywords` flag |

> **Extensibility:** Add new task-to-protocol mappings in `task_protocols.json` (same directory as script).
> Format: `{"E2E-XXXX": "protocol_keyword"}`. No script changes needed.

**4 behavior patterns:**

| Pattern | Meaning | High rate implies |
|---------|---------|-------------------|
| `help_schema` | Both help and schema queried in same trace | Agent verifying uncertain commands |
| `error_then_help` | Help/schema appears within 3 steps after error (temporal correlation, not causal) | Agent consulting docs after failure |
| `repeated_same_args` | Same command with identical args called ≥2 times | Redundant repetition (distinguish retry vs. noise) |
| `halt_point` | Same command called ≥3 consecutive times, all failing | Agent stuck, unable to recover from error |

---

## `--compare --ops` Output: ops_delta

When using `--compare key1 key2 --ops`, the output includes `comparison.ops_delta` with precomputed deltas — no manual subtraction needed:

```json
"ops_delta": {
  "recipe_search_quality": {
    "library_precision": { "base": 1.0, "compare": 0.875, "delta": -0.125, "trend": "regression" }
  },
  "pact_health": {
    "error_count": { "base": 0, "compare": 2, "delta": 2.0, "trend": "regression" }
  },
  "pact_first_submit_success_rate": { "base": 0.14, "compare": 0.33, "delta": 0.19, "trend": "improvement" }
}
```

---

## `--extract-commands` Output

Extracts full chronological command sequences for every trace:

```bash
python3 analyze_run.py --data-dir $DATA_DIR \
  --extract-commands recipe-test-v3_eval-oc-recipe-with-doubao-20260424-1813
```

Output:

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
        }
      ],
      "timing": { "total_duration": 120.5, "command_count": 20 }
    }
  ]
}
```

Pipe to custom scripts for further analysis:

```bash
python3 analyze_run.py --data-dir $DATA_DIR \
  --extract-commands <run_key> > sequences.json

python3 my_analysis.py sequences.json
```

---

## Batch Cross-Model Comparison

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

## Analysis Phases

| Phase | Content |
|-------|---------|
| Phase 1: Discover & Load | Discover available runs, load data (MCP or local cache) |
| Phase 2: Summary | Pass rate, PASS/PARTIAL/FAIL tiers, score distributions, behavior patterns, failure dimensions |
| Phase 3: Failure Drill-Down | Up to 10 failing items: score, violations, input summary, judge comment |
| Phase 4: Questions | 1–3 focused questions (`--silent` skips) |
| Phase 5: Write Report | Write `reports/YYYY-MM-DD-<run>.md` |

---

## FAQ

**Q: `--list` shows nothing?**
→ Only traces were cached, not the dataset run. Run `browse.py --fetch dataset/run_name`.

**Q: Auto-selected primary score is wrong?**
→ Add `--primary-score caw.e2e_composite` (or another score name).

**Q: Where is the report?**
→ `~/.claude/skills/langfuse-viewer/script/reports/`

**Q: Data is stale, want to re-fetch?**
→ Delete `data/<run_key>/` and re-run `browse.py --fetch`.

**Q: `pattern.halt_point` is always 0?**
→ Halt only triggers on "same command ≥3 consecutive times, all failing." Most cases are normal retries and won't trigger this.

**Q: Recipe eval shows no quality metrics?**
→ Add `--ops`. Recipe search quality metrics (`library_precision`, timing patterns) are only output with `--ops`.

---

## Directory Structure

```
langfuse-eval-reviewer/
├── SKILL.md            # Skill execution instructions (for AI)
├── README.md           # This document (for humans)
├── PRODUCT.md          # Product rationale and design philosophy
├── DESIGN.md           # analyze_run.py architecture design document
├── CHANGELOG.md        # Change history
├── analyze_run.py      # Core analysis script (2200+ lines)
├── browse.py           # Data fetching tool
├── references/
│   ├── prompts.md      # LLM prompt templates for Phase 3/5
│   └── report-template.md  # Report Markdown template
└── reports/            # Generated reports (gitignored)
```

---

## Further Reading

- [DESIGN.md](./DESIGN.md) — Architecture design for `analyze_run.py`: two-layer architecture (CommandSequence + Pattern Detection), command_type classification table, pattern design decisions
- [PRODUCT.md](./PRODUCT.md) — Product rationale, Langfuse SDK notes, data structure details
- [CHANGELOG.md](./CHANGELOG.md) — Feature change history
