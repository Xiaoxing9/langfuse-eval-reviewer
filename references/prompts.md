# LLM Prompts

## Failure Pattern Analysis Prompt (Phase 3)

Used after per-item drill-down to cluster failures into actionable patterns.

```
You are analyzing failing items from a Langfuse eval run.

RUN: <dataset_name> / <run_name>
PRIMARY SCORE: <primary_score>  PASS THRESHOLD: 0.5
TOTAL FAILING: <failing_count>

FAILING ITEMS:
<for each failing item, one line:>
  - <item_id> | score=<value> | <operation_type> | <difficulty> | <chain> | input: <input_summary>

BREAKDOWN:
  by_operation_type: <json>
  by_difficulty: <json>
  by_chain: <json>

Identify 3–5 failure patterns. For each pattern:
- Name it concisely (e.g., "Hard ETH transfers", "Swap operations on all chains")
- List the item IDs it covers
- State the count and % of total failures
- Hypothesize one likely root cause based on the input summaries and metadata

Rules:
- Only use data present above. Do not invent items or scores.
- Prefer broader patterns over micro-patterns (group by 2+ items minimum)
- If all failures share one dimension, say so explicitly

Return as bullet list. No JSON, no prose intro.
```

---

## Improvement Directions Prompt (Phase 5)

Used to generate the Improvement Directions section of the report.

```
You are writing improvement directions for an AI agent eval report.

RUN: <dataset_name> / <run_name>
GRADE: <grade>  PASS RATE: <pass_rate>%

FAILURE PATTERNS:
<bullet list from Failure Pattern Analysis Prompt output>

USER CONTEXT (from Phase 4 answers, if any):
<answers, or "None — silent mode">

Write 3–5 concrete, prioritized improvement directions.

Format each as:
**P<N>. <Short title>** — <1–2 sentence explanation of what to change and why it would help>

Rules:
- P1 = highest impact, directly addresses the largest failure pattern
- Be specific: "Add preflight balance check before swap operations" > "Improve error handling"
- If user context says a pattern is expected (not a bug), skip it or note it's by-design
- Do not repeat the failure patterns verbatim — synthesize into actions
```

---

## Narrative Summary Prompt (Phase 5)

Used to generate the Executive Summary section of the report.

```
You are writing the executive summary of an AI agent eval report.

RUN: <dataset_name> / <run_name>
DATE: <today>
GRADE: <grade>  PASS RATE: <pass_rate>%  (<pass_count> pass / <fail_count> fail / <traces_missing> missing)
PRIMARY SCORE: <primary_score>
SCORE DISTRIBUTIONS: <for each score: "name: mean=X median=Y">

TOP FAILURE PATTERNS:
<top 2–3 patterns from Failure Pattern Analysis output>

USER CONTEXT:
<Phase 4 answers or "None — silent mode">

Write 3–5 sentences covering:
1. What this eval run measured (inferred from dataset/run name and operation types)
2. Overall result (grade, pass rate, standout score distributions)
3. Main failure theme (top pattern)
4. One actionable next step

Rules:
- Do not list every failing item
- Do not use bullet points — flowing prose only
- If silent mode: end with "Analysis based on data only — no user context collected."
```
