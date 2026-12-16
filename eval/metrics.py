from __future__ import annotations

from .splits import TYPE_ORDER


def compute_metrics(records: list[dict]) -> dict:
    """Mirror LongMemEval's print_qa_metrics.py aggregation."""
    judged = [r for r in records if isinstance(r.get("label"), bool)]
    by_type = {t: {"n": 0, "correct": 0, "accuracy": None} for t in TYPE_ORDER}
    for r in judged:
        t = r.get("question_type")
        if t not in by_type:
            continue
        by_type[t]["n"] += 1
        by_type[t]["correct"] += 1 if r["label"] else 0
    raw_task_acc: list[float] = []
    for bucket in by_type.values():
        if bucket["n"]:
            raw = bucket["correct"] / bucket["n"]
            raw_task_acc.append(raw)
            bucket["accuracy"] = round(raw, 4)
    task_acc = raw_task_acc
    abs_records = [r for r in judged if r.get("abstention")]
    overall = round(sum(1 for r in judged if r["label"]) / len(judged), 4) if judged else None
    return {
        "n_judged": len(judged),
        "correct": sum(1 for r in judged if r["label"]),
        "overall_accuracy": overall,
        "task_averaged_accuracy": round(sum(task_acc) / len(task_acc), 4) if task_acc else None,
        "n_task_types_scored": len(task_acc),
        "by_type": by_type,
        "abstention": {
            "n": len(abs_records),
            "correct": sum(1 for r in abs_records if r["label"]),
            "accuracy": round(sum(1 for r in abs_records if r["label"]) / len(abs_records), 4) if abs_records else None,
        },
    }
