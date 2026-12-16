#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys

from eval import config
from eval.budget import BudgetExhausted
from eval.runner import EvalFailure, prepare_all, run_split, summarize, write_artifacts


def main() -> int:
    parser = argparse.ArgumentParser(description="LongMemEval evaluation for open-long-term-memory")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="validate pins/data, build the sandbox template and splits")
    sub.add_parser("summarize", help="recompute results/summary.json and results/records.jsonl")
    p_run = sub.add_parser("run", help="run a split with budget guard and resume support")
    p_run.add_argument("--split", choices=["smoke", "pilot", "full"], required=True)
    p_run.add_argument("--only", default="", help="comma-separated question ids (subset of split)")
    p_run.add_argument("--workers", type=int, default=1, help="parallel questions (budget gate is shared)")
    p_run.add_argument("--keep-going", action="store_true",
                       help="a failed question does not stop scheduling other questions (resume will retry it)")
    args = parser.parse_args()

    if args.cmd == "init":
        data, splits, ledger, models = prepare_all()
        s = write_artifacts(data, splits, ledger, models)
        print(json.dumps({"splits": {k: s["splits"][k]["selected"] for k in s["splits"]},
                          "budget": s["budget"]}, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "summarize":
        s = summarize()
        print(json.dumps(s["splits"], ensure_ascii=False, indent=2))
        return 0
    only = {x.strip() for x in args.only.split(",") if x.strip()} or None
    out = run_split(args.split, only=only, workers=args.workers, keep_going=args.keep_going)
    print("STOP_REASON=" + out["stop_reason"])
    b = out["ledger"].summary()
    print(f"SPENT_CNY={b['total_cost_cny']:.2f} REMAINING_UNDER_LIMIT_CNY={b['remaining_under_limit_cny']:.2f} "
          f"REMAINING_TO_STOP_THRESHOLD_CNY={b['remaining_to_stop_threshold_cny']:.2f}")
    return 0 if out["stop_reason"] == "completed" else 3


if __name__ == "__main__":
    sys.exit(main())
