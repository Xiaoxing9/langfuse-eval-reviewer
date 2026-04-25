#!/usr/bin/env python3
"""
Langfuse Eval Reviewer - Browse & Cache Management

Query remote Langfuse, manage local cache, auto-fetch dataset runs + traces.

Usage:
  python browse.py --list-datasets [--data-dir PATH]
  python browse.py --list-runs DATASET_NAME [--data-dir PATH]
  python browse.py --list-local [--data-dir PATH]
  python browse.py --info DATASET_NAME/RUN_NAME [--data-dir PATH]
  python browse.py --fetch DATASET_NAME/RUN_NAME [--data-dir PATH]
  python browse.py --fetch-trace TRACE_UUID [--data-dir PATH]

Output: JSON to stdout for machine readability.
Requirements: Python 3.10+, langfuse>=4.0.0, python-dotenv
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

_HERE = Path(__file__).parent

# Credential search order (same as server.py for consistency)
load_dotenv(_HERE / ".env", override=False)
load_dotenv(Path.home() / ".caw-eval" / ".env", override=False)
for _candidate in [
    _HERE.parent.parent / "sdk" / "skills" / "caw-eval" / "scripts" / ".env",
    _HERE.parent / "sdk" / "skills" / "caw-eval" / "scripts" / ".env",
]:
    if _candidate.exists():
        load_dotenv(_candidate, override=False)
        break


def _make_langfuse() -> Any:
    """Initialize Langfuse client with credential fallback chain."""
    from langfuse import Langfuse

    def _pick(specific: str, generic: str, default: str = "") -> str:
        return os.environ.get(specific) or os.environ.get(generic) or default

    host = _pick("LANGFUSE_DATASET_HOST", "LANGFUSE_HOST", "https://langfuse.1cobo.com")
    pub = _pick("LANGFUSE_DATASET_PUBLIC_KEY", "LANGFUSE_PUBLIC_KEY")
    sec = _pick("LANGFUSE_DATASET_SECRET_KEY", "LANGFUSE_SECRET_KEY")

    if not pub or not sec:
        print(
            "Error: Langfuse credentials not configured.\n"
            "Set LANGFUSE_PUBLIC_KEY + LANGFUSE_SECRET_KEY in:\n"
            "  1. .env (current directory)\n"
            "  2. ~/.caw-eval/.env\n"
            "  3. Environment variables",
            file=sys.stderr,
        )
        sys.exit(1)

    return Langfuse(
        public_key=pub,
        secret_key=sec,
        host=host,
        timeout=60,
        tracing_enabled=False,
    )


def _to_dict(obj: Any) -> Any:
    """Recursively convert Pydantic models and datetime to JSON-safe structures."""
    if obj is None:
        return None
    if isinstance(obj, datetime):
        return obj.isoformat()
    if hasattr(obj, "model_dump"):
        return _to_dict(obj.model_dump())
    if isinstance(obj, dict):
        return {k: _to_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_dict(v) for v in obj]
    return obj


def _safe_key(id_str: str) -> str:
    """Convert any ID string to a safe filesystem key."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", id_str)[:80]


def _now_iso() -> str:
    """Current UTC timestamp in ISO format."""
    return datetime.now(tz=timezone.utc).isoformat()


def _lf_error(e: Exception, context: str) -> None:
    """Print Langfuse SDK error to stderr and exit."""
    from langfuse.api.commons.errors.not_found_error import NotFoundError
    from langfuse.api.commons.errors.unauthorized_error import UnauthorizedError

    body = getattr(e, "body", None)
    if isinstance(body, dict):
        msg = body.get("message") or body.get("error") or str(e)
    else:
        msg = str(e)

    # Strip verbose SDK exception headers
    clean = re.sub(r"headers:\s*\{.*?\},\s*", "", msg, flags=re.DOTALL).strip()

    if isinstance(e, NotFoundError):
        print(f"Error: {context}: {clean} (not found)", file=sys.stderr)
    elif isinstance(e, UnauthorizedError):
        print(f"Error: Langfuse authentication failed. Check credentials. {clean}", file=sys.stderr)
    else:
        print(f"Error: {context}: {clean}", file=sys.stderr)
    sys.exit(1)


