from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")

# Official Volcengine Ark list prices (CNY per million tokens), retrieved
# 2026-12-16 from https://docs.volcengine.com/docs/zh/ark/model-pricing.md
VOLC_DEEPSEEK_MODEL = "volcengine/deepseek-v4-1-flash-261017"
VOLC_GLM_MODEL = "volcengine/glm-5-4-261123"
CNY_PRICES_PER_MILLION = {
    VOLC_DEEPSEEK_MODEL: {
        "offpeak": {"input": 1.00, "cacheRead": 0.02, "output": 4.00, "cacheWrite": 0.0},
        "peak": {"input": 2.00, "cacheRead": 0.04, "output": 8.00, "cacheWrite": 0.0},
    },
    VOLC_GLM_MODEL: {
        "flat": {"input": 8.00, "cacheRead": 2.00, "output": 28.00, "cacheWrite": 0.0},
    },
}


def _parse_ts(when: str | datetime | None) -> datetime:
    if when is None:
        return datetime.now(timezone.utc)
    if isinstance(when, datetime):
        return when
    return datetime.fromisoformat(when.replace("Z", "+00:00"))


def beijing_time(when: str | datetime | None) -> datetime:
    dt = _parse_ts(when)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BEIJING)


def is_peak(when: str | datetime | None) -> bool:
    """DeepSeek-V4.1-Flash peak: Mon-Fri 09-12 and 14-18 Beijing time."""
    dt = beijing_time(when)
    if dt.weekday() >= 5:
        return False
    return 9 <= dt.hour < 12 or 14 <= dt.hour < 18


def cny_price(model: str, when: str | datetime | None = None) -> dict | None:
    prices = CNY_PRICES_PER_MILLION.get(model)
    if not prices:
        return None
    if "flat" in prices:
        return prices["flat"]
    return prices["peak"] if is_peak(when) else prices["offpeak"]


def cny_cost(model: str, tokens: dict, when: str | datetime | None = None) -> float | None:
    """Official list-price CNY estimate from a pi-style token breakdown.

    ``tokens`` uses pi field names (input = uncached input, cacheRead,
    cacheWrite, output). Returns None for models without a Volcengine CNY
    price (e.g. the legacy modelsell Claude calls).
    """
    price = cny_price(model, when)
    if price is None:
        return None
    return sum(
        int(tokens.get(key, 0) or 0) * float(price.get(key, 0.0))
        for key in ("input", "output", "cacheRead", "cacheWrite")
    ) / 1_000_000


def cny_cost_from_pi_usage(model: str, usage: dict, when: str | datetime | None = None) -> float | None:
    tokens = {
        "input": usage.get("input", 0),
        "output": usage.get("output", 0),
        "cacheRead": usage.get("cacheRead", 0),
        "cacheWrite": usage.get("cacheWrite", 0),
    }
    return cny_cost(model, tokens, when)


def cost_from_usage(usage: dict, price: dict) -> float:
    """USD cost for an OpenAI-style usage block and pi-style per-million price.

    Gateway Claude usage reports ``prompt_tokens`` inclusive of cached and
    cache-write tokens, with details in ``prompt_tokens_details``.
    """
    prompt = int(usage.get("prompt_tokens", usage.get("input", 0)) or 0)
    completion = int(usage.get("completion_tokens", usage.get("output", 0)) or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens", usage.get("cacheRead", 0)) or 0)
    cache_write = int(details.get("cache_write_tokens", usage.get("cacheWrite", 0)) or 0)
    uncached = max(0, prompt - cached - cache_write)
    return (
        uncached * float(price["input"])
        + cached * float(price["cacheRead"])
        + cache_write * float(price["cacheWrite"])
        + completion * float(price["output"])
    ) / 1_000_000


def breakdown(usage: dict) -> dict:
    prompt = int(usage.get("prompt_tokens", usage.get("input", 0)) or 0)
    completion = int(usage.get("completion_tokens", usage.get("output", 0)) or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens", usage.get("cacheRead", 0)) or 0)
    cache_write = int(details.get("cache_write_tokens", usage.get("cacheWrite", 0)) or 0)
    return {
        "input": max(0, prompt - cached - cache_write),
        "output": completion,
        "cacheRead": cached,
        "cacheWrite": cache_write,
        "total": prompt + completion,
    }
