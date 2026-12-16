from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import platform
import subprocess
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config
from .budget import BudgetExhausted, BudgetGate, BudgetLedger, now
from .judge import JudgeError, judge_answer
from .metrics import compute_metrics
from .pi_rpc import PiRPC, PiRPCError
from .pricing import CNY_PRICES_PER_MILLION, breakdown
from .sandbox import build_template, format_answer_message, format_ingest_message, new_sandbox, sandbox_stats
from .splits import TYPE_ORDER, is_abstention, load_dataset, prepare_splits


class EvalFailure(RuntimeError):
    pass


def _atomic_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def _read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text())


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _qdir(qid: str) -> Path:
    return config.RUNS_DIR / qid


def state_path(qid: str) -> Path:
    return _qdir(qid) / "state.json"


def load_state(qid: str) -> dict | None:
    return _read_json(state_path(qid))


def save_state(state: dict) -> None:
    state["updated_at"] = now()
    _atomic_json(state_path(state["question_id"]), state)


def _empty_tokens() -> dict:
    return {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0}


def _add_tokens(dest: dict, src: dict) -> None:
    for k in ("input", "output", "cacheRead", "cacheWrite", "total"):
        dest[k] = int(dest.get(k, 0)) + int(src.get(k, 0) or 0)


def _dump_events(qid: str, label: str, events: list[dict]) -> str:
    path = _qdir(qid) / "events" / f"{label}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for ev in events:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return str(path.relative_to(config.WORK_DIR))


def _new_state(entry: dict) -> dict:
    return {
        "question_id": entry["question_id"],
        "question_type": entry["question_type"],
        "abstention": is_abstention(entry),
        "created_at": now(),
        "updated_at": now(),
        "status": "initialized",
        "ingest": {"next": 0, "done": False, "sessions": [], "cost_usd": 0.0, "cost_cny": 0.0, "tokens": _empty_tokens()},
        "answer": {"done": False, "cost_usd": 0.0, "cost_cny": 0.0, "tokens": _empty_tokens()},
        "judge": {"done": False, "cost_usd": 0.0, "cost_cny": 0.0, "tokens": _empty_tokens()},
    }


def _skills_for(sandbox: Path) -> list[Path]:
    return [
        sandbox / "skills" / "write-long-term-memory",
        sandbox / "skills" / "recall-long-term-memory",
    ]