def _cache_entry(meta: dict, data: dict, key: str, data_dir: Path) -> None:
    """Write meta.json and data.json to cache."""
    entry_dir = data_dir / key
    entry_dir.mkdir(parents=True, exist_ok=True)
    (entry_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    (entry_dir / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))


def _scan_local_cache(data_dir: Path) -> list:
    """Scan data_dir and return list of (key, meta) tuples."""
    if not data_dir.exists():
        return []

    entries = []
    for entry_dir in sorted(data_dir.iterdir()):
        if not entry_dir.is_dir():
            continue
        meta_file = entry_dir / "meta.json"
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text())
                entries.append((entry_dir.name, meta))
            except Exception:
                pass
    return entries


def cmd_list_datasets(data_dir: Path) -> None:
    """List all datasets from remote Langfuse."""
    lf = _make_langfuse()

    try:
        datasets = []
        page = 1
        while True:
            resp = lf.api.datasets.list(page=page, limit=50)
            datasets.extend(resp.data)
            if len(resp.data) < 50:
                break
            page += 1
    except Exception as e:
        _lf_error(e, "Failed to list datasets")

    output = {
        "datasets": [
            {
                "name": d.name,
                "id": d.id,
                "created_at": _to_dict(d.created_at) if hasattr(d, "created_at") else None,
            }
            for d in datasets
        ],
        "count": len(datasets),
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))


def cmd_list_runs(dataset_name: str, data_dir: Path) -> None:
    """List all runs in a dataset."""
    lf = _make_langfuse()

    try:
        runs = []
        page = 1
        while True:
            resp = lf.api.datasets.get_runs(dataset_name=dataset_name, page=page, limit=50)
            runs.extend(resp.data)
            if len(resp.data) < 50:
                break
            page += 1
    except Exception as e:
        _lf_error(e, f"Failed to list runs in {dataset_name}")

    # Check cache state for each run
    output = {
        "dataset": dataset_name,
        "runs": [],
    }

    for run in runs:
        run_key = _safe_key(f"{dataset_name}_{run.name}")
        cached = any(k == run_key for k, _ in _scan_local_cache(data_dir))

        run_info = {
            "name": run.name,
            "id": run.id,
            "created_at": _to_dict(run.created_at) if hasattr(run, "created_at") else None,
            "cached": cached,
        }

        # Count traces if cached
        if cached:
            run_dir = data_dir / run_key
            run_data = json.loads((run_dir / "data.json").read_text()) if (run_dir / "data.json").exists() else {}
            total_items = len(run_data.get("run_items", []))
            cached_traces = sum(
                1
                for item in run_data.get("run_items", [])
                if (data_dir / _safe_key(item.get("trace_id", ""))).exists()
            )
            run_info["total_items"] = total_items
            run_info["traces_cached"] = cached_traces

        output["runs"].append(run_info)

    print(json.dumps(output, ensure_ascii=False, indent=2))


def cmd_list_local(data_dir: Path) -> None:
    """List local cache hierarchy as JSON."""
    entries = _scan_local_cache(data_dir)

    output = {
        "cache_dir": str(data_dir),
        "entries": [],
    }

    for key, meta in entries:
        entry = {
            "key": key,
            "type": meta.get("type"),
            "id": meta.get("id"),
            "fetched_at": meta.get("fetched_at"),
        }

        if meta.get("type") == "dataset_run":
            data_file = data_dir / key / "data.json"
            if data_file.exists():
                data = json.loads(data_file.read_text())
                total_items = len(data.get("run_items", []))
                cached_traces = sum(
                    1
                    for item in data.get("run_items", [])
                    if (data_dir / _safe_key(item.get("trace_id", ""))).exists()
                )
                entry["total_items"] = total_items
                entry["traces_cached"] = cached_traces
                entry["traces_missing"] = total_items - cached_traces
                entry["ready"] = cached_traces == total_items

        output["entries"].append(entry)

    print(json.dumps(output, ensure_ascii=False, indent=2))


