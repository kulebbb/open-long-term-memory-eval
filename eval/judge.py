from __future__ import annotations

import ast
import json
import urllib.error
import urllib.request

from . import config
from .pricing import breakdown, cost_from_usage


def _official_prompt_fn():
    """Load the official judge prompt function verbatim from the pinned repo.

    The function only formats prompt strings, so extracting it with ``ast`` is
    safe and avoids even a one-character drift from LongMemEval's wording.
    """
    path = config.LONGMEVAL_DIR / "src" / "evaluation" / "evaluate_qa.py"
    tree = ast.parse(path.read_text())
    node = next(
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "get_anscheck_prompt"
    )
    module = ast.Module(body=[node], type_ignores=[])
    ns: dict = {}
    exec(compile(module, str(path), "exec"), ns)
    return ns["get_anscheck_prompt"]


_GET_ANSCHECK_PROMPT = _official_prompt_fn()


def build_prompt(*, question_type: str, question: str, answer: str, hypothesis: str,
                 abstention: bool) -> str:
    return _GET_ANSCHECK_PROMPT(question_type, question, answer, hypothesis, abstention=abstention)


class JudgeError(RuntimeError):
    def __init__(self, message: str, *, cost_usd: float = 0.0, usage: dict | None = None):
        super().__init__(message)
        self.cost_usd = cost_usd
        self.usage = usage or {}


def judge_answer(*, entry: dict, hypothesis: str, model_price: dict, model: str | None = None,
                 timeout_s: float = 180.0) -> dict:
    model = model or config.JUDGE_MODEL
    prompt = build_prompt(
        question_type=entry["question_type"],
        question=entry["question"],
        answer=entry["answer"],
        hypothesis=hypothesis,
        abstention="_abs" in entry["question_id"],
    )
    base_url, api_key = config.gateway()
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "n": 1,
        "temperature": 0,
        # The official script uses 10, but GLM-5.4 is a reasoning model and
        # still emits a few reasoning tokens with reasoning_effort=none.
        # 10 can be consumed entirely by reasoning and return empty content
        # (finish_reason=length), so give the yes/no answer room to finish.
        "max_tokens": 128 if model == config.JUDGE_MODEL else 10,
    }
    if model == config.JUDGE_MODEL and config.JUDGE_REASONING_EFFORT:
        # GLM-5.4 is a reasoning model; with max_tokens=10 its default thinking
        # consumes the whole budget and returns no answer. "none" yields a
        # cheap, deterministic yes/no classification (verified on this route).
        body["reasoning_effort"] = config.JUDGE_REASONING_EFFORT
    req = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500].replace(api_key, "[redacted]")
        raise JudgeError(f"judge HTTP {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise JudgeError(f"judge transport error: {type(exc).__name__}: {exc}") from None
    except json.JSONDecodeError as exc:
        raise JudgeError(f"judge returned invalid JSON: {exc}") from None

    usage = data.get("usage") or {}
    cost = cost_from_usage(usage, model_price)
    choices = data.get("choices") or []
    if not choices:
        raise JudgeError(f"judge returned no choices: {str(data)[:300]}", cost_usd=cost, usage=usage)
    choice = choices[0]
    message = choice.get("message") or {}
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise JudgeError(
            f"judge returned empty content: finish={choice.get('finish_reason')}",
            cost_usd=cost, usage=usage,
        )
    label = "yes" in content.lower()  # LongMemEval's official label rule
    return {
        "model": data.get("model") or model,
        "label": label,
        "raw_response": content,
        "finish_reason": choice.get("finish_reason"),
        "usage": usage,
        "tokens": breakdown(usage),
        "cost_usd": cost,
        "prompt_chars": len(prompt),
        "prompt_sha256": __import__("hashlib").sha256(prompt.encode("utf-8")).hexdigest(),
    }
