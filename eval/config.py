from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_DIR = ROOT / "third_party" / "open-long-term-memory"
LONGMEVAL_DIR = ROOT / "third_party" / "LongMemEval"
DATA_PATH = ROOT / "data" / "longmemeval_s_cleaned.json"
DATA_SHA256 = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
DATA_URL = (
    "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/"
    "resolve/main/longmemeval_s_cleaned.json"
)

UPSTREAM_COMMIT = "03157e7c8881a89f6ee919b01322dbdc00aa05ee"
LONGMEMEVAL_COMMIT = "9e0b455f4ef0e2ab8f2e582289761153549043fc"

SYSTEM_MODEL = "volcengine/deepseek-v4-1-flash-261017"
# 运行中指定：裁判换成火山引擎 GLM-5.4，并重新计算成本。
JUDGE_MODEL = "volcengine/glm-5-4-261123"
JUDGE_REASONING_EFFORT = "none"
PROVIDER = "magpie"
THINKING = "high"
PI_TOOLS = "read,bash,edit,write"

# Full 500-question evaluation of open-long-term-memory v1.2.1 (stop at ¥980).
BUDGET_CNY = 1000.0
# Only used for legacy/non-Volcengine USD-catalog calls (the old Claude judge
# and probes from 2026-12-15). Volcengine calls are priced in official CNY.
USD_CNY_RATE = 7.2
# Safety headroom under the CNY limit.
STOP_RESERVE_CNY = 20.0
# Per-call reservations (CNY) for the concurrency-safe budget gate. Observed
# off-peak ingest calls were ~0.003-0.13 CNY; peak doubles DeepSeek prices.
JUDGE_RESERVE_CNY = 0.10
INGEST_RESERVE_CNY = 0.35
ANSWER_RESERVE_CNY = 1.00

WORK_DIR = ROOT / "work"
RUNS_DIR = WORK_DIR / "questions"
LEDGER_PATH = WORK_DIR / "ledger.jsonl"
AGENT_DIR = WORK_DIR / "pi-agent"
PI_HOME = WORK_DIR / "pi-home"
TEMPLATE_DIR = WORK_DIR / "memory-template"
SANDBOX_ROOT = WORK_DIR / "sandboxes"
LOG_DIR = WORK_DIR / "logs"
RESULTS_DIR = ROOT / "results" / "v1.2.1_full"
PROMPTS_DIR = ROOT / "prompts"

INGEST_PROMPT = PROMPTS_DIR / "ingest_system.md"
ANSWER_PROMPT = PROMPTS_DIR / "answer_system.md"


def ensure_dirs() -> None:
    for path in (
        WORK_DIR,
        RUNS_DIR,
        AGENT_DIR,
        PI_HOME,
        SANDBOX_ROOT,
        LOG_DIR,
        RESULTS_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


def load_model_config() -> dict:
    """Build an isolated pi agent dir with only the two evaluation routes.

    The source models.json contains the local gateway credential. It is copied
    only into gitignored work/ and is never logged or committed.
    """
    ensure_dirs()
    source = Path(os.environ.get("PI_SOURCE_MODELS", os.path.expanduser("~/.pi/agent/models.json")))
    raw = json.loads(source.read_text())
    provider = raw["providers"][PROVIDER]
    provider = dict(provider)
    wanted = {SYSTEM_MODEL, JUDGE_MODEL}
    provider["models"] = [m for m in provider["models"] if m.get("id") in wanted]
    missing = wanted - {m.get("id") for m in provider["models"]}
    if missing:
        raise RuntimeError(f"pi models.json is missing evaluation models: {sorted(missing)}")
    for model in provider["models"]:
        for key in ("input", "output", "cacheRead", "cacheWrite"):
            if key not in (model.get("cost") or {}):
                raise RuntimeError(f"model {model['id']} has no cost.{key} in pi config")
    target = AGENT_DIR / "models.json"
    target.write_text(json.dumps({"providers": {PROVIDER: provider}}, ensure_ascii=False, indent=1))
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    settings = {
        "defaultProvider": PROVIDER,
        "defaultModel": SYSTEM_MODEL,
        "defaultThinkingLevel": THINKING,
        "quietStartup": True,
    }
    (AGENT_DIR / "settings.json").write_text(json.dumps(settings, indent=1))
    return {"providers": {PROVIDER: provider}}


def load_pi_models() -> dict[str, dict]:
    path = AGENT_DIR / "models.json"
    if not path.exists():
        load_model_config()
    data = json.loads(path.read_text())
    return {m["id"]: m for m in data["providers"][PROVIDER]["models"]}


def gateway() -> tuple[str, str]:
    path = AGENT_DIR / "models.json"
    if not path.exists():
        load_model_config()
    data = json.loads(path.read_text())
    prov = data["providers"][PROVIDER]
    return prov["baseUrl"].rstrip("/"), prov["apiKey"]