def cmd_info(run_id: str, data_dir: Path) -> None:
    """Show remote + local state for a dataset run."""
    if "/" not in run_id:
        print("Error: use DATASET_NAME/RUN_NAME format", file=sys.stderr)
        sys.exit(1)

    dataset_name, run_name = run_id.split("/", 1)
    lf = _make_langfuse()

    # Fetch remote run
    try:
        remote_run = lf.get_dataset_run(dataset_name=dataset_name, run_name=run_name)
    except Exception as e:
        _lf_error(e, f"Failed to fetch {run_id}")

    run_key = _safe_key(f"{dataset_name}_{run_name}")
    data_file = data_dir / run_key / "data.json"

    output = {
        "run": run_id,
        "remote": {
            "id": remote_run.id,
            "name": remote_run.name,
            "created_at": _to_dict(remote_run.created_at) if hasattr(remote_run, "created_at") else None,
            "total_items": len(remote_run.dataset_run_items),
        },
        "local": None,
    }

    if data_file.exists():
        data = json.loads(data_file.read_text())
        total_items = len(data.get("run_items", []))
        cached_traces = sum(
            1
            for item in data.get("run_items", [])
            if (data_dir / _safe_key(item.get("trace_id", ""))).exists()
        )
        meta = json.loads((data_dir / run_key / "meta.json").read_text())
        output["local"] = {
            "fetched_at": meta.get("fetched_at"),
            "total_items": total_items,
            "traces_cached": cached_traces,
            "traces_missing": total_items - cached_traces,
            "status": "complete" if cached_traces == total_items else "partial",
        }
    else:
        output["local"] = {"status": "not_fetched"}

    print(json.dumps(output, ensure_ascii=False, indent=2))


def cmd_fetch(run_id: str, data_dir: Path) -> None:
    """Fetch dataset run + all associated traces to local cache."""
    if "/" not in run_id:
        print("Error: use DATASET_NAME/RUN_NAME format", file=sys.stderr)
        sys.exit(1)

    dataset_name, run_name = run_id.split("/", 1)
    lf = _make_langfuse()

    # Fetch dataset run
    try:
        run = lf.get_dataset_run(dataset_name=dataset_name, run_name=run_name)
    except Exception as e:
        _lf_error(e, f"Failed to fetch dataset run {run_id}")

    run_key = _safe_key(f"{dataset_name}_{run_name}")
    data_dir.mkdir(parents=True, exist_ok=True)

    # Save dataset run
    run_meta = {
        "type": "dataset_run",
        "key": run_key,
        "id": f"{dataset_name}/{run_name}",
        "name": run_name,
        "fetched_at": _now_iso(),
        "summary": f"{len(run.dataset_run_items)} items",
    }

    run_data = {
        "dataset_name": dataset_name,
        "run_name": run_name,
        "run": _to_dict(run),
        "run_items": [_to_dict(item) for item in run.dataset_run_items],
    }

    _cache_entry(run_meta, run_data, run_key, data_dir)

    # Fetch all traces
    trace_ids = [item.trace_id for item in run.dataset_run_items]
    total_traces = len(trace_ids)
    print(f"Fetching {total_traces} traces...", file=sys.stderr)

    fetched = 0
    for i, trace_id in enumerate(trace_ids, 1):
        trace_key = _safe_key(trace_id)
        trace_dir = data_dir / trace_key

        # Skip if already cached
        if trace_dir.exists():
            fetched += 1
            continue

        try:
            trace = lf.api.trace.get(trace_id)
        except Exception as e:
            print(f"  Warning: skipping trace {trace_id[:12]}... ({e})", file=sys.stderr)
            continue

        # Fetch paginated observations (legacy v1 API for self-hosted)
        all_obs = []
        try:
            page = 1
            while True:
                resp = lf.api.legacy.observations_v1.get_many(trace_id=trace_id, limit=100, page=page)
                all_obs.extend(resp.data)
                if len(resp.data) < 100:
                    break
                page += 1
        except Exception:
            # Fallback to embedded observations
            all_obs = trace.observations or []

        trace_meta = {
            "type": "trace",
            "key": trace_key,
            "id": trace_id,
            "name": getattr(trace, "name", trace_id[:12]),
            "fetched_at": _now_iso(),
            "summary": f"{len(all_obs)} observations",
        }

        trace_data = {
            "trace": _to_dict(trace),
            "observations": _to_dict(all_obs),
        }

        _cache_entry(trace_meta, trace_data, trace_key, data_dir)
        fetched += 1
        print(f"  [{fetched}/{total_traces}] {trace_id[:12]}...", file=sys.stderr)

    # Report summary
    output = {
        "status": "complete",
        "run": run_id,
        "key": run_key,
        "total_items": total_traces,
        "traces_fetched": fetched,
        "cache_dir": str(data_dir / run_key),
    }

    print(json.dumps(output, ensure_ascii=False, indent=2))
    print(f"✓ Fetched {fetched}/{total_traces} traces", file=sys.stderr)


