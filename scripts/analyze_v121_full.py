#!/usr/bin/env python3
"""Full 500-question paired A/B comparison and v1.2.1 mechanism telemetry."""
from __future__ import annotations

import argparse
import json
import math
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.metrics import compute_metrics  # noqa: E402

V10_RECORDS = ROOT / "results" / "records.jsonl"
V10_COST = ROOT / "results" / "cost.json"
V121_RECORDS = ROOT / "results" / "v1.2.1_full" / "records.jsonl"
V121_COST = ROOT / "results" / "v1.2.1_full" / "cost.json"
WORK_DIR = ROOT / "work"
OUT_JSON = ROOT / "results" / "v1.2.1_full" / "ab_comparison_full.json"

TYPE_ORDER = [
    "single-session-user",
    "single-session-preference",
    "single-session-assistant",
    "multi-session",
    "temporal-reasoning",
    "knowledge-update",
]

# Official Volcengine Ark off-peak list prices (CNY / 1M tokens) for rate-normalized comparison.
OFFPEAK_DS = {"input": 1.00, "cacheRead": 0.02, "output": 4.00, "cacheWrite": 0.0}
FLAT_GLM = {"input": 8.00, "cacheRead": 2.00, "output": 28.00, "cacheWrite": 0.0}


def offpeak_cny(tokens: dict, rates: dict) -> float:
    return sum(
        int(tokens.get(k, 0) or 0) * rates[k]
        for k in ("input", "cacheRead", "output", "cacheWrite")
    ) / 1_000_000


def percentile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    idx = (len(s) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(s) - 1)
    frac = idx - lo
    return round(s[lo] * (1 - frac) + s[hi] * frac, 3)


def mcnemar_test(gains: int, regressions: int) -> dict:
    """Exact two-sided binomial McNemar test plus continuity-corrected chi-square."""
    b = gains
    c = regressions
    n = b + c
    if n == 0:
        return {
            "discordant_n": 0,
            "gains": b,
            "regressions": c,
            "exact_p_two_sided": 1.0,
            "chi2_cc": 0.0,
            "chi2_cc_p": 1.0,
        }
    k = min(b, c)
    # Exact two-sided p-value: 2 * sum_{i=0..k} C(n, i) * 0.5^n, capped at 1.0
    tail = sum(math.comb(n, i) for i in range(k + 1)) * (0.5 ** n)
    exact_p = min(1.0, 2.0 * tail)
    # Continuity-corrected chi-square (df=1): p = erfc(sqrt(chi2 / 2))
    diff = abs(b - c)
    chi2_cc = ((max(0.0, diff - 1.0)) ** 2) / n
    chi2_cc_p = math.erfc(math.sqrt(chi2_cc / 2.0))
    return {
        "discordant_n": n,
        "gains": b,
        "regressions": c,
        "exact_p_two_sided": round(exact_p, 6),
        "chi2_cc": round(chi2_cc, 4),
        "chi2_cc_p": round(chi2_cc_p, 6),
    }


def parse_memory_ctx_query_cmds(cmd: str) -> list[list[str]]:
    """Extract memory-ctx.sh / memory_ctx.py query invocations from a bash command string."""
    out: list[list[str]] = []
    for seg in re.split(r"(?:&&|\|\||;|\n)", cmd):
        if "memory-ctx.sh" not in seg and "memory_ctx.py" not in seg:
            continue
        seg_clean = re.split(r"\||2>&1|>/dev/null", seg)[0].strip()
        try:
            toks = shlex.split(seg_clean)
        except ValueError:
            toks = seg_clean.split()
        idx = None
        for i, tok in enumerate(toks):
            if tok.endswith("memory-ctx.sh") or tok.endswith("memory_ctx.py"):
                idx = i
                break
        if idx is None or idx + 1 >= len(toks):
            continue
        if toks[idx + 1] == "query":
            out.append(toks[idx + 2 :])
    return out


def extract_query_terms_and_flags(qargs: list[str]) -> tuple[list[str], set[str]]:
    terms: list[str] = []
    flags: set[str] = set()
    value_flags = {"--type", "--project", "--person", "--since", "--until", "--limit", "--expand"}
    i = 0
    while i < len(qargs):
        tok = qargs[i]
        if tok.startswith("--"):
            if "=" in tok:
                flags.add(tok.split("=", 1)[0])
            else:
                flags.add(tok)
                if tok in value_flags and i + 1 < len(qargs):
                    i += 1
        else:
            terms.append(tok)
        i += 1
    return terms, flags


def parse_query_stdout(stdout: str, flags: set[str]) -> dict:
    expanded = re.findall(r"^=== \[([^\]]+)\]", stdout, re.M)
    has_additional = "--- Additional candidates (L1 summaries) ---" in stdout
    add_part = (
        stdout.split("--- Additional candidates (L1 summaries) ---", 1)[1]
        if has_additional
        else stdout
    )
    extra_l1 = re.findall(r"^- ([a-z0-9-]+) \[", add_part, re.M)
    timeline_rows = re.findall(r"^- \[\d{4}-\d{2}(?:-\d{2})?\] ", stdout, re.M)
    no_match = (
        "No matching durable memory found" in stdout
        or (len(expanded) == 0 and len(extra_l1) == 0 and len(timeline_rows) == 0)
    )
    has_cold_tip_non_empty = "matching cold-archive session note(s) in `sessions/`" in stdout
    has_cold_tip_empty_fallback = "cold-archive session note(s) exist under `sessions/`" in stdout
    has_cold_tip = has_cold_tip_non_empty or has_cold_tip_empty_fallback
    top1_auto_expanded = (
        len(expanded) == 1
        and has_additional
        and "--expand" not in flags
        and "--timeline" not in flags
    )
    return {
        "expanded_count": len(expanded),
        "extra_l1_count": len(extra_l1),
        "timeline_count": len(timeline_rows),
        "top1_auto_expanded": top1_auto_expanded,
        "no_match": no_match,
        "has_cold_tip": has_cold_tip,
        "tip_on_non_empty_hit": has_cold_tip_non_empty,
        "tip_on_empty_fallback": has_cold_tip_empty_fallback,
    }


