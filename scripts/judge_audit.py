#!/usr/bin/env python3
"""Independent judge audit on all GLM-negative items + a fixed positive sample.

Primary labels stay GLM-5.4. This is robustness evidence, not a replacement
score. Uses the same official judge prompt via modelsell Claude Sonnet 5.5.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from eval.budget import BudgetExhausted, BudgetGate, BudgetLedger  # noqa: E402
from eval.judge import judge_answer  # noqa: E402

CLAUDE_MODEL = "modelsell/claude-sonnet-5-5"
CLAUDE_PRICE_USD = {"input": 2.0, "output": 10.0, "cacheRead": 0.1, "cacheWrite": 2.5}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=20261216)
    ap.add_argument("--positive-sample", type=int, default=40)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    recs = [json.loads(line) for line in (config.RESULTS_DIR / "records.jsonl").read_text().splitlines() if line.strip()]
    data = {x["question_id"]: x for x in json.loads(config.DATA_PATH.read_text())}
    neg = [r["question_id"] for r in recs if r["label"] is False]
    pos = sorted(r["question_id"] for r in recs if r["label"] is True)
    rng = random.Random(args.seed)
    sampled_pos = set(rng.sample(pos, min(args.positive_sample, len(pos))))
    ids = sorted(set(neg) | sampled_pos)
    ledger = BudgetLedger()
    gate = BudgetGate(ledger)
    reserve_cny = 0.95
    out_path = config.RESULTS_DIR / "judge_audit.json"
    results: dict[str, dict] = {}
    if out_path.exists():
        try:
            old = json.loads(out_path.read_text())
            if old.get("seed") == args.seed and old.get("model") == CLAUDE_MODEL:
                results = {r["question_id"]: r for r in old.get("items", [])}
        except Exception:
            results = {}
    todo = [q for q in ids if q not in results]
    print(f"audit ids={len(ids)} negatives={len(neg)} sampled_pos={len(sampled_pos)} todo={len(todo)} "
          f"spent_cny={ledger.total_cny:.2f} remaining_to_stop={gate.remaining_to_stop_cny():.2f}", flush=True)

    def one(qid: str) -> dict | None:
        if qid in results:
            return results[qid]
        try:
            with gate.reserve(reserve_cny) as reservation:
                rec = next(r for r in recs if r["question_id"] == qid)
                entry = data[qid]
                t0 = time.monotonic()
                res = judge_answer(entry=entry, hypothesis=rec["hypothesis"],
                                   model_price=CLAUDE_PRICE_USD, model=CLAUDE_MODEL)
                reservation.record(
                    stage="judge_audit:claude", qid=qid, cost_usd=res["cost_usd"],
                    model=res["model"], tokens=res["tokens"], elapsed_s=time.monotonic() - t0, ok=True,
                )
            return {
                "question_id": qid, "primary_label": rec["label"],
                "audit_label": res["label"], "audit_raw_response": res["raw_response"],
                "audit_model": res["model"], "cost_usd": res["cost_usd"],
                "tokens": res["tokens"],
            }
        except BudgetExhausted as exc:
            print(f"[budget] {qid}: {exc}", flush=True)
            return None
        except Exception as exc:
            print(f"[error] {qid}: {type(exc).__name__}: {exc}", flush=True)
            return {"question_id": qid, "error": f"{type(exc).__name__}: {exc}"}

    with ThreadPoolExecutor(max_workers=args.workers, thread_name_prefix="judge-audit") as ex:
        futs = [ex.submit(one, qid) for qid in todo]
        for fut in as_completed(futs):
            r = fut.result()
            if r is not None:
                results[r["question_id"]] = r
                if "error" not in r:
                    print(f"[audit] {r['question_id']} primary={r['primary_label']} "
                          f"audit={r['audit_label']} ¥{r['cost_usd']*7.2:.3f}", flush=True)
    items = [results[q] for q in ids if q in results and "audit_label" in results[q]]
    compared = len(items)
    agree = sum(1 for r in items if r["primary_label"] == r["audit_label"])
    disagreements = [r for r in items if r["primary_label"] != r["audit_label"]]
    out = {
        "seed": args.seed, "model": CLAUDE_MODEL, "positive_sample": args.positive_sample,
        "selected": len(ids), "completed": compared,
        "all_negatives_selected": len(neg),
        "agreement_count": agree,
        "agreement_rate": round(agree / compared, 4) if compared else None,
        "disagreements": disagreements,
        "items": [results[q] for q in ids if q in results],
        "note": "Secondary judge robustness audit (Claude Sonnet 5.5 via modelsell) on all "
                "GLM-negative items + fixed-seed positive sample. Primary labels/scores remain GLM-5.4. "
                "Claude route has a large gateway prompt prefix (~71k prompt tokens per call).",
    }
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: out[k] for k in ("selected", "completed", "agreement_count",
                                           "agreement_rate", "disagreements")}, ensure_ascii=False)[:1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