def _ingest(entry: dict, state: dict, gate: BudgetGate, models: dict, split: str) -> None:
    ledger = gate.ledger
    qid = entry["question_id"]
    sessions = entry["haystack_sessions"]
    dates = entry["haystack_dates"]
    ing = state["ingest"]
    if ing.get("done"):
        return
    sandbox = new_sandbox(qid)
    state["status"] = "ingesting"
    save_state(state)
    start = int(ing.get("next", 0))
    if start >= len(sessions):
        ing["done"] = True
        ing["completed"] = len(sessions)
        save_state(state)
        return
    log_path = config.LOG_DIR / f"{qid}_ingest.stderr.log"
    rpc = PiRPC(
        cwd=sandbox, system_prompt=config.INGEST_PROMPT, skill_paths=_skills_for(sandbox),
        agent_dir=config.AGENT_DIR, home_dir=config.PI_HOME, model=config.SYSTEM_MODEL,
        thinking=config.THINKING, log_path=log_path,
    )
    first = True
    try:
        for idx in range(start, len(sessions)):
            if not first:
                rpc.new_session()
            first = False
            message = format_ingest_message(dates[idx], sessions[idx])
            with gate.reserve(config.INGEST_RESERVE_CNY) as reservation:
                try:
                    res = rpc.prompt(message, timeout_s=1200.0, budget=reservation)
                except PiRPCError as exc:
                    reservation.record(
                        stage=f"{split}:ingest", qid=qid, cost_usd=exc.cost_usd,
                        model=config.SYSTEM_MODEL, tokens=exc.tokens, ok=False,
                        note=f"session {idx} transport error",
                    )
                    state["status"] = "error"
                    save_state(state)
                    raise EvalFailure(f"{qid} ingest session {idx}: {exc}") from None
                ledger_entry = reservation.record(
                    stage=f"{split}:ingest", qid=qid, cost_usd=float(res["cost_usd"]),
                    model=config.SYSTEM_MODEL, tokens=res.get("tokens") or {},
                    elapsed_s=res.get("elapsed_s"), ok=bool(res.get("ok")),
                )
            events_rel = _dump_events(qid, f"ingest_{idx:03d}", res["events"])
            prev = ing.get("cost_usd", 0.0)
            ing["cost_usd"] = prev + float(res["cost_usd"])
            ing["cost_cny"] = float(ing.get("cost_cny", 0.0)) + float(ledger_entry.get("cost_cny", 0.0))
            _add_tokens(ing["tokens"], res["tokens"])
            record = {
                "index": idx,
                "date": dates[idx],
                "turns": len(sessions[idx]),
                "message_chars": len(message),
                "ok": bool(res["ok"]),
                "stop_reason": res.get("stop_reason"),
                "error": res.get("error"),
                "aborted_by_guard": res.get("aborted_by_guard"),
                "cost_usd": res["cost_usd"],
                "cost_cny": ledger_entry.get("cost_cny"),
                "tokens": res["tokens"],
                "elapsed_s": res["elapsed_s"],
                "final_text": res.get("text", "")[:4000],
                "events_file": events_rel,
            }
            ing["sessions"].append(record)
            save_state(state)
            print(
                f"  [{qid} ingest {idx + 1}/{len(sessions)}] ok={bool(res['ok'])} "
                f"cost=¥{float(ledger_entry.get('cost_cny', 0)):.4f} elapsed={res['elapsed_s']:.1f}s "
                f"spent=¥{ledger.total_cny:.2f}",
                flush=True,
            )
            if not res["ok"]:
                state["status"] = "error"
                save_state(state)
                raise EvalFailure(
                    f"{qid} ingest session {idx} failed: stop_reason={res.get('stop_reason')} "
                    f"error={res.get('error')}"
                )
            if res.get("aborted_by_guard"):
                state["status"] = "budget_stopped"
                save_state(state)
                raise BudgetExhausted(f"budget guard stopped {qid} during ingest session {idx}")
            # Advance after every successful prompt, before acting on a global
            # budget stop caused by other workers' reservations. Otherwise a
            # resumed run would ingest this successfully processed session twice.
            ing["next"] = idx + 1
            ing["completed"] = ing["next"]
            save_state(state)
        ing["done"] = True
        save_state(state)
    finally:
        rpc.close()


def _answer(entry: dict, state: dict, gate: BudgetGate, split: str) -> None:
    ledger = gate.ledger
    qid = entry["question_id"]
    ans = state.get("answer") or {}
    if ans.get("done"):
        return
    sandbox = new_sandbox(qid)
    log_path = config.LOG_DIR / f"{qid}_answer.stderr.log"
    rpc = PiRPC(
        cwd=sandbox, system_prompt=config.ANSWER_PROMPT, skill_paths=_skills_for(sandbox),
        agent_dir=config.AGENT_DIR, home_dir=config.PI_HOME, model=config.SYSTEM_MODEL,
        thinking=config.THINKING, log_path=log_path,
    )
    try:
        message = format_answer_message(entry)
        with gate.reserve(config.ANSWER_RESERVE_CNY) as reservation:
            try:
                res = rpc.prompt(message, timeout_s=1200.0, budget=reservation)
            except PiRPCError as exc:
                reservation.record(
                    stage=f"{split}:answer", qid=qid, cost_usd=exc.cost_usd,
                    model=config.SYSTEM_MODEL, tokens=exc.tokens, ok=False,
                    note="answer transport error",
                )
                state["status"] = "error"
                save_state(state)
                raise EvalFailure(f"{qid} answer transport error: {exc}") from None
            ledger_entry = reservation.record(
                stage=f"{split}:answer", qid=qid, cost_usd=float(res["cost_usd"]),
                model=config.SYSTEM_MODEL, tokens=res.get("tokens") or {},
                elapsed_s=res.get("elapsed_s"), ok=bool(res.get("ok")),
            )
        events_rel = _dump_events(qid, "answer", res["events"])
        ans["done"] = bool(res["ok"]) and bool((res.get("text") or "").strip())
        ans["hypothesis"] = (res.get("text") or "").strip()
        ans["cost_usd"] = float(res["cost_usd"])
        ans["cost_cny"] = ledger_entry.get("cost_cny", 0.0)
        ans["tokens"] = res["tokens"]
        ans["elapsed_s"] = res["elapsed_s"]
        ans["stop_reason"] = res.get("stop_reason")
        ans["error"] = res.get("error")
        ans["aborted_by_guard"] = res.get("aborted_by_guard")
        ans["events_file"] = events_rel
        state["answer"] = ans
        save_state(state)
        if res.get("aborted_by_guard"):
            state["status"] = "budget_stopped"
            save_state(state)
            raise BudgetExhausted(f"budget guard stopped {qid} during answer")
        if not ans["done"]:
            state["status"] = "error"
            save_state(state)
            raise EvalFailure(
                f"{qid} answer failed: stop_reason={res.get('stop_reason')} "
                f"error={res.get('error')} empty={not bool(ans['hypothesis'])}"
            )
    finally:
        rpc.close()


