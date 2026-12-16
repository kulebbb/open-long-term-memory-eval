#!/usr/bin/env python3
"""Invalidate earlier judge labels after the judge model/config changes.

Old labels are kept under state["judge_history"] for audit. The next
``run_eval.py run`` call will re-judge the hypotheses with the current judge.
Nothing is sent to any model by this script.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from eval.runner import load_state, save_state  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="invalidate even labels from the current judge")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    changed = []
    for path in sorted((config.WORK_DIR / "questions").glob("*/state.json")):
        state = json.loads(path.read_text())
        judge = state.get("judge") or {}
        if not (state.get("answer") or {}).get("done"):
            continue
        if not args.force and judge.get("model") == config.JUDGE_MODEL and judge.get("done"):
            continue
        if not judge:
            continue
        print(state["question_id"], "old_judge=", judge.get("model"), "label=", judge.get("label"))
        changed.append(state["question_id"])
        if args.dry_run:
            continue
        state.setdefault("judge_history", []).append(judge)
        state["judge"] = {"done": False, "cost_usd": 0.0, "tokens": {"input": 0, "output": 0,
                                                                     "cacheRead": 0, "cacheWrite": 0, "total": 0}}
        state["status"] = "answered"
        save_state(state)
    print(json.dumps({"changed": changed, "count": len(changed)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