def analyze_events_for_question(qid: str, question_date: str = "", run_health: bool = True) -> dict:
    ev_dir = WORK_DIR / "questions" / qid / "events"
    sandbox = WORK_DIR / "sandboxes" / qid / "memory"

    # Snapshot pre-existing cache state BEFORE any read-only query replay or health run
    sb_info: dict = {}
    had_index_cache_before = False
    had_sync_cache_before = False
    if sandbox.exists():
        idx_p = sandbox / "INDEX.md"
        rad_p = sandbox / "moc" / "radar.md"
        cache_idx = sandbox / ".git" / "memory-ctx-index.json"
        cache_sync = sandbox / ".git" / "memory-ctx-sync.json"
        had_index_cache_before = cache_idx.exists()
        had_sync_cache_before = cache_sync.exists()
        sb_info["index_bytes"] = idx_p.stat().st_size if idx_p.exists() else 0
        sb_info["index_lines"] = len(idx_p.read_text(errors="replace").splitlines()) if idx_p.exists() else 0
        sb_info["radar_bytes"] = rad_p.stat().st_size if rad_p.exists() else 0
        sb_info["radar_lines"] = len(rad_p.read_text(errors="replace").splitlines()) if rad_p.exists() else 0
        sb_info["has_index_cache"] = had_index_cache_before
        sb_info["has_sync_cache"] = had_sync_cache_before
        if had_index_cache_before:
            try:
                cdata = json.loads(cache_idx.read_text())
                sb_info["cache_files_count"] = len(cdata.get("files") or {})
                sb_info["cache_bytes"] = cache_idx.stat().st_size
            except Exception:
                sb_info["cache_files_count"] = None

    ingest_stats = {
        "sessions_files": 0,
        "batch_calls": 0,
        "batch_ok": 0,
        "batch_err": 0,
        "batch_guard_blocked": 0,
        "batch_fw_err": 0,
        "batch_err_reasons": Counter(),
        "upsert_calls": 0,
        "upsert_ok": 0,
        "session_cli_calls": 0,
        "archive_calls": 0,
        "verify_calls": 0,
        "manual_commit_calls": 0,
        "manual_write_edit_calls": 0,
        "manual_write_edit_executed": 0,
        "ctx_calls": 0,
        "ctx_cache_building_ok": False,
        "guard_blocks": 0,
        "tool_calls_total": 0,
        "tool_calls_executed": 0,
    }
    answer_stats = {
        "tool_calls_total": 0,
        "used_memory_ctx": False,
        "used_memory_ctx_query": False,
        "used_include_sessions": False,
        "used_timeline": False,
        "used_since_until": False,
        "used_all_flag": False,
        "used_index_md": False,
        "used_grep_rg": False,
        "triggered_cold_tip": False,
        "triggered_cold_tip_non_empty": False,
        "triggered_cold_tip_empty_fallback": False,
        "followed_up_sessions_after_tip": False,
        "query_invocations": [],
        "guard_blocks": 0,
        "tool_sequence": [],
    }

    try:
        if ev_dir.exists():
            for fp in sorted(ev_dir.glob("*.jsonl")):
                is_answer = fp.name == "answer.jsonl"
                if not is_answer:
                    ingest_stats["sessions_files"] += 1
                starts: dict[str, dict] = {}
                start_order: list[str] = []
                ends: dict[str, dict] = {}
                for line in fp.read_text(errors="replace").splitlines():
                    if not line.strip():
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    t = rec.get("type")
                    if t == "tool_execution_start":
                        cid = str(rec.get("toolCallId"))
                        starts[cid] = rec
                        start_order.append(cid)
                    elif t == "tool_execution_end":
                        ends[str(rec.get("toolCallId"))] = rec

                seen_tip_in_answer = False
                for cid in start_order:
                    st = starts[cid]
                    end = ends.get(cid, {})
                    is_err = bool(end.get("isError"))
                    rtxt = str(end.get("resultText", ""))
                    is_guard = is_err and "Evaluation sandbox" in rtxt
                    tool = str(st.get("toolName", ""))
                    args = st.get("args") or {}
                    cmd = str(args.get("command", "")) if tool == "bash" else ""
                    path_arg = str(args.get("path", "")) if tool in ("read", "write", "edit") else ""

                    if not is_answer:
                        ingest_stats["tool_calls_total"] += 1
                        if is_guard:
                            ingest_stats["guard_blocks"] += 1
                        else:
                            ingest_stats["tool_calls_executed"] += 1
                        if tool in ("write", "edit"):
                            ingest_stats["manual_write_edit_calls"] += 1
                            if not is_guard:
                                ingest_stats["manual_write_edit_executed"] += 1
                        elif tool == "bash":
                            if "memory-write.sh batch" in cmd or "memory_write.py batch" in cmd:
                                ingest_stats["batch_calls"] += 1
                                if is_err:
                                    ingest_stats["batch_err"] += 1
                                    if is_guard:
                                        ingest_stats["batch_guard_blocked"] += 1
                                    else:
                                        ingest_stats["batch_fw_err"] += 1
                                    first_err = next(
                                        (l.strip() for l in rtxt.splitlines() if "error" in l.lower()),
                                        rtxt[:120].strip(),
                                    )
                                    ingest_stats["batch_err_reasons"][first_err[:100]] += 1
                                else:
                                    ingest_stats["batch_ok"] += 1
                            elif "memory-write.sh upsert" in cmd or "memory_write.py upsert" in cmd:
                                ingest_stats["upsert_calls"] += 1
                                if not is_err:
                                    ingest_stats["upsert_ok"] += 1
                            elif "memory-write.sh session" in cmd or "memory_write.py session" in cmd:
                                ingest_stats["session_cli_calls"] += 1
                            elif "memory-write.sh archive" in cmd or "memory_write.py archive" in cmd:
                                ingest_stats["archive_calls"] += 1
                            elif "memory-write.sh verify" in cmd or "memory_write.py verify" in cmd:
                                ingest_stats["verify_calls"] += 1
                            if "memory-commit.sh" in cmd or "memory_commit.py" in cmd:
                                ingest_stats["manual_commit_calls"] += 1
                            if "memory-ctx.sh" in cmd or "memory_ctx.py" in cmd:
                                ingest_stats["ctx_calls"] += 1
                                if (not is_err) and any(s in cmd for s in (" query", " stale", " health")):
                                    ingest_stats["ctx_cache_building_ok"] = True
                    else:
                        answer_stats["tool_calls_total"] += 1
                        if is_guard:
                            answer_stats["guard_blocks"] += 1
                        answer_stats["tool_sequence"].append(
                            f"{tool}:{path_arg[:80] if path_arg else cmd.splitlines()[0][:120]}"
                        )
                        if seen_tip_in_answer:
                            if "--include-sessions" in cmd or "sessions/" in cmd or "sessions/" in path_arg:
                                answer_stats["followed_up_sessions_after_tip"] = True
                        if "INDEX.md" in cmd or path_arg.endswith("INDEX.md"):
                            answer_stats["used_index_md"] = True
                        if tool == "bash":
                            if re.search(r"\b(grep|rg)\b", cmd):
                                answer_stats["used_grep_rg"] = True
                            if "memory-ctx.sh" in cmd or "memory_ctx.py" in cmd:
                                answer_stats["used_memory_ctx"] = True
                                qcmds = parse_memory_ctx_query_cmds(cmd)
                                for qi_idx, qargs in enumerate(qcmds):
                                    answer_stats["used_memory_ctx_query"] = True
                                    terms, flags = extract_query_terms_and_flags(qargs)
                                    if "--include-sessions" in flags:
                                        answer_stats["used_include_sessions"] = True
                                    if "--timeline" in flags:
                                        answer_stats["used_timeline"] = True
                                    if "--since" in flags or "--until" in flags:
                                        answer_stats["used_since_until"] = True
                                    if "--all" in flags:
                                        answer_stats["used_all_flag"] = True
                                    qinfo = {
                                        "args": qargs,
                                        "terms": terms,
                                        "n_terms": len(terms),
                                        "term_words": sum(len(t.split()) for t in terms),
                                        "flags": sorted(flags),
                                        "duration_ms": end.get("durationMs"),
                                        "is_error": is_err,
                                        "chained_multi_query": len(qcmds) > 1,
                                    }
                                    if not is_err and sandbox.exists():
                                        try:
                                            t_q0 = time.monotonic()
                                            qproc = subprocess.run(
                                                ["python3", "scripts/memory_ctx.py", "query", *qargs],
                                                cwd=str(sandbox),
                                                text=True,
                                                capture_output=True,
                                                timeout=20,
                                            )
                                            qinfo["replay_ms"] = round((time.monotonic() - t_q0) * 1000, 1)
                                            parsed = parse_query_stdout(qproc.stdout, flags)
                                            qinfo.update(parsed)
                                            if parsed["has_cold_tip"]:
                                                answer_stats["triggered_cold_tip"] = True
                                                seen_tip_in_answer = True
                                            if parsed["tip_on_non_empty_hit"]:
                                                answer_stats["triggered_cold_tip_non_empty"] = True
                                            if parsed["tip_on_empty_fallback"]:
                                                answer_stats["triggered_cold_tip_empty_fallback"] = True
                                        except Exception:
                                            pass
                                    answer_stats["query_invocations"].append(qinfo)

        # Run read-only PA gardener health check at the question's own date
        if sandbox.exists() and run_health:
            as_of_arg: list[str] = []
            m_date = re.match(r"(\d{4})[/-](\d{2})[/-](\d{2})", question_date or "")
            if m_date:
                as_of_arg = ["--as-of", f"{m_date.group(1)}-{m_date.group(2)}-{m_date.group(3)}"]
            t0 = time.monotonic()
            hproc = subprocess.run(
                ["python3", "scripts/memory_ctx.py", "health", "--json", *as_of_arg],
                cwd=str(sandbox),
                text=True,
                capture_output=True,
                timeout=30,
            )
            sb_info["health_wall_ms"] = round((time.monotonic() - t0) * 1000, 1)
            if hproc.returncode == 0:
                try:
                    hdata = json.loads(hproc.stdout)
                    sb_info["health_scan_ms"] = hdata.get("scan_ms")
                    sb_info["health_healthy"] = bool(hdata.get("healthy"))
                    sess_arch = hdata.get("sessions_archive") or {}
                    sb_info["health_summary"] = {
                        "healthy": bool(hdata.get("healthy")),
                        "total_active": int(hdata.get("total_active", 0) or 0),
                        "stale_total": int(hdata.get("stale_total", 0) or 0),
                        "duplicates": len(hdata.get("duplicates") or []),
                        "pin_overflow": len(hdata.get("pin_overflow") or []),
                        "bloated_projects": len(hdata.get("bloated_projects") or []),
                        "sessions_archive_files": int(sess_arch.get("files", 0) or 0),
                        "sessions_archive_bytes": int(sess_arch.get("bytes", 0) or 0),
                        "sessions_archive_old_files": int(sess_arch.get("old_files", 0) or 0),
                    }
                except Exception:
                    sb_info["health_summary"] = None
    finally:
        # Always restore absence of cache files regardless of run_health flag
        if sandbox.exists():
            if not had_index_cache_before:
                (sandbox / ".git" / "memory-ctx-index.json").unlink(missing_ok=True)
            if not had_sync_cache_before:
                (sandbox / ".git" / "memory-ctx-sync.json").unlink(missing_ok=True)

    ingest_stats["batch_err_reasons"] = dict(ingest_stats["batch_err_reasons"])
    return {"ingest": ingest_stats, "answer": answer_stats, "sandbox": sb_info}