def _judge(entry: dict, state: dict, gate: BudgetGate, models: dict, split: str) -> None:
    ledger = gate.ledger
    qid = entry["question_id"]
    j = state.get("judge") or {}
    if j.get("done"):
        return
    try:
        reservation_cm = gate.reserve(config.JUDGE_RESERVE_CNY)
    except BudgetExhausted as exc:
        state["status"] = "budget_stopped"
        save_state(state)
        raise BudgetExhausted(f"{qid}: cannot reserve judge budget: {exc}") from None
    with reservation_cm as reservation:
        started = time.monotonic()
        try:
            res = judge_answer(
                entry=entry, hypothesis=state["answer"]["hypothesis"],
                model_price=models[config.JUDGE_MODEL]["cost"], model=config.JUDGE_MODEL,
            )
        except JudgeError as exc:
            reservation.record(
                stage=f"{split}:judge", qid=qid, cost_usd=exc.cost_usd,
                model=config.JUDGE_MODEL, tokens=breakdown(exc.usage) if exc.usage else {},
                ok=False, note="judge error",
            )
            state["status"] = "error"
            state["judge"] = {"done": False, "error": str(exc)}
            save_state(state)
            raise EvalFailure(f"{qid} judge failed: {exc}") from None
        elapsed = time.monotonic() - started
        ledger_entry = reservation.record(
            stage=f"{split}:judge", qid=qid, cost_usd=res["cost_usd"], model=res["model"],
            tokens=res["tokens"], elapsed_s=elapsed, ok=True,
        )
    state["judge"] = {
        "done": True,
        "label": res["label"],
        "raw_response": res["raw_response"],
        "finish_reason": res["finish_reason"],
        "model": res["model"],
        "usage": res["usage"],
        "tokens": res["tokens"],
        "cost_usd": res["cost_usd"],
        "cost_cny": ledger_entry.get("cost_cny", 0.0),
        "elapsed_s": round(elapsed, 3),
        "prompt_chars": res["prompt_chars"],
        "prompt_sha256": res["prompt_sha256"],
    }
    state["status"] = "complete"
    save_state(state)


def run_question(entry: dict, *, gate: BudgetGate, models: dict, split: str) -> None:
    qid = entry["question_id"]
    state = load_state(qid)
    fresh = state is None
    if fresh:
        state = _new_state(entry)
        # If a stray sandbox exists without state, rebuild it from the clean template.
        new_sandbox(qid, force=True)
        save_state(state)
    else:
        # Never silently create a fresh empty memory repo when a previous run
        # recorded state: that would score "memory lost" as a real answer.
        if not (config.SANDBOX_ROOT / qid / "memory").exists():
            raise EvalFailure(f"{qid}: state exists but memory sandbox is missing")
    if state["status"] == "complete" and state["judge"].get("done"):
        return
    try:
        _ingest(entry, state, gate, models, split)
        _answer(entry, state, gate, split)
        _judge(entry, state, gate, models, split)
    except BudgetExhausted:
        latest = load_state(qid) or state
        if latest.get("status") != "complete":
            latest["status"] = "budget_stopped"
            save_state(latest)
        raise


