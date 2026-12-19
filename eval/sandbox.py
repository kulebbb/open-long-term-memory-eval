from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from . import config

MEMORY_DIRS = ("profile", "people", "projects", "decisions", "journal", "open-loops")
STRIP_FILES = (
    "AGENTS.md", "README.md", "README.zh-CN.md", "CHANGELOG.md", "CONTRIBUTING.md",
    "SECURITY.md", "Makefile", "SCHEMA.zh-CN.md", ".editorconfig", ".gitattributes",
)
STRIP_DIRS = (".github", "tests", "docs")


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), text=True, capture_output=True)


def build_template(force: bool = False) -> Path:
    """Create a clean, committed memory repo from the pinned upstream snapshot."""
    target = config.TEMPLATE_DIR
    if target.exists() and not force:
        return target
    if target.exists():
        shutil.rmtree(target)
    config.TEMPLATE_DIR.parent.mkdir(parents=True, exist_ok=True)
    src = config.UPSTREAM_DIR
    if not (src / "scripts" / "build_memory_index.py").exists():
        raise RuntimeError("upstream submodule is not initialized")
    shutil.copytree(src, target, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))

    for name in STRIP_DIRS:
        p = target / name
        if p.exists():
            shutil.rmtree(p)
    for name in STRIP_FILES:
        p = target / name
        if p.exists():
            p.unlink()

    # Remove every example memory record and generated projection.
    for name in MEMORY_DIRS:
        d = target / name
        if d.exists():
            for child in d.iterdir():
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        d.mkdir(exist_ok=True)
        # Keep empty directories tracked so the framework's anchors exist.
        (d / ".gitkeep").write_text("")
    moc = target / "moc"
    if moc.exists():
        shutil.rmtree(moc)
    moc.mkdir()
    for extra_dir in ("sessions", "inbox"):
        ed = target / extra_dir
        if ed.exists():
            shutil.rmtree(ed)
    index = target / "INDEX.md"
    if index.exists():
        index.unlink()

    # The template must contain no demo facts. SCHEMA.md may still show
    # illustrative IDs inside its format documentation, so only check the
    # memory content and generated projections here.
    for p in target.rglob("*.md"):
        if p.name.lower().startswith(("example", "sample")):
            p.unlink()
    for rel in ("INDEX.md", *(f"{d}/*.md" for d in MEMORY_DIRS)):
        for p in target.glob(rel):
            text = p.read_text(errors="ignore")
            if "example-" in text or "sample-app" in text:
                raise RuntimeError(f"demo content leaked into sandbox template: {p}")

    r = git(target, "init", "-q", "-b", "main")
    if r.returncode:
        raise RuntimeError(r.stderr)
    for key, value in (
        ("user.name", "LongMemEval Agent"),
        ("user.email", "eval-agent@example.invalid"),
        ("commit.gpgsign", "false"),
        ("tag.gpgsign", "false"),
        ("core.hooksPath", ".githooks"),
    ):
        r = git(target, "config", key, value)
        if r.returncode:
            raise RuntimeError(r.stderr)
    hook = target / ".githooks" / "pre-commit"
    if hook.exists():
        hook.chmod(hook.stat().st_mode | 0o111)
    r = subprocess.run(["python3", "scripts/build_memory_index.py"], cwd=target, text=True, capture_output=True)
    if r.returncode:
        raise RuntimeError(f"index generation failed: {r.stdout}\n{r.stderr}")
    r = git(target, "add", "-A")
    if r.returncode:
        raise RuntimeError(r.stderr)
    r = git(target, "commit", "-q", "-m", "Initialize clean evaluation memory repository")
    if r.returncode:
        raise RuntimeError(f"template commit failed: {r.stdout}\n{r.stderr}")
    r = git(target, "status", "--porcelain")
    if r.stdout.strip():
        raise RuntimeError(f"template not clean:\n{r.stdout}")
    return target


def new_sandbox(qid: str, force: bool = False) -> Path:
    template = build_template()
    dest = config.SANDBOX_ROOT / qid / "memory"
    if dest.exists():
        if force:
            shutil.rmtree(config.SANDBOX_ROOT / qid)
        else:
            return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(template, dest, symlinks=True)
    r = git(dest, "status", "--porcelain")
    if r.returncode or r.stdout.strip():
        raise RuntimeError(f"fresh sandbox is not clean: {r.stdout or r.stderr}")
    return dest


def sandbox_stats(path: Path) -> dict:
    counts: dict[str, int] = {}
    files = 0
    for name in MEMORY_DIRS:
        d = path / name
        n = 0
        if d.exists():
            for p in d.rglob("*.md"):
                if p.name.startswith("."):
                    continue
                n += 1
                files += 1
        counts[name] = n
    session_notes = 0
    sessions_dir = path / "sessions"
    if sessions_dir.exists():
        for p in sessions_dir.rglob("*.md"):
            if not p.name.startswith("."):
                session_notes += 1
    r = git(path, "rev-list", "--count", "HEAD")
    commits = int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else None
    r = git(path, "log", "-1", "--format=%H")
    head = r.stdout.strip() if r.returncode == 0 else None
    return {
        "memory_files": files,
        "session_notes": session_notes,
        "by_type_dir": counts,
        "commits": commits,
        "head": head,
    }


def format_ingest_message(session_date: str, turns: list[dict]) -> str:
    out = [f"Session date: {session_date}", "", "<past_session>"]
    for turn in turns:
        role = str(turn.get("role", "unknown")).upper()
        content = turn.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        out.append(f"[{role}]")
        out.append(content)
    out.append("</past_session>")
    return "\n".join(out)


def format_answer_message(entry: dict) -> str:
    return f"Current date: {entry['question_date']}\n\n{entry['question']}"