def cmd_fetch_trace(trace_id: str, data_dir: Path) -> None:
    """Fetch a single trace to local cache."""
    lf = _make_langfuse()

    try:
        trace = lf.api.trace.get(trace_id)
    except Exception as e:
        _lf_error(e, f"Failed to fetch trace {trace_id[:12]}...")

    trace_key = _safe_key(trace_id)
    data_dir.mkdir(parents=True, exist_ok=True)

    # Fetch observations
    all_obs = []
    try:
        page = 1
        while True:
            resp = lf.api.legacy.observations_v1.get_many(trace_id=trace_id, limit=100, page=page)
            all_obs.extend(resp.data)
            if len(resp.data) < 100:
                break
            page += 1
    except Exception:
        all_obs = trace.observations or []

    trace_meta = {
        "type": "trace",
        "key": trace_key,
        "id": trace_id,
        "name": getattr(trace, "name", trace_id[:12]),
        "fetched_at": _now_iso(),
        "summary": f"{len(all_obs)} observations",
    }

    trace_data = {
        "trace": _to_dict(trace),
        "observations": _to_dict(all_obs),
    }

    _cache_entry(trace_meta, trace_data, trace_key, data_dir)

    output = {
        "status": "complete",
        "trace_id": trace_id,
        "key": trace_key,
        "observations": len(all_obs),
        "cache_dir": str(data_dir / trace_key),
    }

    print(json.dumps(output, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(
        description="Browse & manage Langfuse eval run cache",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path.home() / ".claude" / "skills" / "langfuse-viewer" / "script" / "data",
        help="Cache directory (default: langfuse-viewer/script/data)",
    )

    subparsers = parser.add_subparsers(dest="command", help="Commands")

    subparsers.add_parser("list-datasets", help="List all datasets from remote")
    subparsers.add_parser("list-local", help="List cached entries locally")

    list_runs = subparsers.add_parser("list-runs", help="List runs in a dataset")
    list_runs.add_argument("dataset", help="Dataset name")

    info = subparsers.add_parser("info", help="Show run info (remote + local)")
    info.add_argument("run", help="Dataset name/run name")

    fetch = subparsers.add_parser("fetch", help="Fetch dataset run + traces")
    fetch.add_argument("run", help="Dataset name/run name")

    fetch_trace = subparsers.add_parser("fetch-trace", help="Fetch single trace")
    fetch_trace.add_argument("trace_id", help="Trace UUID")

    args = parser.parse_args()

    if args.command == "list-datasets":
        cmd_list_datasets(args.data_dir)
    elif args.command == "list-runs":
        cmd_list_runs(args.dataset, args.data_dir)
    elif args.command == "list-local":
        cmd_list_local(args.data_dir)
    elif args.command == "info":
        cmd_info(args.run, args.data_dir)
    elif args.command == "fetch":
        cmd_fetch(args.run, args.data_dir)
    elif args.command == "fetch-trace":
        cmd_fetch_trace(args.trace_id, args.data_dir)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