def _provenance(models: dict, ledger: BudgetLedger) -> dict:
    def git_out(path: Path, *args: str) -> str | None:
        r = subprocess.run(["git", *args], cwd=str(path), text=True, capture_output=True)
        return r.stdout.strip() if r.returncode == 0 else None

    try:
        pi_version = subprocess.run(["pi", "--version"], text=True, capture_output=True, timeout=20).stdout.strip()
    except Exception:
        pi_version = None
    return {
        "generated_at": now(),
        "pi_version": pi_version,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "upstream": {
            "repo": "https://github.com/kulebbb/open-long-term-memory",
            "commit": git_out(config.UPSTREAM_DIR, "rev-parse", "HEAD"),
            "dirty": bool(git_out(config.UPSTREAM_DIR, "status", "--porcelain")),
        },
        "longmemeval": {
            "repo": "https://github.com/xiaowu0162/LongMemEval",
            "commit": git_out(config.LONGMEVAL_DIR, "rev-parse", "HEAD"),
        },
        "dataset": {
            "name": "longmemeval_s_cleaned.json",
            "source": config.DATA_URL,
            "sha256": _sha256(config.DATA_PATH) if config.DATA_PATH.exists() else None,
            "questions": 500,
        },
        "models": {
            "system": {
                "id": config.SYSTEM_MODEL, "provider": config.PROVIDER, "thinking": config.THINKING,
                "price_usd_catalog_per_million": models[config.SYSTEM_MODEL]["cost"],
                "official_cny_price_per_million": CNY_PRICES_PER_MILLION.get(config.SYSTEM_MODEL),
            },
            "judge": {
                "id": config.JUDGE_MODEL, "reasoning_effort": config.JUDGE_REASONING_EFFORT,
                "max_tokens": 128,
                "price_usd_catalog_per_million": models[config.JUDGE_MODEL]["cost"],
                "official_cny_price_per_million": CNY_PRICES_PER_MILLION.get(config.JUDGE_MODEL),
            },
        },
        "harness": {
            "frame": "pi RPC mode; one fresh pi session per historical conversation session; "
                     "a fresh pi process and session for answering",
            "skills": ["write-long-term-memory", "recall-long-term-memory"],
            "tools": config.PI_TOOLS,
            "ingest_system_prompt_sha256": _sha256(config.INGEST_PROMPT),
            "answer_system_prompt_sha256": _sha256(config.ANSWER_PROMPT),
            "judge_prompt_source": "third_party/LongMemEval/src/evaluation/evaluate_qa.py::get_anscheck_prompt",
        },
        "budget": {
            "limit_cny": config.BUDGET_CNY, "stop_reserve_cny": config.STOP_RESERVE_CNY,
            "stop_threshold_cny": round(ledger.stop_cny, 4),
            "legacy_usd_cny_rate": config.USD_CNY_RATE,
            "ledger_total_cny": round(ledger.total_cny, 4),
            "cost_basis": ledger.summary()["cost_basis"],
        },
    }


def _record_from_state(entry: dict, state: dict, ledger: BudgetLedger) -> dict | None:
    ans = state.get("answer") or {}
    if not ans.get("done"):
        return None
    j = state.get("judge") or {}
    ing = state.get("ingest") or {}
    stats = sandbox_stats(config.SANDBOX_ROOT / entry["question_id"] / "memory")
    judge_history = state.get("judge_history") or []
    history_cost = sum(float(h.get("cost_usd", 0) or 0) for h in judge_history)
    total_cost = (
        float(ing.get("cost_usd", 0) or 0)
        + float(ans.get("cost_usd", 0) or 0)
        + float(j.get("cost_usd", 0) or 0)
        + history_cost
    )
    qid = entry["question_id"]
    q_entries = [e for e in ledger.entries if e.get("qid") == qid]
    ingest_cny = sum(float(e.get("cost_cny", 0) or 0) for e in q_entries
                     if str(e.get("stage", "")).endswith(":ingest"))
    answer_cny = sum(float(e.get("cost_cny", 0) or 0) for e in q_entries
                     if str(e.get("stage", "")).endswith(":answer"))
    judge_cny = sum(float(e.get("cost_cny", 0) or 0) for e in q_entries
                    if str(e.get("stage", "")).endswith(":judge") and e.get("model") == config.JUDGE_MODEL)
    legacy_judge_cny = sum(float(e.get("cost_cny", 0) or 0) for e in q_entries
                           if "claude" in str(e.get("model", "")))
    total_cny = sum(float(e.get("cost_cny", 0) or 0) for e in q_entries)
    return {
        "question_id": qid,
        "question_type": entry["question_type"],
        "abstention": is_abstention(entry),
        "question": entry["question"],
        "question_date": entry["question_date"],
        "gold_answer": entry["answer"],
        "hypothesis": ans.get("hypothesis", ""),
        "label": j.get("label") if j.get("done") else None,
        "judge_raw_response": j.get("raw_response"),
        "judge_finish_reason": j.get("finish_reason"),
        "judge_model": j.get("model"),
        "judge_usage": j.get("usage"),
        "ingest": {
            "sessions_total": len(entry["haystack_sessions"]),
            "sessions_done": int(ing.get("next", 0)),
            "sessions": [
                {k: s.get(k) for k in ("index", "date", "turns", "message_chars", "ok",
                                       "stop_reason", "cost_usd", "tokens", "elapsed_s")}
                for s in ing.get("sessions", [])
            ],
            "cost_usd": float(ing.get("cost_usd", 0) or 0),
            "cost_cny": round(ingest_cny, 4),
            "tokens": ing.get("tokens") or _empty_tokens(),
        },
        "answer": {
            "cost_usd": float(ans.get("cost_usd", 0) or 0),
            "cost_cny": round(answer_cny, 4),
            "tokens": ans.get("tokens") or _empty_tokens(),
            "elapsed_s": ans.get("elapsed_s"),
        },
        "judge": {
            "cost_usd": float(j.get("cost_usd", 0) or 0),
            "cost_cny": round(judge_cny, 4),
            "tokens": j.get("tokens") or _empty_tokens(),
            "elapsed_s": j.get("elapsed_s"),
        },
        "judge_history": [
            {**h, "cost_usd": float(h.get("cost_usd", 0) or 0)}
            for h in judge_history
        ],
        "judge_history_cost_usd": round(history_cost, 6),
        "legacy_judge_cost_cny": round(legacy_judge_cny, 4),
        "total_cost_usd": round(total_cost, 6),
        "total_cost_cny": round(total_cny, 4),
        "memory": stats,
        "updated_at": state.get("updated_at"),
    }


