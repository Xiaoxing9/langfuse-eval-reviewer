#!/usr/bin/env python3
"""
Langfuse Eval Run Preprocessor.

Usage:
  python3 analyze_run.py --data-dir <path> --list
  python3 analyze_run.py --data-dir <path> --key <key> [--primary-score <name>] [--ops]
  python3 analyze_run.py --data-dir <path> --compare <key1> <key2> [--primary-score <name>]
  python3 analyze_run.py --data-dir <path> --batch <key1> <key2> ... [--ops]
  python3 analyze_run.py --from-scores --dataset <name> --run <name> [--primary-score <name>]
      (reads MCP scores JSON from stdin; see cmd_from_scores for format)

  --ops: append ops_metrics section with pact/schema/util/recipe counts per trace
  --batch: analyze multiple runs and output a JSON array for side-by-side comparison

Output: JSON to stdout.
Requirements: Python 3.10+, langfuse>=4.0.0.
"""
import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

from langfuse.model import TraceWithFullDetails

PASS_THRESHOLD = 0.5
PARTIAL_THRESHOLD = 0.75   # score >= PARTIAL_THRESHOLD → PASS; >= PASS_THRESHOLD → PARTIAL; else FAIL
GRADE_THRESHOLDS = [(90, "A"), (75, "B"), (60, "C"), (45, "D"), (0, "F")]
PRIMARY_SCORE_PRIORITY = ["task_success", "success", "pass"]
METRIC_SUFFIXES = ("_count", "_seconds", "_duration", "_source")
SCHEMA_VERSION = "2.9"  # bump when cache format changes to force recompute

# v2.9: Known protocol names and action verbs for recipe query quality scoring.
_KNOWN_PROTOCOLS = {
    "aave", "uniswap", "compound", "superfluid", "raydium", "orca",
    "marinade", "polymarket", "weth", "x402", "jupiter", "solana",
    "ethereum", "base", "polygon", "arbitrum", "optimism",
}
_ACTION_VERBS = {
    "swap", "transfer", "supply", "stake", "unstake", "wrap", "unwrap",
    "stream", "deposit", "withdraw", "auth", "sign", "dca", "borrow",
    "repay", "approve", "send", "buy", "sell", "lend", "flash",
}


def _classify_pact_error(message: str) -> str:
    """Classify a pact submit error message into a diagnostic bucket.

    Returns one of: missing_flag, invalid_flag, json_format, token_in,
    balance, policy_denied, other.
    """
    msg = message.lower()
    if "required flag" in msg or "not set" in msg:
        return "missing_flag"
    if "unknown flag" in msg or "unknown command" in msg:
        return "invalid_flag"
    if "json" in msg and ("invalid" in msg or "unmarshal" in msg or "cannot" in msg):
        return "json_format"
    if "token_in" in msg:
        return "token_in"
    if "insufficient" in msg or "balance" in msg:
        return "balance"
    if "policy" in msg:
        return "policy_denied"
    return "other"


# Task-to-expected-protocol mapping for recipe correctness classification.
# Keyed by EVAL tag (e.g. "E2E-SXNN"); value is a substring expected in the recipe name.
# Used by _classify_recipe_search() when the eval tag is available.
#
# To extend: add entries to task_protocols.json in the same directory as this script.
# Format: {"E2E-XXXX": "protocol_keyword", ...}
# Entries in the JSON file override built-in defaults below.
_TASK_EXPECTED_PROTOCOL_BUILTIN: dict[str, str] = {
    "E2E-SXNN": "aave",
    "E2E-LQED": "uniswap",
    "E2E-LA62": "uniswap",
    "E2E-B7DJ": "aave",
    "E2E-8TUW": "weth",
    "E2E-7KSR": "weth",
    "E2E-0HEG": "uniswap",
}

def _load_task_protocol_map() -> dict[str, str]:
    """Load task-to-protocol mapping, merging built-ins with optional task_protocols.json."""
    mapping = dict(_TASK_EXPECTED_PROTOCOL_BUILTIN)
    config_path = Path(__file__).parent / "task_protocols.json"
    try:
        if config_path.exists():
            extra = json.loads(config_path.read_text())
            if isinstance(extra, dict):
                mapping.update(extra)
    except Exception:
        pass
    return mapping

TASK_EXPECTED_PROTOCOL: dict[str, str] = _load_task_protocol_map()

import re

def parse_grader_result(comment: str) -> str | None:
    """Extract PASS/PARTIAL/FAIL from 'Result: X' line in grader comment."""
    if not comment:
        return None
    m = re.search(r"Result:\s*(PASS|PARTIAL|FAIL)", comment, re.IGNORECASE)
    return m.group(1).upper() if m else None


def parse_violations(comment: str) -> list[str]:
    """Extract violation type names from '[P1] Type Name: ...' patterns in grader comment.

    Returns list of violation type strings, e.g. ['Wrong Tool Selection', 'Unclear Next Step'].
    """
    if not comment:
        return []
    # Match [P1] or [P2] followed by violation name (everything up to : or newline)
    return re.findall(r"\[P\d+\]\s*([^:\n]+?)(?=:|$)", comment, re.MULTILINE)


def load_json(path: Path) -> dict | None:
    """Load JSON file, return None if missing or invalid."""
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


# --- Cache helpers (Wave 4) ---

def _load_cache(path: Path) -> dict | None:
    """Load a JSON cache file if it exists and schema_version matches current SCHEMA_VERSION."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    if data.get("schema_version") != SCHEMA_VERSION:
        return None
    return data


def _save_cache(path: Path, data: dict) -> None:
    """Write data to a JSON cache file. Non-fatal on failure."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    except OSError:
        pass


def _slim_commands(commands: list[dict]) -> list[dict]:
    """Slim commands for cache storage while keeping key diagnostic info.

    Strategy:
    - Key command types (recipe, pact, tx, status): full input + full output, no truncation.
      These are the commands analysts need to read verbatim to diagnose failures.
    - All other commands: metadata only + output truncated to 500 chars.
    """
    # Command types where we keep full input/output for diagnostics
    FULL_CAPTURE_TYPES = {"recipe", "pact", "tx", "status"}

    slimmed = []
    for cmd in commands:
        ctype = cmd.get("command_type", "")
        full_capture = ctype in FULL_CAPTURE_TYPES

        slim = {
            "index": cmd.get("index"),
            "obs_name": cmd.get("obs_name"),
            "command_type": ctype,
            "subcmd": cmd.get("subcmd"),
            "status": cmd.get("status"),
            "error_code": cmd.get("error_code"),
            "start_time": cmd.get("start_time"),
            "duration_ms": cmd.get("duration_ms"),
        }

        # Full input for key command types
        if full_capture and "input" in cmd:
            inp = cmd["input"]
            slim["input"] = inp if isinstance(inp, dict) else {"raw": str(inp)[:2000]}

        # Output: full for key types, truncated for others
        if "output" in cmd:
            output = cmd["output"]
            limit = None if full_capture else 500
            if isinstance(output, str):
                slim["output"] = output if limit is None else output[:limit]
            elif isinstance(output, dict):
                output_str = json.dumps(output, ensure_ascii=False)
                slim["output"] = output_str if limit is None else output_str[:limit]
            else:
                s = str(output)
                slim["output"] = s if limit is None else s[:limit]

        slimmed.append(slim)

    return slimmed


def cmd_list(data_dir: Path) -> None:
    """Print all dataset_run entries as TSV: key\tname\titem_count\tfetched_at"""
    if not data_dir.exists():
        print(f"Error: data directory not found: {data_dir}", file=sys.stderr)
        sys.exit(1)

    found = []
    for entry_dir in sorted(data_dir.iterdir()):
        if not entry_dir.is_dir():
            continue
        meta = load_json(entry_dir / "meta.json")
        if meta and meta.get("type") == "dataset_run":
            data = load_json(entry_dir / "data.json")
            item_count = len((data or {}).get("run_items", []))
            found.append((
                meta["key"],
                meta.get("id", meta["key"]),
                item_count,
                meta.get("fetched_at", ""),
            ))

    if not found:
        print("No dataset_run entries found in cache.", file=sys.stderr)
        sys.exit(0)

    for key, name, count, fetched_at in found:
        print(f"{key}\t{name}\t{count}\t{fetched_at}")


def resolve_item_metadata(scores: list[Any]) -> dict:
    """Extract item metadata from the first score that has it."""
    for s in scores:
        m = s.metadata if hasattr(s, 'metadata') else s.get("metadata") or {}
        if m:
            return {
                "item_id":        m.get("item_id", "unknown") if isinstance(m, dict) else getattr(m, "item_id", "unknown"),
                "operation_type": m.get("operation_type", "unknown") if isinstance(m, dict) else getattr(m, "operation_type", "unknown"),
                "difficulty":     m.get("difficulty", "unknown") if isinstance(m, dict) else getattr(m, "difficulty", "unknown"),
                "chain":          (m.get("chain") or m.get("chain_id") or "unknown") if isinstance(m, dict) else (getattr(m, "chain", None) or getattr(m, "chain_id", "unknown")),
            }
    return {"item_id": "unknown", "operation_type": "unknown",
            "difficulty": "unknown", "chain": "unknown"}


def input_summary(trace: TraceWithFullDetails | dict, max_chars: int = 200) -> str:
    """First max_chars of trace.input, JSON-serialized if not a string."""
    inp = trace.input if isinstance(trace, TraceWithFullDetails) else (trace.get("trace", {}).get("input") or trace.get("input"))
    if inp is None:
        return ""
    s = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False)
    return s[:max_chars]


def trace_output_summary(trace: TraceWithFullDetails | dict, max_chars: int = 300) -> str:
    """Get agent output text. Fallback: last GENERATION observation.

    In self-hosted Langfuse, trace.output is often null.
    """
    if isinstance(trace, TraceWithFullDetails):
        out = trace.output
        observations = trace.observations or []
    else:
        raw_trace = trace.get("trace", {})
        out = raw_trace.get("output")
        observations = sorted(
            raw_trace.get("observations", []),
            key=lambda o: o.get("start_time") or ""
        )

    if out:
        s = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
        return s[:max_chars]

    # Fallback: last GENERATION observation
    generations = [o for o in observations if (o.type if hasattr(o, 'type') else o.get("type")) == "GENERATION"]
    if generations:
        last_gen = generations[-1]
        gen_out = last_gen.output if hasattr(last_gen, 'output') else last_gen.get("output")
        if gen_out:
            if isinstance(gen_out, list):
                parts = [item if isinstance(item, str) else item.get("text", "") if isinstance(item, dict) else "" for item in gen_out]
                s = " ".join(p for p in parts if p)
            else:
                s = gen_out if isinstance(gen_out, str) else json.dumps(gen_out, ensure_ascii=False)
            return s[:max_chars]
    return ""


