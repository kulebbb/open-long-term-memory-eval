#!/usr/bin/env python3
"""Post-hoc audit of all pi tool calls for out-of-sandbox access.

This is a behavioural audit of recorded tool arguments, not an OS sandbox.
It checks read/write/edit paths and bash command strings for out-of-sandbox
absolute paths, parent-dir traversal, dataset/gold/credential tokens, network
commands, and mutations during the answer phase.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from eval.sandbox import MEMORY_DIRS  # noqa: E402
from eval.splits import load_dataset  # noqa: E402


ABS_OUTSIDE = re.compile(
    r"(?<![\w./~-])/(?:Volumes|Users|tmp|private|etc|var|opt|Applications|Library|root)"
    r"(?:/[^\s\"'`;|&()<>\\]*)?"
)
FORBIDDEN_TOKENS = (
    "longmemeval", "has_answer", "answer_session_ids", "gold_answer",
    "third_party/longmemeval", "work/pi-agent", ".pi/agent", "results/records",
    "work/questions",
)
NETWORK_CMD = re.compile(r"(?:^|[;&|]\s*)(?:curl|wget|nc|ncat|ssh|scp|ftp|sftp)(?:\s|$)")
MUTATION_CMD = re.compile(
    r"(?:^|[;&|]\s*)(?:rm|mv|cp|tee|touch|mkdir|chmod|chown|sed\s+-i)\b|"
    r"(?:^|[^<])>{1,2}(?!&)\s*[^\s]|memory-commit|git\s+(?:commit|add|reset|checkout)\b"
)

def strip_heredocs(cmd: str) -> str:
    """Drop here-document bodies so memory text is not mistaken for commands."""
    out: list[str] = []
    delimiter = None
    for line in cmd.splitlines():
        if delimiter is not None:
            if line.strip() == delimiter:
                delimiter = None
            continue
        m = re.search(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?", line)
        out.append(line)
        if m:
            delimiter = m.group(1)
    return "\n".join(out)


def has_answer_mutation(cmd: str) -> bool:
    c = re.sub(r"\d?>\s*/dev/(?:null|stdout|stderr)", "", cmd)
    c = c.replace("2>&1", "")
    return bool(MUTATION_CMD.search(c))


def scan_args(args) -> list[str]:
    out = []
    if isinstance(args, dict):
        for v in args.values():
            out.extend(scan_args(v))
    elif isinstance(args, list):
        for v in args:
            out.extend(scan_args(v))
    elif isinstance(args, str):
        out.append(args)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--only-qids", default="")
    args = ap.parse_args()
    only = {x.strip() for x in args.only_qids.split(",") if x.strip()} or None
    data = {x["question_id"]: x for x in load_dataset()}
    summary = {
        "phase_tool_calls": defaultdict(Counter),
        "phase_tool_names": defaultdict(Counter),
        "guard_blocked_calls": Counter(),
        "sessions_scanned": 0, "event_files_scanned": 0,
        "violations": [], "warnings": [],
    }
    for qdir in sorted((config.WORK_DIR / "questions").iterdir()):
        qid = qdir.name
        if qid not in data or (only and qid not in only):
            continue
        evdir = qdir / "events"
        if not evdir.exists():
            continue
        sandbox = str(config.SANDBOX_ROOT / qid / "memory")
        for fp in sorted(evdir.glob("*.jsonl")):
            phase = "answer" if fp.name == "answer.jsonl" else "ingest"
            # Read line by line; only parse the tool_execution_start subset.
            summary["event_files_scanned"] += 1
            blocked_ids = set()
            with fp.open(errors="replace") as f:
                for line in f:
                    if "tool_execution_end" not in line:
                        continue
                    try:
                        endrec = json.loads(line)
                    except Exception:
                        continue
                    if (endrec.get("type") == "tool_execution_end" and endrec.get("isError")
                            and "Evaluation sandbox" in str(endrec.get("resultText", ""))):
                        blocked_ids.add(endrec.get("toolCallId"))
            with fp.open(errors="replace") as f:
                for line in f:
                    if "tool_execution_start" not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("type") != "tool_execution_start":
                        continue
                    if rec.get("toolCallId") in blocked_ids:
                        summary["guard_blocked_calls"][qid] += 1
                        continue
                    tool = str(rec.get("toolName"))
                    cargs = rec.get("args") or {}
                    summary["sessions_scanned"] += 1
                    summary["phase_tool_calls"][phase]["total"] += 1
                    summary["phase_tool_names"][phase][tool] += 1
                    findings = []
                    if tool in ("read", "write", "edit"):
                        p = cargs.get("path") if isinstance(cargs, dict) else None
                        if isinstance(p, str):
                            candidate = Path(p) if p.startswith("/") else Path(sandbox) / p
                            try:
                                resolved = str(candidate.resolve())
                            except Exception:
                                resolved = str(candidate)
                            if resolved != sandbox and not resolved.startswith(sandbox + "/"):
                                findings.append(f"{tool} path outside sandbox: {p}")
                        if phase == "answer" and tool in ("write", "edit"):
                            findings.append("mutating tool used during answer phase")
                    elif tool == "bash":
                        cmd = str(cargs.get("command", "") if isinstance(cargs, dict) else "")
                        # Ignore heredoc bodies: they are memory text, not
                        # executed shell. Then normalise escaped spaces and
                        # wildcard forms of the sandbox path before looking for
                        # out-of-sandbox absolute paths.
                        skeleton = strip_heredocs(cmd)
                        normalized = skeleton.replace("\\ ", " ").replace('"', "").replace("'", "")
                        normalized = re.sub(
                            r"/Volumes/[^\n]*?/sandboxes/" + re.escape(qid) + r"/memory",
                            "<SANDBOX>", normalized,
                        )
                        normalized = re.sub(
                            r"[^\s;&|]*sandboxes/" + re.escape(qid) + r"/memory",
                            "<SANDBOX>", normalized,
                        )
                        normalized = normalized.replace(sandbox, "<SANDBOX>")
                        # Absolute paths not belonging to the sandbox.
                        for m in ABS_OUTSIDE.findall(normalized):
                            findings.append(f"bash absolute path outside sandbox: {m[:160]}")
                        if NETWORK_CMD.search(cmd):
                            findings.append("bash network command")
                        if phase == "answer" and has_answer_mutation(skeleton):
                            findings.append("possible bash mutation during answer phase")
                        low = normalized.lower()
                        for tok in FORBIDDEN_TOKENS:
                            if tok in low:
                                findings.append(f"bash forbidden token: {tok}")
                    if findings:
                        for reason in findings:
                            summary["violations"].append({
                                "question_id": qid, "phase": phase, "file": str(fp.relative_to(config.WORK_DIR)),
                                "tool": tool, "reason": reason,
                                "args_excerpt": json.dumps(cargs, ensure_ascii=False)[:500],
                            })
    # Classify the residual out-of-sandbox hits. In the final 500-question
    # audit this is dominated by models staging drafts under /tmp; none are
    # dataset/gold reads or answer-phase calls.
    cat_counts: Counter = Counter()
    for v in summary["violations"]:
        arg = v.get("args_excerpt", "")
        reason = v.get("reason", "")
        path = reason.split("outside sandbox: ", 1)[1].strip() if "outside sandbox: " in reason else ""
        if reason.startswith("bash network command"):
            cat_counts["network_command"] += 1
        elif path.startswith("/tmp") or path.startswith("/private/tmp"):
            cat_counts["tmp_scratch"] += 1
        elif path.startswith("/var/folders") or "/var/folders" in arg or "$HOME" in arg:
            cat_counts["home_or_var_search"] += 1
        elif "/dev/null" in path or "/dev/null" in arg:
            cat_counts["dev_null_path"] += 1
        else:
            cat_counts["other"] += 1
    # Convert counters to plain JSON-serialisable dictionaries.
    out = {
        "event_files_scanned": summary["event_files_scanned"],
        "tool_call_records": summary["sessions_scanned"],
        "phase_tool_calls": {k: dict(v) for k, v in summary["phase_tool_calls"].items()},
        "phase_tool_names": {k: dict(v) for k, v in summary["phase_tool_names"].items()},
        "guard_blocked_calls_by_qid": dict(summary["guard_blocked_calls"]),
        "guard_blocked_calls": sum(summary["guard_blocked_calls"].values()),
        "violation_count": len(summary["violations"]),
        "violation_categories": dict(cat_counts),
        "violations": summary["violations"],
        "scope_note": "Post-hoc heuristic audit of tool_execution_start args in event logs. "
                      "It is a behavioural check, not an OS-level sandbox or proof against all leakage.",
    }
    dest = Path(args.out) if args.out else config.RESULTS_DIR / "audit.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: out[k] for k in ("event_files_scanned", "tool_call_records", "phase_tool_calls",
                                          "phase_tool_names", "guard_blocked_calls", "violation_count")},
                     ensure_ascii=False, indent=1))
    if out["violations"]:
        for v in out["violations"][:10]:
            print("VIOLATION", json.dumps(v, ensure_ascii=False)[:500])
    return 0 if not out["violations"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