def write_artifacts(data: list[dict], splits: dict, ledger: BudgetLedger, models: dict) -> dict:
    by_id = {x["question_id"]: x for x in data}
    all_records: list[dict] = []
    counts = {"with_state": 0, "with_hypothesis": 0, "judged": 0}
    errors: list[dict] = []
    for qid in splits["full"]:
        st = load_state(qid)
        if not st:
            continue
        counts["with_state"] += 1
        rec = _record_from_state(by_id[qid], st, ledger)
        if rec is None:
            if st.get("status") == "error":
                errors.append({"question_id": qid, "status": st.get("status"),
                               "error": (st.get("answer") or {}).get("error")})
            continue
        counts["with_hypothesis"] += 1
        if rec["label"] is not None:
            counts["judged"] += 1
        all_records.append(rec)
    all_records.sort(key=lambda r: r["question_id"])

    rec_by_id = {r["question_id"]: r for r in all_records}
    split_summary = {}
    for name in ("smoke", "pilot", "full"):
        ids = splits[name]
        selected = [by_id[q] for q in ids]
        recs = [rec_by_id[q] for q in ids if q in rec_by_id]
        judged = [r for r in recs if r["label"] is not None]
        stage_cost = sum(float(e.get("cost_cny", 0) or 0) for e in ledger.entries
                         if str(e.get("stage", "")).startswith(name + ":"))
        split_summary[name] = {
            "selected": len(ids),
            "selection_by_type": {
                t: sum(1 for x in selected if x["question_type"] == t) for t in TYPE_ORDER
            },
            "selection_abstention": sum(1 for x in selected if is_abstention(x)),
            "with_hypothesis": len(recs),
            "judged": len(judged),
            "coverage_judged": round(len(judged) / len(ids), 4) if ids else None,
            "status": "complete" if len(judged) == len(ids) else ("partial" if judged else "not_started"),
            "note": ("Metrics are computed on the judged subset only; this split is not complete and "
                     "must not be read as a full-set result." if len(judged) != len(ids) else None),
            "metrics": compute_metrics(judged),
            "spent_during_stage_cny": round(stage_cost, 4),
        }
    summary = {
        "updated_at": now(),
        "counts_all": counts,
        "errors": errors,
        "splits": split_summary,
        "budget": ledger.summary(),
    }
    config.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with (config.RESULTS_DIR / "records.jsonl").open("w") as f:
        for r in all_records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    _atomic_json(config.RESULTS_DIR / "summary.json", summary)
    _atomic_json(config.RESULTS_DIR / "manifest.json", _provenance(models, ledger))
    _atomic_json(config.RESULTS_DIR / "cost.json", ledger.summary())
    return summary


def prepare_all() -> tuple[list[dict], dict, BudgetLedger, dict]:
    config.ensure_dirs()
    if not config.DATA_PATH.exists():
        raise RuntimeError(f"dataset missing: {config.DATA_PATH}")
    got = _sha256(config.DATA_PATH)
    if got != config.DATA_SHA256:
        raise RuntimeError(f"dataset sha256 mismatch: {got}")
    models_raw = config.load_model_config()
    models = {m["id"]: m for m in models_raw["providers"][config.PROVIDER]["models"]}
    build_template()
    data = load_dataset()
    splits = prepare_splits(data)
    ledger = BudgetLedger()
    return data, splits, ledger, models