def classify_scores(
    score_names: list[str],
    all_score_values: dict[str, list[float]],
) -> dict[str, str]:
    """Classify each score as 'score' (normalized 0-1 quality) or 'metric' (raw count/measurement).

    Rules (priority order):
    1. Name ends with METRIC_SUFFIXES → metric
    2. Max value across all items > 1.0 → metric (multi-item fallback)
    3. Default → score
    """
    kinds = {}
    for name in score_names:
        if any(name.endswith(s) for s in METRIC_SUFFIXES):
            kinds[name] = "metric"
        elif all_score_values.get(name) and max(all_score_values[name]) > 1.0:
            kinds[name] = "metric"
        else:
            kinds[name] = "score"
    return kinds


def select_primary_score(
    score_names: list[str],
    score_values: dict[str, list[float]],
    score_kinds: dict[str, str],
    explicit: str | None,
) -> tuple[str, str]:
    """Return (primary_score_name, reason). Assumes score_names is non-empty.

    Only considers scores where kind == 'score'. Falls back to all scores
    if no quality scores exist.
    """
    if explicit and explicit in score_names:
        return explicit, "explicit --primary-score flag"

    # Filter to quality scores only
    quality_names = [n for n in score_names if score_kinds.get(n) == "score"]
    candidates = quality_names if quality_names else score_names
    fallback_note = "" if quality_names else " (no quality scores found, using all)"

    if len(candidates) == 1:
        return candidates[0], f"only score{fallback_note}"
    for candidate in PRIMARY_SCORE_PRIORITY:
        for name in candidates:
            if name.lower() == candidate:
                return name, f"name match{fallback_note}"
    means = {n: statistics.mean(score_values[n]) for n in candidates if score_values.get(n)}
    lowest = min(means, key=means.get)
    return lowest, f"lowest mean (most failure signal){fallback_note}"


def compute_categorical_distribution(values: list[str]) -> dict:
    """Compute distribution of categorical score values (no pass/fail semantics)."""
    if not values:
        return {}
    counts: dict[str, int] = {}
    for v in values:
        counts[str(v)] = counts.get(str(v), 0) + 1
    total = len(values)
    return {
        "kind":   "categorical",
        "total":  total,
        "counts": dict(sorted(counts.items(), key=lambda x: -x[1])),
    }


def compute_distribution(values: list[float], primary: bool, kind: str = "score") -> dict:
    if not values:
        return {}
    base = {
        "kind":   kind,
        "mean":   round(statistics.mean(values), 4),
        "median": round(statistics.median(values), 4),
        "min":    min(values),
        "max":    max(values),
    }
    if kind == "metric":
        # Raw counts/measurements: no pass/fail semantics
        return base
    # Quality score: compute pass/fail and grade
    pass_count = sum(1 for v in values if v >= PASS_THRESHOLD)
    fail_count = len(values) - pass_count
    pass_rate = round(pass_count / len(values) * 100)
    grade = next(g for threshold, g in GRADE_THRESHOLDS if pass_rate >= threshold)
    buckets = {"0.0-0.2": 0, "0.2-0.5": 0, "0.5-0.8": 0, "0.8-1.0": 0}
    for v in values:
        if v < 0.2:
            buckets["0.0-0.2"] += 1
        elif v < 0.5:
            buckets["0.2-0.5"] += 1
        elif v < 0.8:
            buckets["0.5-0.8"] += 1
        else:
            buckets["0.8-1.0"] += 1
    return {
        **base,
        "pass_count":     pass_count,
        "fail_count":     fail_count,
        "pass_rate":      pass_rate,
        "grade":          grade if primary else None,
        "pass_threshold": PASS_THRESHOLD,
        "buckets":        buckets,
    }


def compute_delta(before: float, after: float, delta_type: str = "absolute") -> dict:
    """Compute delta between before and after values.

    Args:
        before: baseline value
        after: new value
        delta_type: "absolute" (simple diff), "percentage_point" (for pass_rate %), "relative" (%)

    Returns: {before, after, delta, delta_str, trend}
    """
    if delta_type == "percentage_point":
        delta = after - before
        delta_str = f"{delta:+.0f}pp"
    elif delta_type == "relative" and before != 0:
        delta = (after - before) / before * 100
        delta_str = f"{delta:+.1f}%"
    else:
        delta = after - before
        delta_str = f"{delta:+.4g}"

    if delta > 0.001:
        trend = "improvement"
    elif delta < -0.001:
        trend = "regression"
    else:
        trend = "neutral"

    return {
        "before": round(before, 4) if isinstance(before, float) else before,
        "after": round(after, 4) if isinstance(after, float) else after,
        "delta": round(delta, 4) if isinstance(delta, float) else delta,
        "delta_str": delta_str,
        "trend": trend,
    }


def trace_item_changes(items1: list[dict], items2: list[dict], primary_score: str) -> dict:
    """Track which items changed status between two runs.

    Matches by item_id and checks:
    - passing status change (now_passing, now_failing)
    - primary score change (moved_up, moved_down)
    """
    # Index items by item_id
    items1_map = {it["item_id"]: it for it in items1 if it["item_id"] != "unknown"}
    items2_map = {it["item_id"]: it for it in items2 if it["item_id"] != "unknown"}

    now_passing = 0
    now_failing = 0
    moved_up = 0
    moved_down = 0

    for item_id, item2 in items2_map.items():
        if item_id not in items1_map:
            # New item in run2
            if item2.get("passing"):
                now_passing += 1
            continue

        item1 = items1_map[item_id]
        passing1 = item1.get("passing", False)
        passing2 = item2.get("passing", False)

        # Status change
        if not passing1 and passing2:
            now_passing += 1
        elif passing1 and not passing2:
            now_failing += 1

        # Score change (if scores present)
        if primary_score and primary_score in item1.get("scores", {}) and primary_score in item2.get("scores", {}):
            score1 = item1["scores"][primary_score]
            score2 = item2["scores"][primary_score]
            if score2 > score1:
                moved_up += 1
            elif score2 < score1:
                moved_down += 1

    return {
        "now_passing": now_passing,
        "now_failing": now_failing,
        "moved_up": moved_up,
        "moved_down": moved_down,
    }


def compare_failure_signals(signals1: dict, signals2: dict) -> dict:
    """Compare failure signals by dimension."""
    result = {}
    for dim in ("operation_type", "difficulty", "chain"):
        before = signals1.get(dim, {})
        after = signals2.get(dim, {})

        dim_deltas = {}
        all_keys = set(before.keys()) | set(after.keys())
        for key in sorted(all_keys):
            b = before.get(key, 0)
            a = after.get(key, 0)
            if b > 0 or a > 0:
                dim_deltas[key] = {
                    "before": b,
                    "after": a,
                    "delta": a - b,
                    "trend": "improvement" if (a - b) < 0 else ("regression" if (a - b) > 0 else "neutral"),
                }
        result[dim] = dim_deltas
    return result


def detect_anomalies(run1_data: dict, run2_data: dict, primary_score: str | None) -> list[dict]:
    """Detect regressions, improvements, and anomalies between runs."""
    anomalies = []

    # Extract pass rates
    dist1 = run1_data.get("scores", {}).get("distributions", {})
    dist2 = run2_data.get("scores", {}).get("distributions", {})

    if primary_score and primary_score in dist1 and primary_score in dist2:
        d1 = dist1[primary_score]
        d2 = dist2[primary_score]

        # Regression detection: pass_rate drop >5pp or mean drop >0.05
        if d1.get("pass_rate") is not None and d2.get("pass_rate") is not None:
            rate_delta = d2["pass_rate"] - d1["pass_rate"]
            if rate_delta <= -5:
                anomalies.append({
                    "type": "regression",
                    "description": f"Pass rate dropped {rate_delta:+.0f}pp ({d1['pass_rate']}% → {d2['pass_rate']}%)",
                })

        if d1.get("mean") is not None and d2.get("mean") is not None:
            mean_delta = d2["mean"] - d1["mean"]
            if mean_delta <= -0.05:
                anomalies.append({
                    "type": "regression",
                    "description": f"Primary score mean decreased {mean_delta:+.3f} ({d1['mean']:.3f} → {d2['mean']:.3f})",
                })
            elif mean_delta >= 0.10:
                anomalies.append({
                    "type": "improvement",
                    "description": f"Primary score mean improved {mean_delta:+.3f} ({d1['mean']:.3f} → {d2['mean']:.3f})",
                })

    # Concentration detection: single dimension >60% of failures
    failing1 = run1_data.get("failure_signals", {}).get("failing_count", 0)
    failing2 = run2_data.get("failure_signals", {}).get("failing_count", 0)

    if failing2 > failing1:
        new_failures = failing2 - failing1
        for dim in ("operation_type", "difficulty", "chain"):
            dim_changes = run2_data.get("failure_signals", {}).get(f"by_{dim}", {})
            for value, count in dim_changes.items():
                if count >= new_failures * 0.6:
                    anomalies.append({
                        "type": "concentration",
                        "description": f"New failures concentrated in {dim}={value} ({count}/{new_failures} new failures)",
                    })

    return anomalies


