from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import config

TYPE_ORDER = [
    "single-session-user",
    "single-session-preference",
    "single-session-assistant",
    "multi-session",
    "temporal-reasoning",
    "knowledge-update",
]


def is_abstention(entry: dict) -> bool:
    return "_abs" in entry["question_id"]


def _hash_pick(pool: list[dict], salt: str) -> dict:
    return min(pool, key=lambda x: hashlib.sha256(f"{salt}:{x['question_id']}".encode()).hexdigest())


def load_dataset(path: Path | None = None) -> list[dict]:
    path = path or config.DATA_PATH
    return json.loads(path.read_text())


def make_splits(data: list[dict]) -> dict:
    smoke: list[dict] = []
    for qtype in TYPE_ORDER:
        pool = [x for x in data if x["question_type"] == qtype]
        if qtype == "single-session-user":
            # Smoke covers abstention as well as all six question types.
            pool = [x for x in pool if is_abstention(x)]
        smoke.append(_hash_pick(pool, f"smoke-v1:{qtype}"))
    smoke_ids = [x["question_id"] for x in smoke]

    # Add 14 more for a 20-question stratified pilot (pilot includes smoke).
    # Hamilton allocation over (question_type, abstention) strata, seeded order.
    rest = [x for x in data if x["question_id"] not in set(smoke_ids)]
    strata: dict[tuple[str, bool], list[dict]] = {}
    for x in rest:
        strata.setdefault((x["question_type"], is_abstention(x)), []).append(x)
    total = len(rest)
    target = 14
    raw = {k: target * len(v) / total for k, v in strata.items()}
    alloc = {k: int(raw[k]) for k in strata}
    left = target - sum(alloc.values())
    for k in sorted(strata, key=lambda k: (-(raw[k] - alloc[k]), k)):
        if left <= 0:
            break
        alloc[k] += 1
        left -= 1
    extra: list[dict] = []
    for k in sorted(strata):
        pool = sorted(
            strata[k],
            key=lambda x: hashlib.sha256(f"pilot-v1:{x['question_id']}".encode()).hexdigest(),
        )
        extra.extend(pool[: alloc[k]])
    # Round-robin across question types so a budget-limited partial run still
    # keeps a balanced type mix (the full pilot set is unchanged).
    queues = {t: [x for x in extra if x["question_type"] == t] for t in TYPE_ORDER}
    ordered_extra: list[dict] = []
    while any(queues.values()):
        for t in TYPE_ORDER:
            if queues[t]:
                ordered_extra.append(queues[t].pop(0))
    pilot = smoke + ordered_extra
    pilot_ids = [x["question_id"] for x in pilot]
    full_ids = [x["question_id"] for x in data]
    return {
        "seed_rules": {
            "smoke": "one per question_type by sha256('smoke-v1:<type>:<qid>'); "
                     "single-session-user stratum restricted to abstention questions",
            "pilot": "smoke plus 14 drawn by Hamilton allocation over (question_type, abstention) strata; "
                     "order by sha256('pilot-v1:<qid>')",
            "full": "all 500 LongMemEval-S cleaned questions in dataset order",
        },
        "counts": {
            "dataset": len(data),
            "smoke": len(smoke_ids),
            "pilot": len(pilot_ids),
            "full": len(full_ids),
            "pilot_abstention": sum(1 for x in pilot if is_abstention(x)),
        },
        "smoke": smoke_ids,
        "pilot": pilot_ids,
        "full": full_ids,
    }


def prepare_splits(data: list[dict] | None = None, write: bool = True) -> dict:
    data = data if data is not None else load_dataset()
    splits = make_splits(data)
    if write:
        config.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        (config.RESULTS_DIR / "splits.json").write_text(
            json.dumps(splits, ensure_ascii=False, indent=2) + "\n"
        )
    return splits