def run_split(split: str, only: set[str] | None = None, workers: int = 1, keep_going: bool = False) -> dict:
    """Run a split under an exclusive process lock.

    BudgetLedger is intentionally in-process only; this lock refuses a second
    concurrent run_eval process so two processes cannot both spend to the cap.
    """
    config.ensure_dirs()
    lock_path = config.WORK_DIR / "run.lock"
    lock_handle = lock_path.open("w")
    try:
        fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_handle.close()
        raise RuntimeError(
            f"another run_eval process already holds {lock_path}; wait for it to exit"
        ) from None
    try:
        lock_handle.write(str(os.getpid()))
        lock_handle.flush()
        return _run_split_locked(split, only=only, workers=workers, keep_going=keep_going)
    finally:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_UN)
        finally:
            lock_handle.close()


def _run_split_locked(split: str, only: set[str] | None = None, workers: int = 1, keep_going: bool = False) -> dict:
    data, splits, ledger, models = prepare_all()
    by_id = {x["question_id"]: x for x in data}
    ids = list(splits[split])
    if only:
        missing = only - set(by_id)
        if missing:
            raise RuntimeError(f"unknown question ids: {sorted(missing)}")
        ids = [q for q in ids if q in only]
    gate = BudgetGate(ledger)
    todo: list[str] = []
    for qid in ids:
        st = load_state(qid)
        if st and st.get("status") == "complete" and st.get("judge", {}).get("done"):
            continue
        todo.append(qid)
    print(f"[run] split={split} selected={len(ids)} todo={len(todo)} workers={workers} "
          f"spent=¥{ledger.total_cny:.4f} remaining_to_stop=¥{gate.remaining_to_stop_cny():.4f}",
          flush=True)
    stop_event = threading.Event()
    outcomes: list[dict] = []

    def task(qid: str) -> dict:
        if stop_event.is_set():
            return {"qid": qid, "outcome": "skipped"}
        if gate.at_stop():
            stop_event.set()
            return {"qid": qid, "outcome": "budget_stopped", "detail": "stop threshold reached"}
        print(f"[start] {qid} {by_id[qid]['question_type']} ...", flush=True)
        t0 = time.monotonic()
        try:
            run_question(by_id[qid], gate=gate, models=models, split=split)
        except BudgetExhausted as exc:
            stop_event.set()
            print(f"[budget] {qid}: {exc}", flush=True)
            return {"qid": qid, "outcome": "budget_stopped", "detail": str(exc)}
        except EvalFailure as exc:
            if not keep_going:
                stop_event.set()
            print(f"[error] {qid}: {exc}", flush=True)
            return {"qid": qid, "outcome": "question_failed", "detail": str(exc)}
        except BaseException as exc:  # keep artifacts consistent on unexpected failure
            stop_event.set()
            traceback.print_exc()
            return {"qid": qid, "outcome": "question_failed", "detail": f"{type(exc).__name__}: {exc}"}
        st = load_state(qid) or {}
        print(f"[done] {qid} status={st.get('status')} label={((st.get('judge') or {}).get('label'))} "
              f"elapsed={time.monotonic()-t0:.1f}s spent=¥{ledger.total_cny:.4f}", flush=True)
        return {"qid": qid, "outcome": "done"}

    if todo:
        n = max(1, min(int(workers), len(todo)))
        with ThreadPoolExecutor(max_workers=n, thread_name_prefix="lme") as ex:
            futures = [ex.submit(task, qid) for qid in todo]
            for fut in as_completed(futures):
                outcomes.append(fut.result())
    else:
        if ids and not gate.at_stop():
            print("[run] no pending questions in this selection", flush=True)
    bad = [o["outcome"] for o in outcomes if o["outcome"] in ("budget_stopped", "question_failed")]
    if "budget_stopped" in bad:
        stop_reason = "budget_stopped"
    elif "question_failed" in bad:
        stop_reason = "question_failed"
    else:
        stop_reason = "completed"
    summary = write_artifacts(data, splits, ledger, models)
    return {"stop_reason": stop_reason, "summary": summary, "ledger": ledger}


def summarize() -> dict:
    data, splits, ledger, models = prepare_all()
    return write_artifacts(data, splits, ledger, models)