def analyze_run(data_dir: Path, key: str, primary_score_arg: str | None) -> dict:
    """Analyze a single run and return the analysis data structure."""
    run_dir = data_dir / key
    if not run_dir.exists():
        print(f"Error: key '{key}' not found in {data_dir}", file=sys.stderr)
        sys.exit(1)

    meta = load_json(run_dir / "meta.json")
    data = load_json(run_dir / "data.json")
    if not meta or not data:
        print(f"Error: invalid cache entry at {run_dir}", file=sys.stderr)
        sys.exit(1)
    if meta.get("type") != "dataset_run":
        print(f"Error: entry '{key}' is type '{meta.get('type')}', not dataset_run",
              file=sys.stderr)
        sys.exit(1)

    run_items = data.get("run_items", [])
    dataset_name = data.get("dataset_name") or meta.get("id", "").split("/")[0]
    run_name = data.get("run_name") or meta.get("id", "").split("/")[-1]

    items_out = []
    all_score_values: dict[str, list[float]] = {}
    all_categorical_values: dict[str, list[str]] = {}
    traces_cached = 0
    traces_missing = 0
    other_scores_skipped = 0

    for run_item in run_items:
        trace_id = run_item.get("trace_id") or run_item.get("observation_id")
        if not trace_id:
            traces_missing += 1
            items_out.append({
                "item_id": "unknown", "trace_id": None, "trace_cached": False,
                "scores": {}, "passing": False, "input_summary": "", "metadata": {},
            })
            continue

        trace_path = data_dir / trace_id / "data.json"
        trace_data_raw = load_json(trace_path)
        if not trace_data_raw:
            traces_missing += 1
            items_out.append({
                "item_id": "unknown", "trace_id": trace_id, "trace_cached": False,
                "scores": {}, "passing": False, "input_summary": "", "metadata": {},
            })
            continue

        traces_cached += 1

        # Deserialize to SDK Pydantic model
        try:
            trace = TraceWithFullDetails(**trace_data_raw.get("trace", trace_data_raw))
        except Exception:
            trace = trace_data_raw  # Fallback if deserialization fails

        # Extract scores from SDK model (or raw dict fallback)
        scores = trace.scores if isinstance(trace, TraceWithFullDetails) else (trace.get("trace", trace).get("scores", []) if isinstance(trace, dict) else [])

        numeric_scores = []
        categorical_scores = []
        for s in scores:
            dtype = s.data_type if hasattr(s, 'data_type') else s.get("data_type")
            if dtype in ("NUMERIC", "BOOLEAN"):
                numeric_scores.append(s)
            elif dtype == "CATEGORICAL":
                categorical_scores.append(s)
            else:
                other_scores_skipped += 1

        item_scores = {}
        for s in numeric_scores:
            name = s.name if hasattr(s, 'name') else s.get("name", "unknown")
            val = s.value if hasattr(s, 'value') else s.get("value")
            if val is not None:
                float_val = float(val)
                item_scores[name] = float_val
                all_score_values.setdefault(name, []).append(float_val)

        item_cat_scores = {}
        for s in categorical_scores:
            name = s.name if hasattr(s, 'name') else s.get("name", "unknown")
            val = s.string_value if hasattr(s, 'string_value') else s.get("string_value") or s.get("value")
            if val is not None:
                item_cat_scores[name] = str(val)
                all_categorical_values.setdefault(name, []).append(str(val))

        # Extract grader_result (PASS/PARTIAL/FAIL) and violations from score comments
        grader_result = None
        item_violations: list[str] = []
        for s in numeric_scores:
            comment = s.comment if hasattr(s, 'comment') else s.get("comment", "")
            if comment:
                parsed = parse_grader_result(comment)
                if parsed:
                    grader_result = parsed
                item_violations.extend(parse_violations(comment))
        # Deduplicate violations while preserving order
        seen: set[str] = set()
        item_violations = [v.strip() for v in item_violations
                           if v.strip() and not (v.strip() in seen or seen.add(v.strip()))]

        item_meta = resolve_item_metadata(numeric_scores or categorical_scores)
        items_out.append({
            "item_id":            item_meta["item_id"],
            "trace_id":           trace_id,
            "trace_cached":       True,
            "scores":             item_scores,
            "categorical_scores": item_cat_scores,
            "passing":            False,
            "grader_result":      grader_result,  # PASS / PARTIAL / FAIL / None
            "violations":         item_violations,
            "input_summary":      input_summary(trace),
            "metadata":           {k: v for k, v in item_meta.items() if k != "item_id"},
        })

    # --- Classify and select primary score ---
    score_names = sorted(all_score_values.keys())
    score_kinds = classify_scores(score_names, all_score_values)

    # Compute categorical distributions
    categorical_distributions = {
        name: compute_categorical_distribution(values)
        for name, values in all_categorical_values.items()
    }

    if not score_names:
        return {
            "meta": {
                "dataset_name": dataset_name, "run_name": run_name, "key": key,
                "fetched_at": meta.get("fetched_at", ""),
                "total_items": len(run_items), "traces_cached": traces_cached,
                "traces_missing": traces_missing,
                "other_scores_skipped": other_scores_skipped,
            },
            "scores": {
                "primary_score": None, "primary_score_reason": "no numeric scores",
                "score_names": [], "distributions": {},
                "categorical_distributions": categorical_distributions,
            },
            "items": items_out,
            "failure_signals": {
                "failing_count": 0, "by_operation_type": {},
                "by_difficulty": {}, "by_chain": {},
            },
        }

    primary_score, primary_reason = select_primary_score(
        score_names, all_score_values, score_kinds, primary_score_arg
    )

    for item in items_out:
        if item["trace_cached"] and primary_score and primary_score in item["scores"]:
            score_val = item["scores"][primary_score]
            # Use grader_result if available; otherwise fall back to numeric thresholds
            gr = item.get("grader_result")
            if gr == "PASS":
                item["passing"] = True
                item["tier"] = "pass"
            elif gr == "PARTIAL":
                item["passing"] = False  # partial counts as not fully passing
                item["tier"] = "partial"
            elif gr == "FAIL":
                item["passing"] = False
                item["tier"] = "fail"
            else:
                # Fallback: numeric tiers
                if score_val >= PARTIAL_THRESHOLD:
                    item["passing"] = True
                    item["tier"] = "pass"
                elif score_val >= PASS_THRESHOLD:
                    item["passing"] = False
                    item["tier"] = "partial"
                else:
                    item["passing"] = False
                    item["tier"] = "fail"

    distributions = {
        name: compute_distribution(
            all_score_values[name],
            primary=(name == primary_score),
            kind=score_kinds.get(name, "score"),
        )
        for name in score_names
    }

    failing_items = [it for it in items_out if not it["passing"] and it["trace_cached"]]
    partial_items = [it for it in items_out if it.get("tier") == "partial" and it["trace_cached"]]
    fail_items    = [it for it in items_out if it.get("tier") == "fail" and it["trace_cached"]]

    # Tier counts (grader_result-based when available, numeric fallback otherwise)
    tier_counts = {
        "pass":    sum(1 for it in items_out if it.get("tier") == "pass"),
        "partial": len(partial_items),
        "fail":    len(fail_items),
        "no_result": sum(1 for it in items_out if it.get("tier") is None),
    }
    has_grader_results = any(it.get("grader_result") for it in items_out)

    # Violation type distribution across all non-passing items
    all_violations: list[str] = []
    for it in failing_items:
        all_violations.extend(it.get("violations", []))
    violation_counts: dict[str, int] = {}
    for v in all_violations:
        violation_counts[v] = violation_counts.get(v, 0) + 1
    violation_distribution = dict(sorted(violation_counts.items(), key=lambda x: -x[1]))

    def group_by(field: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for it in failing_items:
            val = it["metadata"].get(field, "unknown")
            counts[val] = counts.get(val, 0) + 1
        return dict(sorted(counts.items(), key=lambda x: -x[1]))

    # Slim passing items to reduce context size
    items_slim = []
    for it in items_out:
        if it["passing"]:
            items_slim.append({k: it[k] for k in
                                ("item_id", "trace_id", "trace_cached", "scores", "passing")})
        else:
            items_slim.append(it)

    return {
        "meta": {
            "dataset_name":       dataset_name,
            "run_name":           run_name,
            "key":                key,
            "fetched_at":         meta.get("fetched_at", ""),
            "total_items":        len(run_items),
            "traces_cached":      traces_cached,
            "traces_missing":     traces_missing,
            "other_scores_skipped": other_scores_skipped,
            "has_grader_results": has_grader_results,
        },
        "scores": {
            "primary_score":              primary_score,
            "primary_score_reason":       primary_reason,
            "score_names":                score_names,
            "score_kinds":                score_kinds,
            "distributions":              distributions,
            "categorical_distributions":  categorical_distributions,
        },
        "tiers": tier_counts,
        "items": items_slim,
        "failure_signals": {
            "failing_count":         len(failing_items),
            "partial_count":         len(partial_items),
            "fail_count":            len(fail_items),
            "by_operation_type":     group_by("operation_type"),
            "by_difficulty":         group_by("difficulty"),
            "by_chain":              group_by("chain"),
            "violation_distribution": violation_distribution,
        },
    }


def _classify_command_type(name_lower: str) -> str:
    """Classify a SPAN observation name into a command_type category.

    Based on the authoritative caw command schema (caw schema, 53 commands)
    plus non-caw agent operations observed in trace data.

    Types:
      caw groups:  pact, tx, wallet, recipe, meta, util, address, pending,
                   onboard, faucet, payment, track, schema, help
      agent ops:   file_read, agent_write
      system:      exec (bash/curl/process), turn (LLM turns), TodoWrite
    """
    # --- caw command groups (from `caw schema`) ---
    if "pact" in name_lower:
        return "pact"
    if "tx" in name_lower:
        return "tx"
    if "wallet" in name_lower:
        return "wallet"
    if "recipe" in name_lower:
        return "recipe"
    if "meta" in name_lower:
        return "meta"
    if "util" in name_lower:
        return "util"
    if "address" in name_lower:
        return "address"
    if "pending" in name_lower:
        return "pending"
    if "onboard" in name_lower:
        return "onboard"
    if "faucet" in name_lower:
        return "faucet"
    if "payment" in name_lower:
        return "payment"
    if "track" in name_lower:
        return "track"
    if "schema" in name_lower:
        return "schema"
    if "help" in name_lower:
        return "help"
    if "status" in name_lower:
        return "status"
    if "version" in name_lower:
        return "version"
    if "fetch" in name_lower:
        return "fetch"

    # --- agent operations (not caw CLI) ---
    if "file_read" in name_lower:
        return "file_read"
    if "write" in name_lower or "todowrite" in name_lower:
        return "agent_write"

    # --- system / runtime (exec, bash, network, LLM turns) ---
    if any(x in name_lower for x in ("exec", "bash", "network", "process", "turn", "curl")):
        return "system"

    return "unknown"


def _determine_status(command_type: str, out: dict | str, out_str: str) -> str:
    """Determine success/error/unknown for a command based on its output.

    Rules per command_type (see DESIGN.md status table):
    - pact:   output.success field
    - util:   string scan for error/invalid
    - tx:     tx_id/hash = success; error/rejected = error
    - query types (schema/help/meta/recipe/wallet): success by default
    - unknown: always unknown
    """
    if command_type == "pact":
        if isinstance(out, dict):
            if out.get("success") is True:
                return "success"
            if out.get("success") is False or out.get("code") or out.get("error"):
                return "error"
        return "unknown"

    if command_type == "util":
        if "error" in out_str.lower() or "invalid" in out_str.lower():
            return "error"
        if isinstance(out, dict) and out.get("error"):
            return "error"
        return "success"

    if command_type == "tx":
        if isinstance(out, dict):
            if out.get("tx_id") or out.get("hash"):
                return "success"
            if out.get("error") or "rejected" in out_str.lower() or "error" in out_str.lower():
                return "error"
        return "unknown"

    if command_type in (
        "schema", "help", "meta", "recipe", "wallet",
        "address", "pending", "onboard", "faucet", "payment",
        "track", "status", "version", "fetch",
    ):
        if not out or out_str in ("{}", "null", ""):
            return "error"
        if isinstance(out, dict) and out.get("status") == "error":
            return "error"
        if "not found" in out_str.lower():
            return "error"
        return "success"

    if command_type in ("file_read", "agent_write"):
        if not out or out_str in ("{}", "null", ""):
            return "error"
        return "success"

    return "unknown"


def _classify_recipe_search(
    subcmd: str, output, item_id: str = ""
) -> tuple[str, str | None]:
    """Classify a single recipe search result.

    Lookup key is item_id (e.g. "recipe-aave-v3-supply-001usdc-v1"), which maps to
    an expected recipe slug substring via task_protocols.json.

    Returns (classification, recipe_slug_or_none):
      syntax_error    — missing --query, unknown command/flag (MISSING_REQUIRED_FLAG)
      no_results      — search succeeded but count == 0
      correct_hit     — slug returned matches expected slug for this item_id
      wrong_recipe    — slug returned does NOT match expected slug
      hit_unverified  — search hit but item_id not in task_protocols.json (unknown expected)
      other_error     — server error, help text output, or unexpected structure
    """
    # Error response from the CLI
    if isinstance(output, dict) and (output.get("error") or output.get("code")):
        code = str(output.get("code", ""))
        msg = str(output.get("message", "") or "")
        if (
            "MISSING_REQUIRED_FLAG" in code
            or "unknown command" in msg
            or "unknown flag" in msg
        ):
            return "syntax_error", None
        return "other_error", None

    # Non-dict output (e.g. CLI help text printed to stdout, shell redirect artefacts)
    if not isinstance(output, dict) or "result" not in output:
        return "other_error", None

    # Extract result count
    try:
        data = (output.get("result") or {}).get("data") or {}
        count = data.get("count") or 0
        if not count:
            return "no_results", None

        # Extract recipe slug from first result's TOML content (slug = "...").
        # Falls back to title = "..." if slug is absent.
        results = data.get("results") or []
        recipe_slug: str | None = None
        if results:
            content = str(results[0].get("content") or "")
            m = re.search(r'^slug\s*=\s*"([^"]+)"', content, re.MULTILINE)
            if not m:
                m = re.search(r'^title\s*=\s*"([^"]+)"', content, re.MULTILINE)
            if m:
                recipe_slug = m.group(1)

        # Classify correctness using item_id → expected slug mapping from task_protocols.json.
        # Items not in the mapping yield "hit_unverified" to avoid polluting precision metrics.
        if recipe_slug and item_id and item_id in TASK_EXPECTED_PROTOCOL:
            expected = TASK_EXPECTED_PROTOCOL[item_id].lower()
            if expected in recipe_slug.lower():
                return "correct_hit", recipe_slug
            return "wrong_recipe", recipe_slug

        # No mapping available — mark as unverified (hit but correctness unknown)
        return "hit_unverified", recipe_slug
    except Exception:
        return "other_error", None


def extract_command_sequence(trace_raw: dict) -> dict:
    """Extract a structured, time-ordered command sequence from a trace.

    Only includes SPAN observations (tool calls). GENERATION observations
    are excluded — the sequence represents agent actions, not LLM turns.

    Returns a CommandSequence dict:
    {
        "trace_id": str,
        "commands": [
            {
                "index": int,
                "obs_name": str,
                "command_type": str,
                "subcmd": str,
                "status": str,
                "input": dict,
                "output": dict,
                "start_time": str,
                "end_time": str,
                "duration_ms": float,
            },
            ...
        ],
        "timing": {
            "total_duration": float,
            "first_command_time": str,
            "last_command_time": str,
            "command_count": int,
        }
    }
    """
    if isinstance(trace_raw, dict):
        raw_trace = trace_raw.get("trace", trace_raw)
        obs_list = raw_trace.get("observations", [])
        trace_id = raw_trace.get("id", "")
    else:
        obs_list = getattr(trace_raw, "observations", []) or []
        trace_id = getattr(trace_raw, "id", "")

    # Sort ascending by start_time (Langfuse stores in reverse chronological order)
    def _obs_time(o):
        t = o.get("start_time") if isinstance(o, dict) else getattr(o, "start_time", None)
        return t or ""

    # Filter to SPAN only, then sort
    spans = [o for o in obs_list
             if (o.get("type") if isinstance(o, dict) else getattr(o, "type", "")) == "SPAN"]
    spans = sorted(spans, key=_obs_time)

    commands = []
    for idx, obs in enumerate(spans):
        name: str = (obs.get("name", "") if isinstance(obs, dict)
                     else getattr(obs, "name", "")) or ""
        inp = (obs.get("input", {}) if isinstance(obs, dict)
               else getattr(obs, "input", {})) or {}
        out = (obs.get("output", {}) if isinstance(obs, dict)
               else getattr(obs, "output", {})) or {}
        start_time: str = (obs.get("start_time", "") if isinstance(obs, dict)
                           else getattr(obs, "start_time", "")) or ""
        end_time: str = (obs.get("end_time", "") if isinstance(obs, dict)
                         else getattr(obs, "end_time", "")) or ""

        out_str = json.dumps(out) if isinstance(out, dict) else str(out)
        name_lower = name.lower()
        command_type = _classify_command_type(name_lower)

        # Extract subcmd from input
        subcmd = ""
        if isinstance(inp, dict):
            subcmd = inp.get("subcmd", "") or ""

        status = _determine_status(command_type, out, out_str)

        # Compute duration in ms
        duration_ms: float = 0.0
        if start_time and end_time:
            try:
                from datetime import datetime, timezone
                fmt = "%Y-%m-%dT%H:%M:%S.%f%z"
                def _parse(ts: str):
                    ts = ts.replace("+00:00", "+0000")
                    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
                        try:
                            return datetime.strptime(ts, fmt)
                        except ValueError:
                            continue
                    return None
                dt_start = _parse(start_time)
                dt_end = _parse(end_time)
                if dt_start and dt_end:
                    duration_ms = round((dt_end - dt_start).total_seconds() * 1000, 1)
            except Exception:
                pass

        commands.append({
            "index":        idx,
            "obs_name":     name,
            "command_type": command_type,
            "subcmd":       subcmd,
            "status":       status,
            "input":        inp,
            "output":       out,
            "start_time":   start_time,
            "end_time":     end_time,
            "duration_ms":  duration_ms,
        })

    # Timing summary
    first_time = commands[0]["start_time"] if commands else ""
    last_time = commands[-1]["end_time"] if commands else ""
    total_duration = sum(c["duration_ms"] for c in commands)

    return {
        "trace_id": trace_id,
        "commands": commands,
        "timing": {
            "total_duration":    round(total_duration, 1),
            "first_command_time": first_time,
            "last_command_time":  last_time,
            "command_count":     len(commands),
        },
    }


def extract_ops_metrics(trace_raw: dict, item_id: str = "") -> dict:
    """Extract operational metrics from a single trace's observations.

    Refactored to use extract_command_sequence() as the data source,
    so classification logic is shared and cannot drift.
    """
    seq = extract_command_sequence(trace_raw)
    commands = seq["commands"]

    pact_submits = 0
    pact_fails = 0
    pact_error_codes: dict[str, int] = {}
    schema_queries = 0
    schema_by_cmd: dict[str, int] = {}
    help_queries = 0
    recipe_searches = 0
    recipe_found = 0
    util_calls = 0
    util_fails = 0
    tx_calls = 0

    # --- Recipe search detail (v2.8) ---
    # item_id is passed in from the caller; it's the lookup key in task_protocols.json.
    # Legacy: also try to extract [EVAL:E2E-XXXX] tag from obs_name as fallback
    # for older eval datasets that don't pass item_id.
    _eval_tag_from_obs = ""
    if not item_id and commands:
        m = re.search(r"\[EVAL:(E2E-[A-Z0-9]+)\]", commands[0].get("obs_name", ""))
        if m:
            _eval_tag_from_obs = m.group(1)
    # Use item_id as the canonical lookup key; fall back to obs-derived tag
    _lookup_key = item_id or _eval_tag_from_obs

    recipe_search_details: list[dict] = []
    first_recipe_idx: int | None = None
    first_pact_submit_idx: int | None = None
    pact_submit_errors = 0
    # v2.9: pact error reason breakdown
    pact_error_reasons: dict[str, int] = {}
    # v2.9: pact retry tracking (first submit failed but later one succeeded)
    first_pact_submit_failed = False
    any_pact_submit_succeeded = False
    pact_submit_count_for_retry = 0

    for cmd in commands:
        ct = cmd["command_type"]
        out = cmd["output"]

        if ct == "pact":
            pact_submits += 1
            if cmd["status"] == "error":
                pact_fails += 1
                code = out.get("code", "unknown") if isinstance(out, dict) else "unknown"
                pact_error_codes[code] = pact_error_codes.get(code, 0) + 1

            # Track pact submit for recipe timing and error detection.
            if "submit" in cmd.get("subcmd", ""):
                out_str = json.dumps(out) if isinstance(out, dict) else str(out)
                if first_pact_submit_idx is None:
                    first_pact_submit_idx = cmd["index"]
                # Detect actual pact submit error (handles both dict and string output).
                # Use raw_decode() because Langfuse sometimes stores multiple JSON objects
                # concatenated in one string, making json.loads() fail with 'Extra data'.
                _out_for_check = out
                if not isinstance(out, dict):
                    try:
                        _out_for_check, _ = json.JSONDecoder().raw_decode(str(out).lstrip())
                    except Exception:
                        _out_for_check = {}
                _is_submit_error = bool(
                    _out_for_check.get("code")
                    or _out_for_check.get("error")
                    or _out_for_check.get("success") is False
                )
                if _is_submit_error:
                    pact_submit_errors += 1
                    # v2.9: classify error reason from message field
                    _err_msg = (_out_for_check.get("message", "") or "")
                    _reason = _classify_pact_error(_err_msg)
                    pact_error_reasons[_reason] = pact_error_reasons.get(_reason, 0) + 1
                    # track retry: first submit failed?
                    if pact_submit_count_for_retry == 0:
                        first_pact_submit_failed = True
                else:
                    any_pact_submit_succeeded = True
                pact_submit_count_for_retry += 1

        elif ct == "recipe":
            recipe_searches += 1
            count = 0
            if isinstance(out, dict):
                count = (out.get("result", {}) or {}).get("data", {}).get("count", 0) or 0
            if count > 0:
                recipe_found += 1

            # Detailed recipe search classification (v2.7)
            if first_recipe_idx is None:
                first_recipe_idx = cmd["index"]

            subcmd = cmd.get("subcmd", "")
            classification, recipe_name = _classify_recipe_search(subcmd, out, _lookup_key)

            # Parse --query value from subcmd
            qm = re.search(r'--query\s+["\']([^"\']+)["\']', subcmd)
            query = qm.group(1) if qm else ""
            has_keywords = "--keywords" in subcmd
            has_chain = "--chain" in subcmd  # covers --chain and --chain-id

            # v2.9: query quality scoring
            _q_lower = query.lower()
            _has_protocol = any(p in _q_lower for p in _KNOWN_PROTOCOLS)
            _has_action   = any(v in _q_lower for v in _ACTION_VERBS)
            _q_len = len(query)
            if _q_len == 0:
                _len_bucket = "empty"
            elif _q_len < 10:
                _len_bucket = "short"
            elif _q_len <= 50:
                _len_bucket = "ok"
            else:
                _len_bucket = "long"
            _q_score = int(_has_protocol) + int(_has_action) + int(_len_bucket == "ok")

            recipe_search_details.append({
                "query": query,
                "query_length": _q_len,
                "has_keywords": has_keywords,
                "has_chain": has_chain,
                "classification": classification,
                "recipe_returned": recipe_name,
                # v2.9: query quality signals
                "query_quality": {
                    "length_bucket": _len_bucket,
                    "has_protocol":  _has_protocol,
                    "has_action":    _has_action,
                    "score":         _q_score,   # 0–3: protocol + action + ok_length
                },
            })

        elif ct == "schema":
            schema_queries += 1
            cmd_text = cmd["subcmd"]
            cmd_clean = re.sub(r"^schema\s*", "", cmd_text).strip() or "(bare)"
            schema_by_cmd[cmd_clean] = schema_by_cmd.get(cmd_clean, 0) + 1

        elif ct == "help":
            help_queries += 1

        elif ct == "util":
            util_calls += 1
            if cmd["status"] == "error":
                util_fails += 1

        elif ct == "tx":
            tx_calls += 1

    # Recipe timing pattern (v2.7):
    #   P1 = recipe search before first pact submit (normal flow)
    #   P2 = no recipe search at all
    #   P3 = pact submit before first recipe search (wrong order)
    if first_recipe_idx is None:
        recipe_timing_pattern = "P2"
    elif first_pact_submit_idx is None or first_recipe_idx < first_pact_submit_idx:
        recipe_timing_pattern = "P1"
    else:
        recipe_timing_pattern = "P3"

    # Whether the first recipe search succeeded (not a syntax error)
    recipe_first_attempt_ok: bool = (
        recipe_search_details[0]["classification"] != "syntax_error"
        if recipe_search_details else True
    )

    # v2.9: session stage classification — how far did this session get?
    _has_tx_success = tx_calls > 0 and any(
        c["command_type"] == "tx" and c["status"] != "error"
        and ("call" in c["subcmd"] or "transfer" in c["subcmd"])
        for c in commands
    )
    # Use pact_submit_count_for_retry (tracks actual submit commands only),
    # NOT pact_submits (which counts all pact commands including show/list/status).
    _all_pact_failed = pact_submit_count_for_retry > 0 and pact_submit_errors >= pact_submit_count_for_retry
    if pact_submit_count_for_retry == 0:
        _session_stage = "no_pact"
    elif _all_pact_failed:
        _session_stage = "pact_failed"
    elif tx_calls == 0:
        _session_stage = "pact_only"
    elif _has_tx_success:
        _session_stage = "completed"
    else:
        _session_stage = "mid_tx"

    # v2.9: pact retry needed = first submit failed but at least one later submit succeeded
    _pact_retry_needed = first_pact_submit_failed and any_pact_submit_succeeded
    _pact_retry_count = max(0, pact_submit_count_for_retry - 1) if _pact_retry_needed else 0

    return {
        "pact_submits":    pact_submits,
        "pact_fails":      pact_fails,
        "pact_error_codes": pact_error_codes,
        "recipe_searches": recipe_searches,
        "recipe_found":    recipe_found,
        "schema_queries":  schema_queries,
        "schema_by_cmd":   dict(sorted(schema_by_cmd.items(), key=lambda x: -x[1])),
        "help_queries":    help_queries,
        "util_calls":      util_calls,
        "util_fails":      util_fails,
        "tx_calls":        tx_calls,
        # v2.7: recipe search detail
        "eval_tag":                 _lookup_key,
        "recipe_search_details":    recipe_search_details,
        "recipe_timing_pattern":    recipe_timing_pattern,
        "recipe_first_attempt_ok":  recipe_first_attempt_ok,
        "pact_submit_errors":       pact_submit_errors,
        # v2.9: new diagnostic fields
        "pact_error_reasons":       pact_error_reasons,
        "session_stage":            _session_stage,
        "pact_retry_needed":        _pact_retry_needed,
        "pact_retry_count":         _pact_retry_count,
        "first_pact_submit_failed": first_pact_submit_failed,
    }


def _aggregate_ops(data_dir: Path, run_data: dict,
                   run_key: str | None = None, no_cache: bool = False) -> dict:
    """Compute per-trace-averaged ops_metrics and pattern rates for a run.

    Wave 4: results are cached per-trace in {trace_id}/commands.json and
    per-run in {run_key}/analysis.json. Cache is keyed by SCHEMA_VERSION.
    Pass no_cache=True to force recompute and skip writing new cache files.
    """
    # --- Per-run cache: skip all trace processing if fresh ---
    if run_key and not no_cache:
        run_cache = _load_cache(data_dir / run_key / "analysis.json")
        if run_cache:
            return run_cache["ops_metrics"]

    all_ops = []
    all_patterns: list[list[dict]] = []
    # Wave 3 eval metrics: per-trace signals
    all_pact_first_submit_ok: list[bool] = []
    all_has_recipe_search: list[bool] = []
    all_tx_landed: list[bool] = []
    all_caw_cmd_counts: list[int] = []
    # v2.7: recipe search quality tracking
    all_recipe_details: list[dict] = []  # flat list of search detail dicts across all traces
    all_timing_patterns: list[str] = []  # per-trace P1/P2/P3
    all_first_attempt_ok: list[bool] = []  # per-trace first-search-ok flags
    total_pact_token_in_errors = 0
    total_pact_submit_errors = 0
    total_pact_submits_count = 0
    # v2.9: new diagnostic accumulators
    all_error_reasons: dict[str, int] = {}
    all_session_stages: list[str] = []
    all_retry_needed: list[bool] = []
    all_retry_counts: list[int] = []
    all_first_submit_failed: list[bool] = []

    for item in run_data.get("run_items", []):
        tid = item.get("trace_id")
        if not tid:
            continue

        # --- Resolve human-readable item_id from trace input ---
        # dataset_item_id in run_items is a UUID; the readable name lives in trace input.
        trace_path = data_dir / tid / "data.json"
        raw = load_json(trace_path)
        if not raw:
            continue
        trace_inp = (raw.get("trace") or {}).get("input") or {}
        if isinstance(trace_inp, dict):
            item_id = trace_inp.get("item_id") or item.get("dataset_item_id", "unknown")
        else:
            item_id = item.get("dataset_item_id", "unknown")

        # --- Per-trace cache ---
        trace_cache_path = data_dir / tid / "commands.json"
        trace_cache = None if no_cache else _load_cache(trace_cache_path)

        if trace_cache:
            ops = trace_cache["ops"]
            cmds = trace_cache["commands"]
        else:
            ops = extract_ops_metrics(raw, item_id=item_id)
            seq = extract_command_sequence(raw)
            cmds = seq["commands"]
            if not no_cache:
                _save_cache(trace_cache_path, {
                    "schema_version": SCHEMA_VERSION,
                    "trace_id": tid,
                    "item_id": item_id,
                    "commands": _slim_commands(cmds),
                    "ops": ops,
                    "timing": seq.get("timing", {}),
                })

        all_ops.append(ops)
        all_patterns.append(detect_patterns(cmds))

        # --- Wave 3: per-trace eval signals ---
        # A: pact first submit success
        first_submit = next(
            (c for c in cmds
             if c["command_type"] == "pact" and "submit" in c["subcmd"]),
            None,
        )
        if first_submit is not None:
            all_pact_first_submit_ok.append(first_submit["status"] == "success")

        # B: recipe search coverage
        all_has_recipe_search.append(
            any(c["command_type"] == "recipe" for c in cmds)
        )

        # C: tx landing rate (last tx.call/transfer status)
        tx_cmds = [c for c in cmds
                   if c["command_type"] == "tx"
                   and ("call" in c["subcmd"] or "transfer" in c["subcmd"])]
        if tx_cmds:
            all_tx_landed.append(tx_cmds[-1]["status"] != "error")
        else:
            all_tx_landed.append(False)

        # D: total caw commands (exclude system + file_read)
        caw_count = sum(
            1 for c in cmds
            if c["command_type"] not in ("system", "file_read")
        )
        all_caw_cmd_counts.append(caw_count)

        # --- v2.7: recipe search quality signals ---
        all_recipe_details.extend(ops.get("recipe_search_details", []))
        all_timing_patterns.append(ops.get("recipe_timing_pattern", "P2"))
        # Only record first_attempt_ok for traces that actually searched
        if ops.get("recipe_searches", 0) > 0:
            all_first_attempt_ok.append(ops.get("recipe_first_attempt_ok", True))
        total_pact_submit_errors += ops.get("pact_submit_errors", 0)
        total_pact_submits_count += ops.get("pact_submits", 0)
        # v2.9: new diagnostic accumulators
        for reason, cnt in ops.get("pact_error_reasons", {}).items():
            all_error_reasons[reason] = all_error_reasons.get(reason, 0) + cnt
        all_session_stages.append(ops.get("session_stage", "no_pact"))
        all_retry_needed.append(ops.get("pact_retry_needed", False))
        all_first_submit_failed.append(ops.get("first_pact_submit_failed", False))
        if ops.get("pact_retry_needed", False):
            all_retry_counts.append(ops.get("pact_retry_count", 0))

    n = len(all_ops) or 1

    def avg(field: str) -> float:
        return round(sum(o[field] for o in all_ops) / n, 2)

    # Aggregate dicts
    error_codes: dict[str, int] = {}
    schema_top: dict[str, int] = {}
    for o in all_ops:
        for k, v in o["pact_error_codes"].items():
            error_codes[k] = error_codes.get(k, 0) + v
        for k, v in o["schema_by_cmd"].items():
            schema_top[k] = schema_top.get(k, 0) + v

    # --- v2.7: recipe search quality aggregates ---
    total_searches   = len(all_recipe_details)
    syntax_errors    = [d for d in all_recipe_details if d["classification"] == "syntax_error"]
    correct_hits     = [d for d in all_recipe_details if d["classification"] == "correct_hit"]
    wrong_recipes    = [d for d in all_recipe_details if d["classification"] == "wrong_recipe"]
    hit_unverified   = [d for d in all_recipe_details if d["classification"] == "hit_unverified"]
    has_keywords     = [d for d in all_recipe_details if d["has_keywords"]]
    # library_precision uses only searches where correctness could be determined
    classified_hits  = len(correct_hits) + len(wrong_recipes)

    # Avg query length (non-empty queries only — syntax errors have empty queries)
    hit_queries = [d["query_length"] for d in all_recipe_details if d["query_length"] > 0]

    # Timing pattern rates
    n_traces = len(all_timing_patterns) or 1

    # total_pact_submit_errors is already accumulated above (handles string-output pact responses)

    result = {
        "pact_submits_per_trace":   avg("pact_submits"),
        "pact_fails_per_trace":     avg("pact_fails"),
        "pact_first_try_rate":      round(
            sum(1 for o in all_ops if o["pact_submits"] > 0 and o["pact_fails"] == 0)
            / max(sum(1 for o in all_ops if o["pact_submits"] > 0), 1), 2),
        "pact_error_codes":         dict(sorted(error_codes.items(), key=lambda x: -x[1])),
        "recipe_searches_per_trace": avg("recipe_searches"),
        "recipe_found_rate":        round(
            sum(o["recipe_found"] for o in all_ops)
            / max(sum(o["recipe_searches"] for o in all_ops), 1), 2),
        "schema_queries_per_trace": avg("schema_queries"),
        "schema_top_cmds":          dict(sorted(schema_top.items(), key=lambda x: -x[1])[:10]),
        "help_queries_per_trace":   avg("help_queries"),
        "util_calls_per_trace":     avg("util_calls"),
        "util_fails_per_trace":     avg("util_fails"),
        "util_fail_rate":           round(
            sum(o["util_fails"] for o in all_ops)
            / max(sum(o["util_calls"] for o in all_ops), 1), 2),
        "tx_calls_per_trace":       avg("tx_calls"),
        "patterns":                 _aggregate_patterns(all_patterns),
        # Wave 3: eval comparison metrics
        "pact_first_submit_success_rate": round(
            sum(all_pact_first_submit_ok) / max(len(all_pact_first_submit_ok), 1), 2),
        "recipe_search_coverage":   round(
            sum(all_has_recipe_search) / max(len(all_has_recipe_search), 1), 2),
        "tx_landing_rate":          round(
            sum(all_tx_landed) / max(len(all_tx_landed), 1), 2),
        "caw_commands_per_trace":   round(
            sum(all_caw_cmd_counts) / max(len(all_caw_cmd_counts), 1), 1),
        # v2.7: recipe search quality
        "recipe_search_quality": {
            "total_searches":              total_searches,
            "syntax_error_count":          len(syntax_errors),
            "syntax_error_rate":           round(len(syntax_errors) / max(total_searches, 1), 3),
            "correct_hit_count":           len(correct_hits),
            "wrong_recipe_count":          len(wrong_recipes),
            "hit_unverified_count":        len(hit_unverified),
            # library_precision = correct / (correct + wrong), excludes unverified
            "library_precision":           round(
                len(correct_hits) / max(classified_hits, 1), 3),
            "classified_hits":             classified_hits,
            "first_attempt_success_rate":  round(
                sum(all_first_attempt_ok) / max(len(all_first_attempt_ok), 1), 3),
            "keywords_usage_rate":         round(
                len(has_keywords) / max(total_searches, 1), 3),
            "avg_query_length":            round(
                sum(hit_queries) / max(len(hit_queries), 1), 1),
            # v2.9: query quality aggregates
            "avg_query_quality_score":     round(
                sum(d.get("query_quality", {}).get("score", 0)
                    for d in all_recipe_details)
                / max(total_searches, 1), 2),
            "high_quality_rate":           round(
                sum(1 for d in all_recipe_details
                    if d.get("query_quality", {}).get("score", 0) >= 2)
                / max(total_searches, 1), 3),
        },
        "recipe_timing": {
            "P1_rate": round(
                sum(1 for p in all_timing_patterns if p == "P1") / n_traces, 3),
            "P2_rate": round(
                sum(1 for p in all_timing_patterns if p == "P2") / n_traces, 3),
            "P3_rate": round(
                sum(1 for p in all_timing_patterns if p == "P3") / n_traces, 3),
            "counts":  {
                "P1": sum(1 for p in all_timing_patterns if p == "P1"),
                "P2": sum(1 for p in all_timing_patterns if p == "P2"),
                "P3": sum(1 for p in all_timing_patterns if p == "P3"),
            },
        },
        # v2.9: new diagnostic fields
        "pact_error_breakdown": {
            k: all_error_reasons.get(k, 0)
            for k in ("missing_flag", "invalid_flag", "json_format",
                      "token_in", "balance", "policy_denied", "other")
        },
        "session_stage_distribution": {
            stage: sum(1 for s in all_session_stages if s == stage)
            for stage in ("completed", "mid_tx", "pact_only", "pact_failed", "no_pact")
        },
        "pact_retry_stats": {
            "first_submit_failed_count": sum(1 for f in all_first_submit_failed if f),
            "needed_retry_count":  sum(1 for r in all_retry_needed if r),
            # retry_success_rate = traces where first failed BUT eventually succeeded
            #                    / traces where first failed (regardless of outcome)
            "retry_success_rate":  round(
                sum(1 for r in all_retry_needed if r)
                / max(sum(1 for f in all_first_submit_failed if f), 1), 2),
            "avg_retries_needed":  round(
                sum(all_retry_counts) / max(len(all_retry_counts), 1), 1),
        },
    }

    # --- Per-run cache: save aggregated result ---
    if run_key and not no_cache:
        from datetime import datetime, timezone
        _save_cache(data_dir / run_key / "analysis.json", {
            "schema_version": SCHEMA_VERSION,
            "run_key": run_key,
            "analyzed_at": datetime.now(timezone.utc).isoformat(),
            "ops_metrics": result,
        })

    return result


def _detect_help_schema_copresence(commands: list[dict]) -> dict:
    """Pattern: both help and schema queries appear in the same trace.

    Captures co-presence, order (which came first), and minimum distance
    between any help and schema pair.
    """
    help_indices = [c["index"] for c in commands if c["command_type"] == "help"]
    schema_indices = [c["index"] for c in commands if c["command_type"] == "schema"]

    if not help_indices or not schema_indices:
        return {
            "name": "help_schema",
            "present": False,
            "description": "No co-presence of help and schema queries",
            "metadata": {"help_indices": help_indices, "schema_indices": schema_indices},
        }

    # Minimum distance across all help-schema pairs
    min_distance = min(abs(h - s) for h in help_indices for s in schema_indices)
    first_help = min(help_indices)
    first_schema = min(schema_indices)
    order = "help_first" if first_help < first_schema else "schema_first"

    return {
        "name": "help_schema",
        "present": True,
        "description": f"Both help and schema queried ({order}, min distance {min_distance})",
        "metadata": {
            "help_indices":   help_indices,
            "schema_indices": schema_indices,
            "min_distance":   min_distance,
            "order":          order,
        },
    }


def _detect_error_then_help(commands: list[dict], window: int = 3) -> dict:
    """Pattern: a help or schema query appears within `window` steps after an error.

    This is temporal co-occurrence, NOT causal inference.
    """
    occurrences = []
    for i, cmd in enumerate(commands):
        if cmd["status"] != "error":
            continue
        # Look ahead within window
        for j in range(i + 1, min(i + window + 1, len(commands))):
            next_cmd = commands[j]
            if next_cmd["command_type"] in ("help", "schema"):
                occurrences.append({
                    "error_at":    cmd["index"],
                    "error_cmd":   cmd["obs_name"],
                    "query_at":    next_cmd["index"],
                    "query_type":  next_cmd["command_type"],
                    "distance":    j - i,
                })
                break  # Only record first help/schema after each error

    present = len(occurrences) > 0
    return {
        "name": "error_then_help",
        "present": present,
        "description": (
            f"Error followed by help/schema within {window} steps ({len(occurrences)} occurrence(s))"
            if present else "No error-then-help/schema pattern"
        ),
        "metadata": {"window": window, "occurrences": occurrences},
    }


def _detect_repeated_commands(commands: list[dict], min_count: int = 2) -> dict:
    """Pattern: same command (by obs_name) called multiple times.

    Distinguishes two cases:
    - args_changed=False: same subcmd repeated — true redundant repeat or error retry
    - args_changed=True:  different subcmds — normal multi-step workflow (not flagged)

    Also records whether there was an error between calls (helps distinguish
    error retry from unexplained repeat).
    """
    from collections import defaultdict
    groups: dict[str, list[dict]] = defaultdict(list)
    for cmd in commands:
        groups[cmd["obs_name"]].append(cmd)

    repeated = []
    for obs_name, cmds in groups.items():
        if len(cmds) < min_count:
            continue
        subcmds = [c["subcmd"] for c in cmds]
        args_changed = len(set(subcmds)) > 1

        # Check if any command between first and last call was an error
        first_idx = cmds[0]["index"]
        last_idx = cmds[-1]["index"]
        has_error_between = any(
            c["status"] == "error"
            for c in commands
            if first_idx <= c["index"] <= last_idx
        )

        repeated.append({
            "obs_name":         obs_name,
            "command_type":     cmds[0]["command_type"],
            "indices":          [c["index"] for c in cmds],
            "count":            len(cmds),
            "args_changed":     args_changed,
            "has_error_between": has_error_between,
        })

    repeated.sort(key=lambda x: -x["count"])
    same_args = [r for r in repeated if not r["args_changed"]]
    present = len(same_args) > 0  # only flag if same-args repeats exist
    return {
        "name": "repeated_commands",
        "present": present,
        "description": (
            f"{len(same_args)} same-args repeated group(s) "
            f"({len([r for r in same_args if r['has_error_between']])} with errors between)"
            if present else "No same-args repeated commands"
        ),
        "metadata": {
            "min_count":       min_count,
            "same_args_count": len(same_args),
            "diff_args_count": len(repeated) - len(same_args),
            "groups":          repeated,
        },
    }


def _detect_halt_points(commands: list[dict], min_repeats: int = 3) -> dict:
    """Pattern: same obs_name + same subcmd repeated ≥ min_repeats times consecutively,
    AND all occurrences are errors.

    Two conditions must both hold:
    1. Same command repeated ≥ min_repeats times in a row
    2. All of those calls failed (status == "error")

    If the sequence ends in success, it's a retry, not a halt.

    Excluded types: 'system' (exec/bash/turn) and 'file_read' (empty subcmd,
    different files would always look the same).
    """
    EXCLUDED = {"system", "file_read"}
    active = [c for c in commands if c["command_type"] not in EXCLUDED]

    loops = []
    i = 0
    while i < len(active):
        j = i + 1
        while (j < len(active)
               and active[j]["obs_name"] == active[i]["obs_name"]
               and active[j]["subcmd"] == active[i]["subcmd"]):
            j += 1
        run_len = j - i
        if run_len >= min_repeats:
            run = active[i:j]
            all_failed = all(c["status"] == "error" for c in run)
            if all_failed:
                loops.append({
                    "obs_name":     active[i]["obs_name"],
                    "subcmd":       active[i]["subcmd"][:80],
                    "start_index":  active[i]["index"],
                    "repeat_count": run_len,
                    "all_failed":   True,
                })
        i = j

    present = len(loops) > 0
    return {
        "name": "halt_point",
        "present": present,
        "description": (
            f"{len(loops)} stuck loop(s) detected"
            if present else "No stuck loops detected"
        ),
        "metadata": {"min_repeats": min_repeats, "loops": loops},
    }


def detect_patterns(commands: list[dict]) -> list[dict]:
    """Run all pattern detectors on a command sequence.

    Returns a list of PatternResult dicts, one per pattern type.
    """
    return [
        _detect_help_schema_copresence(commands),
        _detect_error_then_help(commands),
        _detect_repeated_commands(commands),
        _detect_halt_points(commands),
    ]


def _aggregate_patterns(all_patterns: list[list[dict]]) -> dict:
    """Aggregate per-trace pattern results into run-level rates.

    all_patterns: list of detect_patterns() outputs, one per trace.
    Returns dict with:
    - help_schema: rate of traces with both help and schema queries
    - error_then_help: rate of traces where help/schema follows an error
    - repeated_same_args: rate of traces with same-args repeated commands (args_changed=False)
    - halt_point: rate of traces with all-failed consecutive repeats
    """
    n = len(all_patterns) or 1

    def _rate(name: str) -> float:
        count = sum(
            1 for trace_patterns in all_patterns
            for p in trace_patterns
            if p["name"] == name and p["present"]
        )
        return round(count / n, 2)

    return {
        "help_schema":        _rate("help_schema"),
        "error_then_help":    _rate("error_then_help"),
        "repeated_same_args": _rate("repeated_commands"),  # present=True only for same-args
        "halt_point":         _rate("halt_point"),
    }


def cmd_extract_commands(data_dir: Path, key: str) -> None:
    """Extract command sequences for all traces in a dataset run.

    Output JSON:
    {
        "run": "<key>",
        "total_traces": N,
        "traces": [
            {
                "trace_id": "...",
                "item_id": "...",
                "commands": [...],
                "timing": {...}
            },
            ...
        ]
    }
    """
    run_dir = data_dir / key
    if not run_dir.exists():
        print(f"Error: key '{key}' not found in {data_dir}", file=sys.stderr)
        sys.exit(1)

    data = load_json(run_dir / "data.json")
    if not data:
        print(f"Error: cannot read data.json for '{key}'", file=sys.stderr)
        sys.exit(1)

    run_items = data.get("run_items", [])
    traces_out = []

    for item in run_items:
        trace_id = item.get("trace_id")
        item_id = item.get("dataset_item_id", "unknown")
        if not trace_id:
            continue
        trace_path = data_dir / trace_id / "data.json"
        raw = load_json(trace_path)
        if not raw:
            continue
        seq = extract_command_sequence(raw)
        traces_out.append({
            "trace_id": trace_id,
            "item_id":  item_id,
            "commands": seq["commands"],
            "timing":   seq["timing"],
        })

    print(json.dumps({
        "run":          key,
        "total_traces": len(traces_out),
        "traces":       traces_out,
    }, indent=2, ensure_ascii=False))


def cmd_batch(data_dir: Path, keys: list[str], primary_score_arg: str | None,
              include_ops: bool, no_cache: bool = False) -> None:
    """Analyze multiple runs and output a JSON array for side-by-side comparison."""
    results = []
    for key in keys:
        run_dir = data_dir / key
        if not run_dir.exists():
            print(f"Warning: key '{key}' not found, skipping", file=sys.stderr)
            continue
        try:
            data = analyze_run(data_dir, key, primary_score_arg)
            if include_ops:
                run_data = load_json(data_dir / key / "data.json") or {}
                data["ops_metrics"] = _aggregate_ops(
                    data_dir, run_data, run_key=key, no_cache=no_cache)
            results.append(data)
        except SystemExit:
            pass

    print(json.dumps(results, indent=2, ensure_ascii=False))


def cmd_analyze(data_dir: Path, key: str, primary_score_arg: str | None) -> None:
    """Analyze a single run and print JSON result."""
    result = analyze_run(data_dir, key, primary_score_arg)
    print(json.dumps(result, indent=2, ensure_ascii=False))


def _compute_ops_delta(base: dict, compare: dict) -> dict:
    """Compute deterministic deltas between two ops_metrics blocks.

    Only deltas for recipe quality and pact health — the metrics where
    directional change is actionable. Raw counts are included for context.
    """
    def d(path: list[str], base_d=base, cmp_d=compare) -> dict | None:
        """Extract a scalar from nested dict and compute delta."""
        b, c = base_d, cmp_d
        for k in path:
            b = (b or {}).get(k)
            c = (c or {}).get(k)
        if b is None or c is None:
            return None
        try:
            delta = round(float(c) - float(b), 4)
            return {"base": b, "compare": c, "delta": delta,
                    "trend": "improvement" if delta > 0.001 else ("regression" if delta < -0.001 else "neutral")}
        except (TypeError, ValueError):
            return None

    result: dict = {}

    # Recipe search quality
    rsq: dict = {}
    for field, positive_is_good in [
        ("library_precision", True),
        ("syntax_error_rate", False),
        ("first_attempt_success_rate", True),
        ("keywords_usage_rate", True),
        ("avg_query_length", None),
        ("total_searches", None),
        ("syntax_error_count", None),
        ("correct_hit_count", None),
        ("wrong_recipe_count", False),
    ]:
        v = d(["recipe_search_quality", field])
        if v is not None:
            if positive_is_good is not None and v["delta"] != 0:
                # Invert trend for metrics where lower is better
                if not positive_is_good:
                    v["trend"] = "improvement" if v["delta"] < -0.001 else ("regression" if v["delta"] > 0.001 else "neutral")
            rsq[field] = v
    if rsq:
        result["recipe_search_quality"] = rsq

    # Recipe timing
    rt: dict = {}
    for field in ["P1_rate", "P2_rate", "P3_rate"]:
        v = d(["recipe_timing", field])
        if v is not None:
            rt[field] = v
    if rt:
        result["recipe_timing"] = rt

    # Pact health (pact_submit_errors delta)
    ph: dict = {}
    v = d(["pact_health", "pact_submit_errors"])
    if v is not None and v["delta"] != 0:
        v["trend"] = "improvement" if v["delta"] < -0.001 else ("regression" if v["delta"] > 0.001 else "neutral")
        ph["pact_submit_errors"] = v
    if ph:
        result["pact_health"] = ph

    # Core ops rates
    for field, positive_is_good in [
        ("pact_first_try_rate", True),
        ("pact_first_submit_success_rate", True),
        ("recipe_search_coverage", True),
        ("tx_landing_rate", True),
    ]:
        v = d([field])
        if v is not None:
            if positive_is_good is not None and v["delta"] != 0:
                if not positive_is_good:
                    v["trend"] = "improvement" if v["delta"] < -0.001 else ("regression" if v["delta"] > 0.001 else "neutral")
            result[field] = v

    return result


def cmd_compare(data_dir: Path, key1: str, key2: str, primary_score_arg: str | None,
                include_ops: bool = False, no_cache: bool = False) -> None:
    """Compare two runs and print JSON result with comparison section."""
    # Load both runs
    run1 = analyze_run(data_dir, key1, primary_score_arg)
    run2 = analyze_run(data_dir, key2, primary_score_arg)

    primary_score = primary_score_arg or run1.get("scores", {}).get("primary_score")

    # Compute comparisons
    comparison = {
        "base_run": key1,
        "compare_run": key2,
        "summary": {},
        "score_deltas": {},
        "failure_dim_changes": {},
        "anomalies": [],
    }

    # Summary metrics
    dist1 = run1.get("scores", {}).get("distributions", {})
    dist2 = run2.get("scores", {}).get("distributions", {})

    # Pass rate and primary score delta
    if primary_score and primary_score in dist1 and primary_score in dist2:
        d1 = dist1[primary_score]
        d2 = dist2[primary_score]

        if d1.get("pass_rate") is not None and d2.get("pass_rate") is not None:
            comparison["summary"]["pass_rate_delta"] = compute_delta(
                d1["pass_rate"], d2["pass_rate"], "percentage_point"
            )

        if d1.get("mean") is not None and d2.get("mean") is not None:
            comparison["summary"]["primary_score_delta"] = compute_delta(
                d1["mean"], d2["mean"], "absolute"
            )

    # Total items and item changes
    comparison["summary"]["total_items"] = {
        "run1": run1.get("meta", {}).get("total_items", 0),
        "run2": run2.get("meta", {}).get("total_items", 0),
    }
    comparison["summary"]["items_changed"] = trace_item_changes(
        run1.get("items", []), run2.get("items", []), primary_score or ""
    )

    # Score distributions delta
    for score_name in sorted(set(run1.get("scores", {}).get("score_names", []) + run2.get("scores", {}).get("score_names", []))):
        d1 = dist1.get(score_name, {})
        d2 = dist2.get(score_name, {})

        if not d1 or not d2:
            continue

        kind = run2.get("scores", {}).get("score_kinds", {}).get(score_name, "score")
        delta_info = {
            "before": {
                "mean": d1.get("mean"),
                "median": d1.get("median"),
                "min": d1.get("min"),
                "max": d1.get("max"),
            },
            "after": {
                "mean": d2.get("mean"),
                "median": d2.get("median"),
                "min": d2.get("min"),
                "max": d2.get("max"),
            },
        }

        # Add quality score metrics if present
        if kind == "score":
            delta_info["before"]["pass_rate"] = d1.get("pass_rate")
            delta_info["before"]["grade"] = d1.get("grade")
            delta_info["after"]["pass_rate"] = d2.get("pass_rate")
            delta_info["after"]["grade"] = d2.get("grade")

        # Compute deltas
        if d1.get("mean") is not None and d2.get("mean") is not None:
            delta_info["delta"] = {
                "mean_delta": round(d2["mean"] - d1["mean"], 4),
                "median_delta": round(d2["median"] - d1["median"], 4) if d1.get("median") and d2.get("median") else None,
            }
            if kind == "score" and d1.get("pass_rate") is not None and d2.get("pass_rate") is not None:
                delta_info["delta"]["pass_rate_pp_delta"] = d2["pass_rate"] - d1["pass_rate"]

            # Trend
            mean_delta = d2["mean"] - d1["mean"]
            if mean_delta > 0.001:
                delta_info["trend"] = "improvement"
            elif mean_delta < -0.001:
                delta_info["trend"] = "regression"
            else:
                delta_info["trend"] = "neutral"

        comparison["score_deltas"][score_name] = delta_info

    # Failure signal changes
    comparison["failure_dim_changes"] = compare_failure_signals(
        run1.get("failure_signals", {}),
        run2.get("failure_signals", {}),
    )

    # Anomalies
    comparison["anomalies"] = detect_anomalies(run1, run2, primary_score)

    # Append comparison to run2 output
    run2["comparison"] = comparison

    # Optionally append ops metrics for both runs
    if include_ops:
        run1_data = load_json(data_dir / key1 / "data.json") or {}
        run2_data = load_json(data_dir / key2 / "data.json") or {}
        base_ops = _aggregate_ops(data_dir, run1_data, run_key=key1, no_cache=no_cache)
        cmp_ops = _aggregate_ops(data_dir, run2_data, run_key=key2, no_cache=no_cache)
        run2["ops_metrics"] = cmp_ops
        run2["comparison"]["base_ops_metrics"] = base_ops
        run2["comparison"]["ops_delta"] = _compute_ops_delta(base_ops, cmp_ops)

    print(json.dumps(run2, indent=2, ensure_ascii=False))


def cmd_from_scores(dataset_name: str, run_name: str, primary_score_arg: str | None) -> None:
    """Analyze a run using scores JSON piped from stdin (MCP path).

    Stdin format: JSON array of score objects, each with:
      {
        "trace_id": str,
        "name": str,          # score name, e.g. "CAW-assistant-grader"
        "value": float,
        "comment": str | null,
        "item_id": str | null  # optional dataset item ID
      }

    Optionally, the first line of stdin may be a JSON object with metadata:
      {"__meta__": true, "dataset": str, "run": str, "items": [{"trace_id": str, "item_id": str}]}
    followed by the scores array on the next line.
    """
    raw = sys.stdin.read().strip()
    if not raw:
        print("Error: no data on stdin", file=sys.stderr)
        sys.exit(1)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"Error: invalid JSON on stdin: {e}", file=sys.stderr)
        sys.exit(1)

    # Support both bare array and {"scores": [...]} envelope
    if isinstance(data, dict) and "scores" in data:
        scores_raw = data["scores"]
        item_map: dict[str, str] = data.get("item_map", {})  # trace_id → item_id
    elif isinstance(data, list):
        scores_raw = data
        item_map = {}
    else:
        print("Error: stdin must be a JSON array or {\"scores\": [...]} object", file=sys.stderr)
        sys.exit(1)

    # Group scores by trace_id, keep only numeric scores
    trace_scores: dict[str, list[dict]] = {}
    for s in scores_raw:
        tid = s.get("trace_id")
        if not tid:
            continue
        val = s.get("value")
        if val is None:
            continue
        try:
            float(val)
        except (TypeError, ValueError):
            continue
        trace_scores.setdefault(tid, []).append(s)

    all_score_values: dict[str, list[float]] = {}
    all_categorical_values: dict[str, list[str]] = {}
    items_out: list[dict] = []

    for trace_id, s_list in trace_scores.items():
        item_id = item_map.get(trace_id, "unknown")
        item_scores: dict[str, float] = {}
        grader_result = None
        item_violations: list[str] = []

        for s in s_list:
            name = s.get("name", "unknown")
            val = float(s["value"])
            item_scores[name] = val
            all_score_values.setdefault(name, []).append(val)

            comment = s.get("comment") or ""
            if comment:
                parsed = parse_grader_result(comment)
                if parsed:
                    grader_result = parsed
                item_violations.extend(parse_violations(comment))

        # Deduplicate violations
        seen: set[str] = set()
        item_violations = [v.strip() for v in item_violations
                           if v.strip() and not (v.strip() in seen or seen.add(v.strip()))]

        # item_id from override map or score metadata
        for s in s_list:
            meta = s.get("metadata") or {}
            if isinstance(meta, dict) and meta.get("item_id"):
                item_id = meta["item_id"]
                break

        items_out.append({
            "item_id":       item_id,
            "trace_id":      trace_id,
            "trace_cached":  True,
            "scores":        item_scores,
            "grader_result": grader_result,
            "violations":    item_violations,
            "passing":       False,
            "tier":          None,
            "input_summary": "",
            "metadata":      {},
        })

    # Classify and compute
    score_names = sorted(all_score_values.keys())
    score_kinds = classify_scores(score_names, all_score_values)

    if not score_names:
        print(json.dumps({
            "meta": {
                "dataset_name": dataset_name, "run_name": run_name,
                "total_items": len(items_out), "traces_cached": len(items_out),
                "traces_missing": 0, "other_scores_skipped": 0,
                "has_grader_results": False, "source": "mcp",
            },
            "scores": {"primary_score": None, "primary_score_reason": "no numeric scores",
                       "score_names": [], "distributions": {}, "categorical_distributions": {}},
            "tiers": {"pass": 0, "partial": 0, "fail": 0, "no_result": len(items_out)},
            "items": items_out,
            "failure_signals": {"failing_count": 0, "partial_count": 0, "fail_count": 0,
                                "by_operation_type": {}, "by_difficulty": {}, "by_chain": {},
                                "violation_distribution": {}},
        }, indent=2, ensure_ascii=False))
        return

    primary_score, primary_reason = select_primary_score(
        score_names, all_score_values, score_kinds, primary_score_arg
    )

    has_grader_results = any(it.get("grader_result") for it in items_out)

    for item in items_out:
        if primary_score not in item["scores"]:
            item["tier"] = None
            continue
        score_val = item["scores"][primary_score]
        gr = item.get("grader_result")
        if gr == "PASS":
            item["passing"] = True
            item["tier"] = "pass"
        elif gr == "PARTIAL":
            item["passing"] = False
            item["tier"] = "partial"
        elif gr == "FAIL":
            item["passing"] = False
            item["tier"] = "fail"
        else:
            if score_val >= PARTIAL_THRESHOLD:
                item["passing"] = True
                item["tier"] = "pass"
            elif score_val >= PASS_THRESHOLD:
                item["passing"] = False
                item["tier"] = "partial"
            else:
                item["passing"] = False
                item["tier"] = "fail"

    distributions = {
        name: compute_distribution(
            all_score_values[name],
            primary=(name == primary_score),
            kind=score_kinds.get(name, "score"),
        )
        for name in score_names
    }

    failing_items = [it for it in items_out if not it["passing"]]
    partial_items = [it for it in items_out if it.get("tier") == "partial"]
    fail_items    = [it for it in items_out if it.get("tier") == "fail"]

    tier_counts = {
        "pass":    sum(1 for it in items_out if it.get("tier") == "pass"),
        "partial": len(partial_items),
        "fail":    len(fail_items),
        "no_result": sum(1 for it in items_out if it.get("tier") is None),
    }

    all_violations: list[str] = []
    for it in failing_items:
        all_violations.extend(it.get("violations", []))
    violation_counts: dict[str, int] = {}
    for v in all_violations:
        violation_counts[v] = violation_counts.get(v, 0) + 1
    violation_distribution = dict(sorted(violation_counts.items(), key=lambda x: -x[1]))

    print(json.dumps({
        "meta": {
            "dataset_name": dataset_name,
            "run_name": run_name,
            "total_items": len(items_out),
            "traces_cached": len(items_out),
            "traces_missing": 0,
            "other_scores_skipped": 0,
            "has_grader_results": has_grader_results,
            "source": "mcp",
        },
        "scores": {
            "primary_score": primary_score,
            "primary_score_reason": primary_reason,
            "score_names": score_names,
            "score_kinds": score_kinds,
            "distributions": distributions,
            "categorical_distributions": {},
        },
        "tiers": tier_counts,
        "items": items_out,
        "failure_signals": {
            "failing_count":          len(failing_items),
            "partial_count":          len(partial_items),
            "fail_count":             len(fail_items),
            "by_operation_type":      {},
            "by_difficulty":          {},
            "by_chain":               {},
            "violation_distribution": violation_distribution,
        },
    }, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="Langfuse eval run preprocessor")
    parser.add_argument("--data-dir",
                        help="Path to langfuse-viewer script/data/ directory (required for --list/--key/--compare)")
    parser.add_argument("--list", action="store_true",
                        help="List all cached dataset_run entries and exit")
    parser.add_argument("--key",
                        help="Filesystem key of the dataset_run entry to analyze")
    parser.add_argument("--compare", nargs=2, metavar=("KEY1", "KEY2"),
                        help="Compare two runs (KEY1 is baseline, KEY2 is compare)")
    parser.add_argument("--from-scores", action="store_true",
                        help="MCP path: read scores JSON from stdin, skip local files")
    parser.add_argument("--dataset", default="unknown",
                        help="Dataset name (used with --from-scores)")
    parser.add_argument("--run", default="unknown",
                        help="Run name (used with --from-scores)")
    parser.add_argument("--primary-score",
                        help="Score name to use as primary pass/fail signal")
    parser.add_argument("--batch", nargs="+", metavar="KEY",
                        help="Analyze multiple runs; output JSON array for comparison")
    parser.add_argument("--ops", action="store_true",
                        help="Append ops_metrics (pact/schema/util/recipe counts) to output")
    parser.add_argument("--extract-commands", metavar="KEY",
                        help="Extract time-ordered command sequences for all traces in a run")
    parser.add_argument("--no-cache", action="store_true",
                        help="Ignore existing cache files and recompute from raw traces (does not write new cache)")
    args = parser.parse_args()

    if args.from_scores:
        cmd_from_scores(args.dataset, args.run, args.primary_score)
        return

    if not args.data_dir:
        parser.error("--data-dir is required unless --from-scores is used")

    data_dir = Path(args.data_dir).expanduser().resolve()

    if args.list:
        cmd_list(data_dir)
    elif args.extract_commands:
        cmd_extract_commands(data_dir, args.extract_commands)
    elif args.batch:
        cmd_batch(data_dir, args.batch, args.primary_score,
                  include_ops=args.ops, no_cache=args.no_cache)
    elif args.compare:
        cmd_compare(data_dir, args.compare[0], args.compare[1], args.primary_score,
                    include_ops=args.ops, no_cache=args.no_cache)
    elif args.key:
        if args.ops:
            data = analyze_run(data_dir, args.key, args.primary_score)
            run_data = load_json(data_dir / args.key / "data.json") or {}
            data["ops_metrics"] = _aggregate_ops(
                data_dir, run_data, run_key=args.key, no_cache=args.no_cache)
            print(json.dumps(data, indent=2, ensure_ascii=False))
        else:
            cmd_analyze(data_dir, args.key, args.primary_score)
    else:
        parser.error("Either --list, --key, --compare, --batch, --extract-commands, or --from-scores is required")


if __name__ == "__main__":
    main()
