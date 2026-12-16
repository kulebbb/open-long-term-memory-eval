#!/usr/bin/env python3
"""Build results/analysis.json from records + official-CNY ledger.

Run after summarize has refreshed records.jsonl (or with --no-sync).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from eval.budget import BudgetLedger  # noqa: E402
from eval.metrics import compute_metrics  # noqa: E402
from eval.pricing import CNY_PRICES_PER_MILLION  # noqa: E402


def load_json(p: Path, default=None):
    return json.loads(p.read_text()) if p.exists() else default


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-sync", action="store_true")
    args = ap.parse_args()
    if not args.no_sync:
        subprocess.run([sys.executable, "run_eval.py", "summarize"], cwd=config.ROOT,
                       check=True, stdout=subprocess.DEVNULL)
    recs = [json.loads(line) for line in (config.RESULTS_DIR / "records.jsonl").read_text().splitlines() if line.strip()]
    splits = load_json(config.RESULTS_DIR / "splits.json")
    summary = load_json(config.RESULTS_DIR / "summary.json")
    ledger = BudgetLedger()
    entries = ledger.entries

    # --- per-question serving cost in official CNY from records ---
    serving = []
    rows = []
    for r in recs:
        state = load_json(config.RUN_DIR if False else config.RUNS_DIR / r["question_id"] / "state.json", {}) or {}
        created = state.get("created_at")
        updated = state.get("updated_at")
        elapsed = None
        if created and updated:
            try:
                elapsed = (dt.datetime.fromisoformat(updated) - dt.datetime.fromisoformat(created)).total_seconds()
            except Exception:
                pass
        serving_cny = float(r["ingest"].get("cost_cny", 0) or 0) + float(r["answer"].get("cost_cny", 0) or 0) + float(r["judge"].get("cost_cny", 0) or 0)
        serving.append(serving_cny)
        rows.append({
            "question_id": r["question_id"], "question_type": r["question_type"],
            "abstention": r["abstention"], "label": r["label"],
            "question": r["question"], "gold_answer": r["gold_answer"],
            "hypothesis": r["hypothesis"], "judge_raw_response": r["judge_raw_response"],
            "judge_model": r["judge_model"],
            "ingest_cost_cny": r["ingest"].get("cost_cny", 0.0),
            "answer_cost_cny": r["answer"].get("cost_cny", 0.0),
            "judge_cost_cny": r["judge"].get("cost_cny", 0.0),
            "serving_cost_cny": round(serving_cny, 4),
            "legacy_judge_cost_cny": r.get("legacy_judge_cost_cny", 0.0),
            "total_cost_cny": r.get("total_cost_cny", 0.0),
            "sessions": r["ingest"]["sessions_total"],
            "memory_files": r["memory"]["memory_files"],
            "commits": r["memory"].get("commits"),
            "elapsed_s": elapsed,
        })

    # --- ledger breakdown ---
    by_model = defaultdict(float)
    for e in entries:
        by_model[e.get("model", "unknown")] += float(e.get("cost_cny", 0) or 0)
    by_split = defaultdict(float)
    for e in entries:
        st = str(e.get("stage", ""))
        by_split[st.split(":", 1)[0] if ":" in st else st] += float(e.get("cost_cny", 0) or 0)
    probe_cny = sum(float(e.get("cost_cny", 0) or 0) for e in entries if e.get("stage") == "setup_probe")
    # All historic Claude calls include both the probe call and the six old
    # smoke judgments. Only the non-probe part is "legacy judge" spend; the
    # probe part is already inside probe_cny, so do not subtract it twice.
    legacy_judge_cny = sum(float(e.get("cost_cny", 0) or 0) for e in entries
                           if "claude" in str(e.get("model", ""))
                           and e.get("stage") != "setup_probe"
                           and not str(e.get("stage", "")).startswith("judge_audit"))
    judge_audit_cny = sum(float(e.get("cost_cny", 0) or 0) for e in entries
                          if str(e.get("stage", "")).startswith("judge_audit"))
    legacy_all_cny = sum(float(e.get("cost_cny", 0) or 0) for e in entries if "claude" in str(e.get("model", "")))
    current_cny = ledger.total_cny - probe_cny - legacy_judge_cny - judge_audit_cny
    ingest_cny = sum(float(r["ingest"].get("cost_cny", 0) or 0) for r in recs)
    answer_cny = sum(float(r["answer"].get("cost_cny", 0) or 0) for r in recs)
    judge_cny = sum(float(r["judge"].get("cost_cny", 0) or 0) for r in recs)
    service_records_total = ingest_cny + answer_cny + judge_cny
    n = len(recs)
    metrics = compute_metrics(recs)

    wrong = [r for r in rows if r["label"] is False]
    full = [r for r in recs if r["label"] is not None]

    # --- timings ---
    durations = [row["elapsed_s"] for row in rows if row["elapsed_s"]]
    wall = None
    timing_file = config.WORK_DIR / "logs" / "full_run_timing.json"
    if timing_file.exists():
        wall = load_json(timing_file)
    audit = load_json(config.RESULTS_DIR / "audit.json")
    judge_audit = load_json(config.RESULTS_DIR / "judge_audit.json")
    if judge_audit:
        judge_audit = {k: judge_audit.get(k) for k in (
            "seed", "model", "positive_sample", "selected", "completed",
            "all_negatives_selected", "agreement_count", "agreement_rate", "disagreements", "note")}

    analysis = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "dataset": "longmemeval_s_cleaned.json (SHA-256 d6f21ea9...c3a442), 500 questions",
        "n_records": n, "n_judged": metrics["n_judged"],
        "correct": metrics["correct"], "overall_accuracy": metrics["overall_accuracy"],
        "task_averaged_accuracy": metrics["task_averaged_accuracy"],
        "by_type": metrics["by_type"], "abstention": metrics["abstention"],
        "status": {k: summary["splits"][k]["status"] for k in summary["splits"]},
        "splits": {k: {kk: vv for kk, vv in summary["splits"][k].items() if kk != "metrics"} for k in summary["splits"]},
        "cost": {
            "budget_cny": config.BUDGET_CNY,
            "stop_threshold_cny": round(ledger.stop_cny, 4),
            "total_actual_cost_cny": round(ledger.total_cny, 4),
            "probe_cost_cny": round(probe_cny, 4),
            "legacy_claude_judge_cost_cny": round(legacy_judge_cny, 4),
            "judge_audit_claude_cost_cny": round(judge_audit_cny, 4),
            "legacy_claude_all_cost_cny": round(legacy_all_cny, 4),
            "current_config_service_cost_cny": round(current_cny, 4),
            "remaining_under_limit_cny": round(max(0.0, config.BUDGET_CNY - ledger.total_cny), 4),
            "remaining_to_stop_threshold_cny": round(max(0.0, ledger.stop_cny - ledger.total_cny), 4),
            "by_model_cny": {k: round(v, 4) for k, v in sorted(by_model.items(), key=lambda kv: -kv[1])},
            "by_split_stage_cny": {k: round(v, 4) for k, v in sorted(by_split.items())},
            "by_phase_cny": {"ingest": round(ingest_cny, 4), "answer": round(answer_cny, 4),
                             "final_glm_judge": round(judge_cny, 4),
                             "sum_from_records": round(service_records_total, 4)},
            "serving_cost_per_question_cny": {
                "mean": round(statistics.mean(serving), 4) if serving else None,
                "median": round(statistics.median(serving), 4) if serving else None,
                "stdev": round(statistics.stdev(serving), 4) if len(serving) > 1 else None,
                "min": round(min(serving), 4) if serving else None,
                "max": round(max(serving), 4) if serving else None,
            },
            "official_cny_price_per_million": CNY_PRICES_PER_MILLION,
            "basis": ledger.summary()["cost_basis"],
        },
        "time": {
            "question_elapsed_seconds": {
                "sum": round(sum(durations), 1) if durations else None,
                "mean": round(statistics.mean(durations), 1) if durations else None,
                "median": round(statistics.median(durations), 1) if durations else None,
            },
            "full_run_timing": wall,
        },
        "memory": {
            "total_files": sum(r["memory"]["memory_files"] for r in recs),
            "avg_files": round(statistics.mean(r["memory"]["memory_files"] for r in recs), 1) if recs else None,
            "total_commits": sum((r["memory"].get("commits") or 0) for r in recs),
            "total_sessions": sum(r["ingest"]["sessions_total"] for r in recs),
        },
        "wrong_count": len(wrong),
        "wrong_question_ids": [w["question_id"] for w in wrong],
        "audit": {k: audit.get(k) for k in (
            "event_files_scanned", "tool_call_records", "phase_tool_calls", "phase_tool_names",
            "violation_count", "violation_categories", "guard_blocked_calls",
            "guard_blocked_calls_by_qid")} if audit else None,
        "judge_audit": judge_audit,
        "rows": rows,
    }
    out = config.RESULTS_DIR / "analysis.json"
    out.write_text(json.dumps(analysis, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: v for k, v in analysis.items() if k not in ("rows", "splits")}, ensure_ascii=False, indent=1)[:3500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
