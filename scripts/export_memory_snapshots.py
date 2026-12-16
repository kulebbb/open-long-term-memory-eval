#!/usr/bin/env python3
"""Archive evaluated Markdown memory repos into tracked results/memories/.

Each question becomes <qid>.tar.gz containing a `memory/` directory (the
framework repo without .git) plus COMMITS.txt and SNAPSHOT_META.json. Raw pi
event logs remain under gitignored work/.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from eval.sandbox import git, sandbox_stats  # noqa: E402

EXCLUDE_DIRS = {".git", "__pycache__", "inbox", ".memory-lock"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    data = {x["question_id"]: x for x in json.loads(config.DATA_PATH.read_text())}
    recs = {json.loads(l)["question_id"]: json.loads(l)
            for l in (config.RESULTS_DIR / "records.jsonl").read_text().splitlines() if l.strip()}
    out_root = config.RESULTS_DIR / "memories"
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True)
    exported = []
    for path in sorted((config.WORK_DIR / "questions").glob("*/state.json")):
        state = json.loads(path.read_text())
        qid = state.get("question_id")
        if qid not in data or not (state.get("answer") or {}).get("done"):
            continue
        rec = recs.get(qid)
        if not rec:
            continue
        src = config.SANDBOX_ROOT / qid / "memory"
        if not src.exists():
            print(f"skip {qid}: sandbox missing", file=sys.stderr)
            continue
        stats = sandbox_stats(src)
        with tempfile.TemporaryDirectory() as td:
            stage = Path(td) / "memory"
            shutil.copytree(src, stage, ignore=shutil.ignore_patterns(
                ".git", "__pycache__", "*.pyc", "inbox", ".memory-lock"))
            log = git(src, "log", "--oneline", "--decorate=no")
            (stage / "COMMITS.txt").write_text(log.stdout)
            meta = {
                "question_id": qid, "question_type": data[qid]["question_type"],
                "abstention": "_abs" in qid, "question": data[qid]["question"],
                "question_date": data[qid]["question_date"],
                "hypothesis": rec.get("hypothesis"), "label": rec.get("label"),
                "judge_model": rec.get("judge_model"),
                "memory": stats,
                "note": "Synthetic LongMemEval-S memory snapshot; .git omitted, COMMITS.txt kept. "
                        "Some questions were rerun under an evaluation sandbox guard; see audit/remediation.",
            }
            (stage / "SNAPSHOT_META.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
            archive = out_root / f"{qid}.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(stage, arcname="memory")
        exported.append({
            "question_id": qid, "archive": archive.name, "sha256": sha256(archive),
            "bytes": archive.stat().st_size, "label": rec.get("label"),
            "memory_files": stats["memory_files"], "commits": stats["commits"],
        })
    (out_root / "index.json").write_text(json.dumps({
        "count": len(exported),
        "total_bytes": sum(x["bytes"] for x in exported),
        "notes": [
            "One .tar.gz per question; extract with: tar -xzf <qid>.tar.gz -C <dest>",
            "The archive contains memory/ (framework repo without .git), COMMITS.txt and SNAPSHOT_META.json.",
            "Synthetic LongMemEval-S data only; no evaluation credentials or raw pi event logs.",
        ],
        "snapshots": exported,
    }, ensure_ascii=False, indent=2) + "\n")
    (out_root / "README.md").write_text(
        "# 记忆快照\n\n"
        "每题一个 `<question_id>.tar.gz`，解压后是 `memory/` 目录（open-long-term-memory 框架仓库，无 `.git`），"
        "内含 `COMMITS.txt`（提交历史）与 `SNAPSHOT_META.json`（题号、回答标签、记忆文件统计）。"
        "这是 LongMemEval-S 合成对话的评测产物，不含评测凭据或 pi 原始事件日志。\n\n"
        "解压示例：`tar -xzf <question_id>.tar.gz -C /tmp/memory_view/<question_id>`。\n"
        "`index.json` 记录每题归档的 SHA-256 与记忆文件数。\n"
    )
    print(json.dumps({"exported": len(exported),
                      "total_mb": round(sum(x["bytes"] for x in exported) / 1e6, 1)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
