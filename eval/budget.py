from __future__ import annotations

import datetime as _dt
import json
import threading
from pathlib import Path
from typing import Any

from . import config
from .pricing import cny_cost


class BudgetExhausted(RuntimeError):
    pass


def now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


class BudgetLedger:
    """Append-only cost ledger, with the budget accounted in official CNY.

    Volcengine (Volcengine Ark) prices are official CNY list prices applied to
    provider-reported token usage. The gateway's pi ``cost_usd`` field is kept
    for audit only (pi's schema stores USD-normalized catalog values). Legacy
    modelsell Claude calls have no official CNY list here and are converted at
    the fixed USD_CNY_RATE from their pi USD catalog cost.
    """

    def __init__(self, path: Path | None = None, *, limit_cny: float | None = None, rate: float | None = None):
        self.path = Path(path or config.LEDGER_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.limit_cny = config.BUDGET_CNY if limit_cny is None else limit_cny
        self.rate = config.USD_CNY_RATE if rate is None else rate
        self.stop_cny = self.limit_cny - config.STOP_RESERVE_CNY
        self._lock = threading.RLock()
        self.entries: list[dict[str, Any]] = []
        changed = False
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if not line.strip():
                    continue
                entry = json.loads(line)
                if "cost_cny" not in entry:
                    entry["cost_cny"] = self._compute_entry_cny(entry)
                    changed = True
                self.entries.append(entry)
        if changed:
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self.entries))
            tmp.replace(self.path)
        self.total_cny = sum(float(e.get("cost_cny", 0) or 0) for e in self.entries)
        self.total_usd_catalog = sum(float(e.get("cost_usd", 0) or 0) for e in self.entries)

    def _compute_entry_cny(self, entry: dict) -> float:
        model = str(entry.get("model") or "")
        tokens = entry.get("tokens") or {}
        cost_usd = float(entry.get("cost_usd", 0) or 0)
        if model.startswith("volcengine/") and sum(int(v or 0) for v in tokens.values() if isinstance(v, (int, float))) > 0:
            cny = cny_cost(model, tokens, entry.get("ts"))
            if cny is not None:
                return cny
        # Legacy modelsell Claude and any unknown provider: keep the USD
        # catalog estimate converted at the fixed budgeting rate.
        return cost_usd * self.rate

    def add(self, *, stage: str, qid: str | None, cost_usd: float = 0.0, model: str,
            tokens: dict | None = None, elapsed_s: float | None = None, ok: bool | None = None,
            note: str | None = None, ts: str | None = None, cost_cny: float | None = None) -> dict:
        with self._lock:
            timestamp = ts or now()
            entry: dict[str, Any] = {
                "ts": timestamp,
                "stage": stage,
                "qid": qid,
                "model": model,
                "cost_usd": round(float(cost_usd or 0), 9),
                "tokens": tokens or {},
                "elapsed_s": None if elapsed_s is None else round(float(elapsed_s), 3),
                "ok": ok,
            }
            if note:
                entry["note"] = note
            if cost_cny is None:
                entry["cost_cny"] = round(self._compute_entry_cny_with_timestamp(entry, timestamp), 9)
            else:
                entry["cost_cny"] = round(float(cost_cny), 9)
            with self.path.open("a") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.entries.append(entry)
            self.total_cny += float(entry["cost_cny"])
            self.total_usd_catalog += float(entry["cost_usd"])
            return entry

    def _compute_entry_cny_with_timestamp(self, entry: dict, timestamp: str) -> float:
        model = str(entry.get("model") or "")
        tokens = entry.get("tokens") or {}
        cost_usd = float(entry.get("cost_usd", 0) or 0)
        total_tokens = sum(int(v or 0) for v in tokens.values() if isinstance(v, (int, float)))
        if model.startswith("volcengine/") and total_tokens > 0:
            cny = cny_cost(model, tokens, timestamp)
            if cny is not None:
                return cny
        return cost_usd * self.rate

    def at_stop(self, total_cny: float | None = None) -> bool:
        with self._lock:
            value = self.total_cny if total_cny is None else total_cny
            return value >= self.stop_cny - 1e-9

    def remaining_to_stop_cny(self) -> float:
        with self._lock:
            return max(0.0, self.stop_cny - self.total_cny)

    def ensure_can_start(self, min_cny: float = 0.0) -> None:
        with self._lock:
            if self.total_cny + min_cny > self.stop_cny + 1e-9:
                raise BudgetExhausted(
                    f"budget stop threshold reached: spent ¥{self.total_cny:.4f}, "
                    f"need ¥{min_cny:.4f}, stop at ¥{self.stop_cny:.4f}"
                )

    def summary(self) -> dict:
        with self._lock:
            by_stage: dict[str, dict] = {}
            for e in self.entries:
                stage = e.get("stage", "unknown")
                bucket = by_stage.setdefault(stage, {"calls": 0, "cost_cny": 0.0, "cost_usd_catalog": 0.0})
                bucket["calls"] += 1
                bucket["cost_cny"] += float(e.get("cost_cny", 0) or 0)
                bucket["cost_usd_catalog"] += float(e.get("cost_usd", 0) or 0)
            for bucket in by_stage.values():
                bucket["cost_cny"] = round(bucket["cost_cny"], 4)
                bucket["cost_usd_catalog"] = round(bucket["cost_usd_catalog"], 6)
            eval_cny = sum(float(e.get("cost_cny", 0) or 0) for e in self.entries if e.get("stage") != "setup_probe")
            return {
                "budget_cny": self.limit_cny,
                "stop_reserve_cny": config.STOP_RESERVE_CNY,
                "stop_threshold_cny": round(self.stop_cny, 4),
                "total_cost_cny": round(self.total_cny, 4),
                "total_cost_usd_catalog": round(self.total_usd_catalog, 6),
                "eval_cost_cny_excluding_setup_probes": round(eval_cny, 4),
                "remaining_under_limit_cny": round(max(0.0, self.limit_cny - self.total_cny), 4),
                "remaining_to_stop_threshold_cny": round(max(0.0, self.stop_cny - self.total_cny), 4),
                "calls": len(self.entries),
                "by_stage": by_stage,
                "cost_basis": "Volcengine Ark official CNY list prices × provider-reported tokens "
                              "(DeepSeek V4.1 Flash peak/off-peak by Beijing completion time; GLM-5.4 flat); "
                              "legacy modelsell Claude uses pi USD catalog cost × 7.2. Not a Volcengine invoice; "
                              "cache storage/storage fees and discounts are not included.",
            }