def benchmark_cache_cold_vs_warm(qids: list[str], sample_n: int = 30) -> dict:
    """Copy a deterministic sample of sandboxes to temp dirs and measure cold vs warm speed.

    Measures both:
    - End-to-end CLI `memory_ctx.py query` (includes ~45ms Python interpreter startup)
    - Pure in-process `load_entries_with_cache(include_sessions=True)` (cold index build vs warm JSON hit)
    Never mutates work/sandboxes/.
    """
    candidates = [
        q for q in qids
        if (WORK_DIR / "sandboxes" / q / "memory" / ".git" / "memory-ctx-index.json").exists()
    ]
    if not candidates:
        return {"sample_n": 0}
    step = max(1, len(candidates) // sample_n)
    picked = candidates[::step][:sample_n]

    cli_cold_ms: list[float] = []
    cli_warm_ms: list[float] = []
    inproc_cold_ms: list[float] = []
    inproc_warm_ms: list[float] = []

    bench_code = (
        "import sys, time, pathlib; sys.path.insert(0, 'scripts'); "
        "import memory_ctx as mc; "
        "c = pathlib.Path('.git/memory-ctx-index.json'); "
        "c.unlink(missing_ok=True); "
        "t0 = time.perf_counter(); mc.load_entries_with_cache(include_sessions=True); t1 = time.perf_counter(); "
        "mc.load_entries_with_cache(include_sessions=True); t2 = time.perf_counter(); "
        "print(f'{(t1-t0)*1000:.2f} {(t2-t1)*1000:.2f}')"
    )

    with tempfile.TemporaryDirectory(prefix="lme_cache_bench_") as td:
        td_path = Path(td)
        for qid in picked:
            src = WORK_DIR / "sandboxes" / qid / "memory"
            dst = td_path / qid
            shutil.copytree(src, dst, symlinks=True)
            # Warm OS page cache first
            for p in dst.rglob("*.md"):
                p.read_bytes()
            cache_file = dst / ".git" / "memory-ctx-index.json"
            cache_file.unlink(missing_ok=True)
            # CLI Cold run
            t0 = time.perf_counter()
            subprocess.run(
                ["python3", "scripts/memory_ctx.py", "query", "user", "--include-sessions"],
                cwd=str(dst), text=True, capture_output=True, timeout=30,
            )
            cli_cold_ms.append((time.perf_counter() - t0) * 1000)
            # CLI Warm run
            t1 = time.perf_counter()
            subprocess.run(
                ["python3", "scripts/memory_ctx.py", "query", "user", "--include-sessions"],
                cwd=str(dst), text=True, capture_output=True, timeout=30,
            )
            cli_warm_ms.append((time.perf_counter() - t1) * 1000)
            # In-process pure index load cold vs warm
            bp = subprocess.run(
                ["python3", "-c", bench_code],
                cwd=str(dst), text=True, capture_output=True, timeout=30,
            )
            if bp.returncode == 0 and len(bp.stdout.strip().split()) == 2:
                ic, iw = map(float, bp.stdout.strip().split())
                inproc_cold_ms.append(ic)
                inproc_warm_ms.append(iw)
            shutil.rmtree(dst, ignore_errors=True)

    cc_med = statistics.median(cli_cold_ms)
    cw_med = statistics.median(cli_warm_ms)
    ic_med = statistics.median(inproc_cold_ms) if inproc_cold_ms else 0.0
    iw_med = statistics.median(inproc_warm_ms) if inproc_warm_ms else 0.0
    return {
        "sample_n": len(picked),
        "sample_qids": picked,
        "cli_cold_ms_median": round(cc_med, 1),
        "cli_warm_ms_median": round(cw_med, 1),
        "cli_speedup_ratio": round(cc_med / cw_med, 2) if cw_med > 0 else None,
        "inproc_load_cold_ms_median": round(ic_med, 1),
        "inproc_load_warm_ms_median": round(iw_med, 1),
        "inproc_load_speedup_ratio": round(ic_med / iw_med, 2) if iw_med > 0 else None,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Full 500-question v1.2.1 vs v1.0 paired A/B analyzer")
    ap.add_argument("--workers", type=int, default=12, help="Parallel workers for event/health scan")
    ap.add_argument("--cache-bench-n", type=int, default=30, help="Sample size for cold vs warm cache benchmark")
    ap.add_argument("--out", default=str(OUT_JSON), help="Output JSON path")
    args = ap.parse_args()

    v10_list = [json.loads(l) for l in V10_RECORDS.read_text().splitlines() if l.strip()]
    v121_list = [json.loads(l) for l in V121_RECORDS.read_text().splitlines() if l.strip()]
    v10 = {r["question_id"]: r for r in v10_list}
    v121 = {r["question_id"]: r for r in v121_list}

    assert len(v10) == 500, f"expected 500 v1.0 records, got {len(v10)}"
    assert len(v121) == 500, f"expected 500 v1.2.1 records, got {len(v121)}"
    assert set(v10.keys()) == set(v121.keys()), "question_id sets do not match between v1.0 and v1.2.1"

    qids = sorted(v10.keys())
    ev_by_qid: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(analyze_events_for_question, q, v121[q].get("question_date", ""), True): q for q in qids}
        for fut in as_completed(futs):
            q = futs[fut]
            ev_by_qid[q] = fut.result()

    paired: list[dict] = []
    v10_sess_elapsed: list[float] = []
    v121_sess_elapsed: list[float] = []
    v10_ans_elapsed: list[float] = []
    v121_ans_elapsed: list[float] = []

    tok_totals = {
        "v10_ingest": Counter(), "v121_ingest": Counter(),
        "v10_answer": Counter(), "v121_answer": Counter(),
        "v10_judge": Counter(), "v121_judge": Counter(),
    }
    cost_totals = {
        "v10_actual_cny": 0.0, "v121_actual_cny": 0.0,
        "v10_ingest_actual_cny": 0.0, "v121_ingest_actual_cny": 0.0,
        "v10_answer_actual_cny": 0.0, "v121_answer_actual_cny": 0.0,
        "v10_judge_actual_cny": 0.0, "v121_judge_actual_cny": 0.0,
        "v10_offpeak_cny": 0.0, "v121_offpeak_cny": 0.0,
        "v10_ingest_offpeak_cny": 0.0, "v121_ingest_offpeak_cny": 0.0,
        "v10_answer_offpeak_cny": 0.0, "v121_answer_offpeak_cny": 0.0,
        "v10_judge_offpeak_cny": 0.0, "v121_judge_offpeak_cny": 0.0,
    }

    mech = {
        "batch_calls": 0, "batch_ok": 0, "batch_err": 0,
        "batch_guard_blocked": 0, "batch_fw_err": 0,
        "batch_err_reasons": Counter(),
        "upsert_calls": 0, "upsert_ok": 0, "session_cli_calls": 0,
        "archive_calls": 0, "verify_calls": 0,
        "manual_commit_calls": 0, "manual_write_edit_calls": 0,
        "manual_write_edit_executed": 0,
        "ingest_tool_calls": 0, "ingest_tool_calls_executed": 0, "answer_tool_calls": 0,
        "ingest_guard_blocks": 0, "answer_guard_blocks": 0,
        "q_with_index_cache": 0, "q_with_sync_cache": 0,
        "q_runtime_cache_invoked": 0,
        "q_used_memory_ctx": 0, "q_used_memory_ctx_query": 0,
        "q_used_include_sessions": 0, "q_used_timeline": 0,
        "q_used_since_until": 0, "q_used_all_flag": 0,
        "q_used_index_md": 0, "q_used_grep_rg": 0,
        "q_triggered_cold_tip": 0, "q_triggered_cold_tip_non_empty": 0,
        "q_triggered_cold_tip_empty_fallback": 0,
        "q_followed_up_sessions_after_tip": 0,
        "total_queries": 0, "queries_ok": 0,
        "queries_without_include_sessions": 0,
        "queries_with_cold_tip": 0,
        "queries_with_cold_tip_non_empty": 0,
        "queries_with_cold_tip_empty_fallback": 0,
        "top1_auto_expanded_queries": 0, "q_with_top1_expand": 0,
        "query_no_match": 0,
        "query_term_word_buckets": Counter(),
        "query_duration_ms": [],
        "index_bytes": [], "index_lines": [],
        "radar_bytes": [], "radar_lines": [],
        "health_ms": [],
        "health_agg": Counter(),
        "health_clean_q": 0,
        "health_parsed_q": 0,
        "v10_mem_files": [], "v121_mem_files": [],
        "v121_session_notes": [], "q_with_session_notes": 0,
        "v10_commits": [], "v121_commits": [],
    }

    for qid in qids:
        a = v10[qid]
        b = v121[qid]
        ev = ev_by_qid[qid]

        a_ing_s = [float(s["elapsed_s"]) for s in a["ingest"]["sessions"] if s.get("elapsed_s") is not None]
        b_ing_s = [float(s["elapsed_s"]) for s in b["ingest"]["sessions"] if s.get("elapsed_s") is not None]
        v10_sess_elapsed.extend(a_ing_s)
        v121_sess_elapsed.extend(b_ing_s)
        if a["answer"].get("elapsed_s") is not None:
            v10_ans_elapsed.append(float(a["answer"]["elapsed_s"]))
        if b["answer"].get("elapsed_s") is not None:
            v121_ans_elapsed.append(float(b["answer"]["elapsed_s"]))

        for k in ("input", "output", "cacheRead", "cacheWrite", "total"):
            tok_totals["v10_ingest"][k] += int(a["ingest"]["tokens"].get(k, 0) or 0)
            tok_totals["v121_ingest"][k] += int(b["ingest"]["tokens"].get(k, 0) or 0)
            tok_totals["v10_answer"][k] += int(a["answer"]["tokens"].get(k, 0) or 0)
            tok_totals["v121_answer"][k] += int(b["answer"]["tokens"].get(k, 0) or 0)
            tok_totals["v10_judge"][k] += int(a["judge"]["tokens"].get(k, 0) or 0)
            tok_totals["v121_judge"][k] += int(b["judge"]["tokens"].get(k, 0) or 0)

        a_ing_cny = float(a["ingest"]["cost_cny"])
        b_ing_cny = float(b["ingest"]["cost_cny"])
        a_ans_cny = float(a["answer"]["cost_cny"])
        b_ans_cny = float(b["answer"]["cost_cny"])
        a_jdg_cny = float(a["judge"]["cost_cny"])
        b_jdg_cny = float(b["judge"]["cost_cny"])

        cost_totals["v10_ingest_actual_cny"] += a_ing_cny
        cost_totals["v121_ingest_actual_cny"] += b_ing_cny
        cost_totals["v10_answer_actual_cny"] += a_ans_cny
        cost_totals["v121_answer_actual_cny"] += b_ans_cny
        cost_totals["v10_judge_actual_cny"] += a_jdg_cny
        cost_totals["v121_judge_actual_cny"] += b_jdg_cny
        cost_totals["v10_actual_cny"] += a_ing_cny + a_ans_cny + a_jdg_cny
        cost_totals["v121_actual_cny"] += b_ing_cny + b_ans_cny + b_jdg_cny

        a_ing_op = offpeak_cny(a["ingest"]["tokens"], OFFPEAK_DS)
        b_ing_op = offpeak_cny(b["ingest"]["tokens"], OFFPEAK_DS)
        a_ans_op = offpeak_cny(a["answer"]["tokens"], OFFPEAK_DS)
        b_ans_op = offpeak_cny(b["answer"]["tokens"], OFFPEAK_DS)
        a_jdg_op = offpeak_cny(a["judge"]["tokens"], FLAT_GLM)
        b_jdg_op = offpeak_cny(b["judge"]["tokens"], FLAT_GLM)

        cost_totals["v10_ingest_offpeak_cny"] += a_ing_op
        cost_totals["v121_ingest_offpeak_cny"] += b_ing_op
        cost_totals["v10_answer_offpeak_cny"] += a_ans_op
        cost_totals["v121_answer_offpeak_cny"] += b_ans_op
        cost_totals["v10_judge_offpeak_cny"] += a_jdg_op
        cost_totals["v121_judge_offpeak_cny"] += b_jdg_op
        cost_totals["v10_offpeak_cny"] += a_ing_op + a_ans_op + a_jdg_op
        cost_totals["v121_offpeak_cny"] += b_ing_op + b_ans_op + b_jdg_op

        ing_ev = ev["ingest"]
        ans_ev = ev["answer"]
        sb_ev = ev["sandbox"]

        mech["batch_calls"] += ing_ev["batch_calls"]
        mech["batch_ok"] += ing_ev["batch_ok"]
        mech["batch_err"] += ing_ev["batch_err"]
        mech["batch_guard_blocked"] += ing_ev["batch_guard_blocked"]
        mech["batch_fw_err"] += ing_ev["batch_fw_err"]
        for rsn, cnt in ing_ev["batch_err_reasons"].items():
            mech["batch_err_reasons"][rsn] += cnt
        mech["upsert_calls"] += ing_ev["upsert_calls"]
        mech["upsert_ok"] += ing_ev["upsert_ok"]
        mech["session_cli_calls"] += ing_ev["session_cli_calls"]
        mech["archive_calls"] += ing_ev["archive_calls"]
        mech["verify_calls"] += ing_ev["verify_calls"]
        mech["manual_commit_calls"] += ing_ev["manual_commit_calls"]
        mech["manual_write_edit_calls"] += ing_ev["manual_write_edit_calls"]
        mech["manual_write_edit_executed"] += ing_ev["manual_write_edit_executed"]
        mech["ingest_tool_calls"] += ing_ev["tool_calls_total"]
        mech["ingest_tool_calls_executed"] += ing_ev["tool_calls_executed"]
        mech["answer_tool_calls"] += ans_ev["tool_calls_total"]
        mech["ingest_guard_blocks"] += ing_ev["guard_blocks"]
        mech["answer_guard_blocks"] += ans_ev["guard_blocks"]

        if sb_ev.get("has_index_cache"):
            mech["q_with_index_cache"] += 1
        if sb_ev.get("has_sync_cache"):
            mech["q_with_sync_cache"] += 1
        if ing_ev.get("ctx_cache_building_ok") or any(not qi.get("is_error") for qi in ans_ev["query_invocations"]):
            mech["q_runtime_cache_invoked"] += 1
        if sb_ev.get("index_bytes") is not None:
            mech["index_bytes"].append(sb_ev["index_bytes"])
            mech["index_lines"].append(sb_ev["index_lines"])
        if sb_ev.get("radar_bytes") is not None:
            mech["radar_bytes"].append(sb_ev["radar_bytes"])
            mech["radar_lines"].append(sb_ev["radar_lines"])
        if sb_ev.get("health_scan_ms") is not None:
            mech["health_ms"].append(float(sb_ev["health_scan_ms"]))
        hs = sb_ev.get("health_summary")
        if isinstance(hs, dict):
            mech["health_parsed_q"] += 1
            if hs.get("healthy"):
                mech["health_clean_q"] += 1
            for hk in (
                "stale_total",
                "duplicates",
                "pin_overflow",
                "bloated_projects",
                "sessions_archive_files",
                "sessions_archive_old_files",
            ):
                mech["health_agg"][hk] += int(hs.get(hk, 0) or 0)
                if int(hs.get(hk, 0) or 0) > 0:
                    mech["health_agg"][f"q_with_{hk}"] += 1

        mech["v10_mem_files"].append(a["memory"]["memory_files"])
        mech["v121_mem_files"].append(b["memory"]["memory_files"])
        sn = b["memory"].get("session_notes", 0)
        mech["v121_session_notes"].append(sn)
        if sn > 0:
            mech["q_with_session_notes"] += 1
        if a["memory"].get("commits") is not None:
            mech["v10_commits"].append(a["memory"]["commits"])
        if b["memory"].get("commits") is not None:
            mech["v121_commits"].append(b["memory"]["commits"])

        if ans_ev["used_memory_ctx"]:
            mech["q_used_memory_ctx"] += 1
        if ans_ev["used_memory_ctx_query"]:
            mech["q_used_memory_ctx_query"] += 1
        if ans_ev["used_include_sessions"]:
            mech["q_used_include_sessions"] += 1
        if ans_ev["used_timeline"]:
            mech["q_used_timeline"] += 1
        if ans_ev["used_since_until"]:
            mech["q_used_since_until"] += 1
        if ans_ev["used_all_flag"]:
            mech["q_used_all_flag"] += 1
        if ans_ev["used_index_md"]:
            mech["q_used_index_md"] += 1
        if ans_ev["used_grep_rg"]:
            mech["q_used_grep_rg"] += 1
        if ans_ev["triggered_cold_tip"]:
            mech["q_triggered_cold_tip"] += 1
        if ans_ev["triggered_cold_tip_non_empty"]:
            mech["q_triggered_cold_tip_non_empty"] += 1
        if ans_ev["triggered_cold_tip_empty_fallback"]:
            mech["q_triggered_cold_tip_empty_fallback"] += 1
        if ans_ev["followed_up_sessions_after_tip"]:
            mech["q_followed_up_sessions_after_tip"] += 1

        had_top1 = False
        for qi in ans_ev["query_invocations"]:
            mech["total_queries"] += 1
            if not qi.get("is_error"):
                mech["queries_ok"] += 1
                if "--include-sessions" not in (qi.get("flags") or []):
                    mech["queries_without_include_sessions"] += 1
                if qi.get("has_cold_tip"):
                    mech["queries_with_cold_tip"] += 1
                if qi.get("tip_on_non_empty_hit"):
                    mech["queries_with_cold_tip_non_empty"] += 1
                if qi.get("tip_on_empty_fallback"):
                    mech["queries_with_cold_tip_empty_fallback"] += 1
            if qi.get("top1_auto_expanded"):
                mech["top1_auto_expanded_queries"] += 1
                had_top1 = True
            if qi.get("no_match"):
                mech["query_no_match"] += 1
            if qi.get("duration_ms") is not None:
                mech["query_duration_ms"].append(float(qi["duration_ms"]))
            w = qi.get("term_words", 0)
            if w == 0:
                mech["query_term_word_buckets"]["0_filter_only"] += 1
            elif w == 1:
                mech["query_term_word_buckets"]["1_word"] += 1
            elif 2 <= w <= 4:
                mech["query_term_word_buckets"]["2_to_4_words"] += 1
            else:
                mech["query_term_word_buckets"]["5plus_words"] += 1
        if had_top1:
            mech["q_with_top1_expand"] += 1

        outcome = (
            "both_ok" if (a["label"] and b["label"]) else
            "gain" if (not a["label"] and b["label"]) else
            "regress" if (a["label"] and not b["label"]) else
            "both_wrong"
        )
        paired.append({
            "question_id": qid,
            "question_type": a["question_type"],
            "abstention": a["abstention"],
            "question": a["question"],
            "question_date": a["question_date"],
            "gold_answer": a["gold_answer"],
            "v10_label": a["label"],
            "v121_label": b["label"],
            "outcome": outcome,
            "v10_hypothesis": a["hypothesis"],
            "v121_hypothesis": b["hypothesis"],
            "v10_ingest_cny": round(a_ing_cny, 4),
            "v121_ingest_cny": round(b_ing_cny, 4),
            "v10_ingest_offpeak_cny": round(a_ing_op, 4),
            "v121_ingest_offpeak_cny": round(b_ing_op, 4),
            "v10_answer_cny": round(a_ans_cny, 4),
            "v121_answer_cny": round(b_ans_cny, 4),
            "v10_ingest_s": round(sum(a_ing_s), 1),
            "v121_ingest_s": round(sum(b_ing_s), 1),
            "v10_answer_s": a["answer"].get("elapsed_s"),
            "v121_answer_s": b["answer"].get("elapsed_s"),
            "sessions_total": a["ingest"]["sessions_total"],
            "v10_mem_files": a["memory"]["memory_files"],
            "v121_mem_files": b["memory"]["memory_files"],
            "v121_session_notes": sn,
            "v10_commits": a["memory"].get("commits"),
            "v121_commits": b["memory"].get("commits"),
            "answer_telemetry": {
                "tool_calls_total": ans_ev["tool_calls_total"],
                "used_memory_ctx_query": ans_ev["used_memory_ctx_query"],
                "used_include_sessions": ans_ev["used_include_sessions"],
                "used_timeline": ans_ev["used_timeline"],
                "triggered_cold_tip": ans_ev["triggered_cold_tip"],
                "triggered_cold_tip_non_empty": ans_ev["triggered_cold_tip_non_empty"],
                "followed_up_sessions_after_tip": ans_ev["followed_up_sessions_after_tip"],
                "n_queries": len(ans_ev["query_invocations"]),
            },
            "ingest_telemetry": {
                "batch_calls": ing_ev["batch_calls"],
                "batch_ok": ing_ev["batch_ok"],
                "batch_guard_blocked": ing_ev["batch_guard_blocked"],
                "batch_fw_err": ing_ev["batch_fw_err"],
                "tool_calls_total": ing_ev["tool_calls_total"],
            },
        })

    def summarize_subset(items: list[dict]) -> dict:
        n = len(items)
        v10_ok = sum(1 for x in items if x["v10_label"])
        v121_ok = sum(1 for x in items if x["v121_label"])
        both_ok = sum(1 for x in items if x["outcome"] == "both_ok")
        both_wrong = sum(1 for x in items if x["outcome"] == "both_wrong")
        gains = [x["question_id"] for x in items if x["outcome"] == "gain"]
        regs = [x["question_id"] for x in items if x["outcome"] == "regress"]
        return {
            "n": n,
            "v10_ok": v10_ok,
            "v121_ok": v121_ok,
            "v10_acc": round(v10_ok / n, 4) if n else None,
            "v121_acc": round(v121_ok / n, 4) if n else None,
            "delta_pp": round((v121_ok - v10_ok) / n * 100, 2) if n else None,
            "both_ok": both_ok,
            "both_wrong": both_wrong,
            "gains": len(gains),
            "regressions": len(regs),
            "net": len(gains) - len(regs),
            "mcnemar": mcnemar_test(len(gains), len(regs)),
            "gain_ids": gains,
            "regression_ids": regs,
        }

    v10_official = compute_metrics(v10_list)
    v121_official = compute_metrics(v121_list)
    by_type = {t: summarize_subset([x for x in paired if x["question_type"] == t]) for t in TYPE_ORDER}
    v10_task_avg_exact = sum(by_type[t]["v10_ok"] / by_type[t]["n"] for t in TYPE_ORDER) / len(TYPE_ORDER)
    v121_task_avg_exact = sum(by_type[t]["v121_ok"] / by_type[t]["n"] for t in TYPE_ORDER) / len(TYPE_ORDER)
    abstention = summarize_subset([x for x in paired if x["abstention"]])
    overall = summarize_subset(paired)

    # Recall path breakdown
    used_q = [x for x in paired if x["answer_telemetry"]["used_memory_ctx_query"]]
    no_q = [x for x in paired if not x["answer_telemetry"]["used_memory_ctx_query"]]
    used_sess = [x for x in paired if x["answer_telemetry"]["used_include_sessions"]]
    got_tip = [x for x in paired if x["answer_telemetry"]["triggered_cold_tip"]]

    cache_bench = benchmark_cache_cold_vs_warm(qids, sample_n=args.cache_bench_n)

    v10_ledger_total = json.loads(V10_COST.read_text()).get("total_cost_cny") if V10_COST.exists() else None
    v121_ledger_total = json.loads(V121_COST.read_text()).get("total_cost_cny") if V121_COST.exists() else None

    result = {
        "meta": {
            "n_questions": len(paired),
            "v10_commit": "c6d6e4bc24e26c3680483c1929cca6e6a0d2f7b5",
            "v121_commit": "03157e7c8881a89f6ee919b01322dbdc00aa05ee",
            "total_sessions": sum(x["sessions_total"] for x in paired),
        },
        "accuracy": {
            "overall_paired": overall,
            "task_averaged": {
                "v10_task_avg_acc": v10_official["task_averaged_accuracy"],
                "v121_task_avg_acc": v121_official["task_averaged_accuracy"],
                "v10_task_avg_acc_exact": round(v10_task_avg_exact, 6),
                "v121_task_avg_acc_exact": round(v121_task_avg_exact, 6),
                "delta_pp": round((v121_task_avg_exact - v10_task_avg_exact) * 100, 2),
            },
            "by_type_paired": by_type,
            "abstention_paired": abstention,
        },
        "timing": {
            "v10_session_ingest_s": {
                "count": len(v10_sess_elapsed),
                "sum_s": round(sum(v10_sess_elapsed), 1),
                "mean_s": round(statistics.mean(v10_sess_elapsed), 2),
                "median_s": round(statistics.median(v10_sess_elapsed), 2),
                "p90_s": percentile(v10_sess_elapsed, 0.90),
            },
            "v121_session_ingest_s": {
                "count": len(v121_sess_elapsed),
                "sum_s": round(sum(v121_sess_elapsed), 1),
                "mean_s": round(statistics.mean(v121_sess_elapsed), 2),
                "median_s": round(statistics.median(v121_sess_elapsed), 2),
                "p90_s": percentile(v121_sess_elapsed, 0.90),
            },
            "v10_answer_s": {
                "count": len(v10_ans_elapsed),
                "mean_s": round(statistics.mean(v10_ans_elapsed), 2),
                "median_s": round(statistics.median(v10_ans_elapsed), 2),
                "p90_s": percentile(v10_ans_elapsed, 0.90),
            },
            "v121_answer_s": {
                "count": len(v121_ans_elapsed),
                "mean_s": round(statistics.mean(v121_ans_elapsed), 2),
                "median_s": round(statistics.median(v121_ans_elapsed), 2),
                "p90_s": percentile(v121_ans_elapsed, 0.90),
            },
        },
        "tokens": {k: dict(v) for k, v in tok_totals.items()},
        "cost_cny": {
            **{k: round(v, 4) for k, v in cost_totals.items()},
            "v10_per_q_actual_cny": round(cost_totals["v10_actual_cny"] / len(paired), 4),
            "v121_per_q_actual_cny": round(cost_totals["v121_actual_cny"] / len(paired), 4),
            "v10_per_q_offpeak_cny": round(cost_totals["v10_offpeak_cny"] / len(paired), 4),
            "v121_per_q_offpeak_cny": round(cost_totals["v121_offpeak_cny"] / len(paired), 4),
            "v10_ledger_total_cny": v10_ledger_total,
            "v121_ledger_total_cny": v121_ledger_total,
        },
        "v121_mechanisms": {
            "batch_calls": mech["batch_calls"],
            "batch_ok": mech["batch_ok"],
            "batch_err": mech["batch_err"],
            "batch_guard_blocked": mech["batch_guard_blocked"],
            "batch_fw_err": mech["batch_fw_err"],
            "batch_success_rate": round(mech["batch_ok"] / mech["batch_calls"], 4) if mech["batch_calls"] else None,
            "batch_success_rate_excl_guard": (
                round(mech["batch_ok"] / (mech["batch_calls"] - mech["batch_guard_blocked"]), 4)
                if (mech["batch_calls"] - mech["batch_guard_blocked"]) else None
            ),
            "batch_err_reasons_top": mech["batch_err_reasons"].most_common(15),
            "upsert_calls": mech["upsert_calls"],
            "upsert_ok": mech["upsert_ok"],
            "session_cli_calls": mech["session_cli_calls"],
            "archive_calls": mech["archive_calls"],
            "verify_calls": mech["verify_calls"],
            "manual_commit_calls": mech["manual_commit_calls"],
            "manual_write_edit_calls": mech["manual_write_edit_calls"],
            "manual_write_edit_executed": mech["manual_write_edit_executed"],
            "ingest_tool_calls": mech["ingest_tool_calls"],
            "ingest_tool_calls_executed": mech["ingest_tool_calls_executed"],
            "answer_tool_calls": mech["answer_tool_calls"],
            "ingest_guard_blocks": mech["ingest_guard_blocks"],
            "answer_guard_blocks": mech["answer_guard_blocks"],
            "q_runtime_cache_invoked": mech["q_runtime_cache_invoked"],
            "q_with_index_cache_on_disk_post_audit": mech["q_with_index_cache"],
            "q_with_sync_cache_on_disk_post_audit": mech["q_with_sync_cache"],
            "cache_benchmark": cache_bench,
            "q_used_memory_ctx": mech["q_used_memory_ctx"],
            "q_used_memory_ctx_query": mech["q_used_memory_ctx_query"],
            "q_used_include_sessions": mech["q_used_include_sessions"],
            "q_used_timeline": mech["q_used_timeline"],
            "q_used_since_until": mech["q_used_since_until"],
            "q_used_all_flag": mech["q_used_all_flag"],
            "q_used_index_md": mech["q_used_index_md"],
            "q_used_grep_rg": mech["q_used_grep_rg"],
            "q_triggered_cold_tip": mech["q_triggered_cold_tip"],
            "q_triggered_cold_tip_non_empty": mech["q_triggered_cold_tip_non_empty"],
            "q_triggered_cold_tip_empty_fallback": mech["q_triggered_cold_tip_empty_fallback"],
            "q_followed_up_sessions_after_tip": mech["q_followed_up_sessions_after_tip"],
            "total_queries": mech["total_queries"],
            "queries_ok": mech["queries_ok"],
            "queries_without_include_sessions": mech["queries_without_include_sessions"],
            "queries_with_cold_tip": mech["queries_with_cold_tip"],
            "queries_with_cold_tip_non_empty": mech["queries_with_cold_tip_non_empty"],
            "queries_with_cold_tip_empty_fallback": mech["queries_with_cold_tip_empty_fallback"],
            "cold_tip_rate_among_eligible_queries": (
                round(mech["queries_with_cold_tip"] / mech["queries_without_include_sessions"], 4)
                if mech["queries_without_include_sessions"] else None
            ),
            "cold_tip_non_empty_rate_among_eligible_queries": (
                round(mech["queries_with_cold_tip_non_empty"] / mech["queries_without_include_sessions"], 4)
                if mech["queries_without_include_sessions"] else None
            ),
            "top1_auto_expanded_queries": mech["top1_auto_expanded_queries"],
            "q_with_top1_expand": mech["q_with_top1_expand"],
            "query_no_match": mech["query_no_match"],
            "query_term_word_buckets": dict(mech["query_term_word_buckets"]),
            "query_duration_ms_median": round(statistics.median(mech["query_duration_ms"]), 1) if mech["query_duration_ms"] else None,
            "query_duration_ms_p90": percentile(mech["query_duration_ms"], 0.90),
            "l0_index_bytes_mean": round(statistics.mean(mech["index_bytes"]), 1) if mech["index_bytes"] else None,
            "l0_index_bytes_median": round(statistics.median(mech["index_bytes"]), 1) if mech["index_bytes"] else None,
            "l0_index_bytes_max": max(mech["index_bytes"]) if mech["index_bytes"] else None,
            "l0_index_lines_mean": round(statistics.mean(mech["index_lines"]), 1) if mech["index_lines"] else None,
            "l0_index_lines_max": max(mech["index_lines"]) if mech["index_lines"] else None,
            "l0_radar_bytes_mean": round(statistics.mean(mech["radar_bytes"]), 1) if mech["radar_bytes"] else None,
            "l0_radar_bytes_median": round(statistics.median(mech["radar_bytes"]), 1) if mech["radar_bytes"] else None,
            "l0_radar_bytes_max": max(mech["radar_bytes"]) if mech["radar_bytes"] else None,
            "l0_radar_lines_mean": round(statistics.mean(mech["radar_lines"]), 1) if mech["radar_lines"] else None,
            "l0_radar_lines_max": max(mech["radar_lines"]) if mech["radar_lines"] else None,
            "health_ms_median": round(statistics.median(mech["health_ms"]), 1) if mech["health_ms"] else None,
            "health_ms_p90": percentile(mech["health_ms"], 0.90),
            "health_parsed_q": mech["health_parsed_q"],
            "health_clean_q": mech["health_clean_q"],
            "health_agg_issues": dict(mech["health_agg"]),
            "v10_mem_files_mean": round(statistics.mean(mech["v10_mem_files"]), 1),
            "v121_mem_files_mean": round(statistics.mean(mech["v121_mem_files"]), 1),
            "v121_session_notes_mean": round(statistics.mean(mech["v121_session_notes"]), 1),
            "v121_session_notes_median": round(statistics.median(mech["v121_session_notes"]), 1),
            "v121_session_notes_total": sum(mech["v121_session_notes"]),
            "q_with_session_notes": mech["q_with_session_notes"],
            "v10_commits_mean": round(statistics.mean(mech["v10_commits"]), 1) if mech["v10_commits"] else None,
            "v121_commits_mean": round(statistics.mean(mech["v121_commits"]), 1) if mech["v121_commits"] else None,
            "recall_path_split": {
                "used_memory_ctx_query": summarize_subset(used_q),
                "no_memory_ctx_query": summarize_subset(no_q),
                "used_include_sessions": summarize_subset(used_sess),
                "triggered_cold_tip": summarize_subset(got_tip),
            },
        },
        "paired_questions": paired,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({
        "overall_paired": overall,
        "task_averaged": result["accuracy"]["task_averaged"],
        "abstention_paired": abstention,
        "by_type_summary": {
            t: {k: by_type[t][k] for k in ("n", "v10_ok", "v121_ok", "v10_acc", "v121_acc", "delta_pp", "gains", "regressions", "net")}
            for t in TYPE_ORDER
        },
        "cost_cny": result["cost_cny"],
        "timing": result["timing"],
        "v121_mechanisms_key": {
            k: result["v121_mechanisms"][k]
            for k in (
                "batch_calls", "batch_ok", "batch_guard_blocked", "batch_fw_err",
                "batch_success_rate", "batch_success_rate_excl_guard",
                "v10_mem_files_mean", "v121_mem_files_mean", "v121_session_notes_mean", "v121_session_notes_total",
                "v10_commits_mean", "v121_commits_mean",
                "q_runtime_cache_invoked", "cache_benchmark",
                "q_used_memory_ctx_query", "q_used_include_sessions",
                "q_triggered_cold_tip", "q_triggered_cold_tip_non_empty", "q_triggered_cold_tip_empty_fallback", "q_followed_up_sessions_after_tip",
                "total_queries", "top1_auto_expanded_queries", "query_term_word_buckets",
                "l0_index_bytes_mean", "l0_index_bytes_max", "l0_radar_bytes_mean", "l0_radar_bytes_max",
                "health_ms_median", "health_clean_q", "health_agg_issues",
            )
        },
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