class Reservation:
    """A concurrency-safe pre-authorisation of a bounded provider call (CNY)."""

    def __init__(self, gate: "BudgetGate", amount_cny: float):
        self.gate = gate
        self.amount_cny = float(amount_cny)
        self.closed = False

    @property
    def total_cny(self) -> float:
        with self.gate.ledger._lock:
            return self.gate.ledger.total_cny + self.gate.reserved_cny - self.amount_cny

    def at_stop(self, total_cny: float | None = None) -> bool:
        return self.gate.at_stop(total_cny)

    def record(self, **fields) -> dict:
        return self.gate.finish(self, **fields)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.gate.cancel(self)


class BudgetGate:
    """Shared reservation layer so parallel workers cannot race the CNY cap."""

    def __init__(self, ledger: BudgetLedger):
        self.ledger = ledger
        self.reserved_cny = 0.0

    @property
    def total_cny(self) -> float:
        with self.ledger._lock:
            return self.ledger.total_cny + self.reserved_cny

    def at_stop(self, total_cny: float | None = None) -> bool:
        with self.ledger._lock:
            value = self.ledger.total_cny + self.reserved_cny if total_cny is None else total_cny
            return value >= self.ledger.stop_cny - 1e-9

    def remaining_to_stop_cny(self) -> float:
        with self.ledger._lock:
            return max(0.0, self.ledger.stop_cny - self.ledger.total_cny - self.reserved_cny)

    def reserve(self, amount_cny: float) -> Reservation:
        with self.ledger._lock:
            if self.ledger.total_cny + self.reserved_cny + amount_cny > self.ledger.stop_cny + 1e-9:
                raise BudgetExhausted(
                    f"cannot reserve ¥{amount_cny:.4f}: spent ¥{self.ledger.total_cny:.4f}, "
                    f"reserved ¥{self.reserved_cny:.4f}, stop at ¥{self.ledger.stop_cny:.4f}"
                )
            self.reserved_cny += amount_cny
            return Reservation(self, amount_cny)

    def finish(self, reservation: Reservation, **fields) -> dict:
        with self.ledger._lock:
            if reservation.closed:
                raise RuntimeError("reservation already closed")
            # Keep the reservation charged until the ledger append succeeds.
            entry = self.ledger.add(**fields)
            reservation.closed = True
            self.reserved_cny -= reservation.amount_cny
            return entry

    def cancel(self, reservation: Reservation) -> None:
        with self.ledger._lock:
            if not reservation.closed:
                reservation.closed = True
                self.reserved_cny -= reservation.amount_cny
