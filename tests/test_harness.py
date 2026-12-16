from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eval import config
from eval.budget import BudgetExhausted, BudgetGate, BudgetLedger
from eval.judge import build_prompt
from eval.metrics import compute_metrics
from eval.pricing import CNY_PRICES_PER_MILLION, cny_cost, cost_from_usage, is_peak
from eval.sandbox import build_template, format_ingest_message, new_sandbox
from eval.splits import TYPE_ORDER, is_abstention, load_dataset, make_splits


class PricingTests(unittest.TestCase):
    def test_gateway_claude_usage_cost(self):
        price = {"input": 2.0, "output": 10.0, "cacheRead": 0.1, "cacheWrite": 2.5}
        usage = {
            "prompt_tokens": 71395,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 32739, "cache_write_tokens": 38652},
        }
        self.assertAlmostEqual(cost_from_usage(usage, price), 0.0999619, places=7)

    def test_plain_usage_cost(self):
        price = {"input": 0.14972, "output": 0.59886, "cacheRead": 0.00299, "cacheWrite": 0.0}
        usage = {"prompt_tokens": 508, "completion_tokens": 3}
        self.assertAlmostEqual(cost_from_usage(usage, price), 7.785434e-05, places=10)

    def test_official_volcengine_cny_prices(self):
        million = {"input": 1_000_000, "output": 1_000_000, "cacheRead": 1_000_000, "cacheWrite": 0}
        offpeak = "2026-12-15T15:00:00+00:00"  # 23:00 Beijing, off-peak
        peak = "2026-12-16T02:00:00+00:00"     # 10:00 Beijing, peak
        self.assertFalse(is_peak(offpeak))
        self.assertTrue(is_peak(peak))
        self.assertAlmostEqual(cny_cost(config.SYSTEM_MODEL, million, offpeak), 5.02)
        self.assertAlmostEqual(cny_cost(config.SYSTEM_MODEL, million, peak), 10.04)
        self.assertAlmostEqual(cny_cost(config.JUDGE_MODEL, million, peak), 38.0)
        self.assertIsNone(cny_cost("modelsell/claude-sonnet-5-5", million, peak))


class BudgetTests(unittest.TestCase):
    def test_ledger_and_stop_threshold(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ledger.jsonl"
            b = BudgetLedger(p, limit_cny=100.0, rate=7.2)
            self.assertAlmostEqual(b.stop_cny, 100.0 - config.STOP_RESERVE_CNY)
            b.add(stage="smoke:ingest", qid="q1", cost_usd=0.01, model="m", tokens={"total": 1})
            self.assertAlmostEqual(b.total_cny, 0.072)
            b.add(stage="setup_probe", qid=None, cost_usd=0.5, model="m")
            self.assertAlmostEqual(b.total_cny, 3.672)
            s = b.summary()
            self.assertEqual(s["by_stage"]["setup_probe"]["calls"], 1)
            with self.assertRaises(BudgetExhausted):
                b.ensure_can_start(100)

    def test_gate_reservations_prevent_overspend(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(config, "STOP_RESERVE_CNY", 0.6):
                b = BudgetLedger(Path(td) / "ledger.jsonl", limit_cny=1.0, rate=10.0)
                # limit CNY 1.0, stop reserve 0.6 CNY -> stop at 0.4 CNY
                g = BudgetGate(b)
                r1 = g.reserve(0.2)
                self.assertAlmostEqual(g.total_cny, 0.2)
                r2 = g.reserve(0.15)
                with self.assertRaises(BudgetExhausted):
                    g.reserve(0.15)
                r1.record(stage="t:ingest", qid="q", cost_usd=0.01, cost_cny=0.1, model="m")
                self.assertAlmostEqual(g.total_cny, 0.1 + 0.15)
                g.cancel(r2)
                self.assertAlmostEqual(g.total_cny, 0.1)
                self.assertEqual(b.summary()["total_cost_cny"], 0.1)

    def test_ledger_uses_official_cny_for_volcengine_tokens(self):
        with tempfile.TemporaryDirectory() as td:
            b = BudgetLedger(Path(td) / "ledger.jsonl", limit_cny=1200.0)
            entry = b.add(stage="full:ingest", qid="q", cost_usd=999.0, model=config.SYSTEM_MODEL,
                          tokens={"input": 1_000_000, "output": 1_000_000, "cacheRead": 1_000_000},
                          ts="2026-12-15T15:00:00+00:00")
            self.assertAlmostEqual(entry["cost_cny"], 5.02)
            self.assertAlmostEqual(b.total_cny, 5.02)
            self.assertAlmostEqual(b.total_usd_catalog, 999.0)


class SplitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = load_dataset()
        cls.splits = make_splits(cls.data)
        cls.by_id = {x["question_id"]: x for x in cls.data}

    def test_counts_and_membership(self):
        self.assertEqual(self.splits["counts"]["dataset"], 500)
        self.assertEqual(len(self.splits["smoke"]), 6)
        self.assertEqual(len(set(self.splits["smoke"])), 6)
        self.assertEqual(len(self.splits["pilot"]), 20)
        self.assertEqual(len(set(self.splits["pilot"])), 20)
        self.assertEqual(len(self.splits["full"]), 500)
        self.assertTrue(set(self.splits["smoke"]) <= set(self.splits["pilot"]))
        self.assertTrue(set(self.splits["pilot"]) <= set(self.splits["full"]))

    def test_smoke_covers_types_and_abstention(self):
        smoke = [self.by_id[q] for q in self.splits["smoke"]]
        self.assertEqual({x["question_type"] for x in smoke}, set(TYPE_ORDER))
        self.assertTrue(any(is_abstention(x) for x in smoke))
        pilot = [self.by_id[q] for q in self.splits["pilot"]]
        self.assertEqual({x["question_type"] for x in pilot}, set(TYPE_ORDER))
        self.assertTrue(any(is_abstention(x) for x in pilot))

    def test_deterministic(self):
        self.assertEqual(self.splits, make_splits(self.data))


class PromptAndMetricTests(unittest.TestCase):
    def test_official_prompts_all_branches(self):
        for t in TYPE_ORDER:
            p = build_prompt(question_type=t, question="Q?", answer="A!", hypothesis="H.",
                             abstention=False)
            self.assertIn("Question: Q?", p)
            self.assertIn("H.", p)
            self.assertIn("Answer yes or no only.", p)
        p = build_prompt(question_type="temporal-reasoning", question="Q", answer="A",
                         hypothesis="H", abstention=False)
        self.assertIn("do not penalize off-by-one errors", p)
        p = build_prompt(question_type="single-session-preference", question="Q", answer="Rubric",
                         hypothesis="H", abstention=False)
        self.assertIn("Rubric: Rubric", p)
        p = build_prompt(question_type="multi-session", question="Q", answer="A",
                         hypothesis="H", abstention=True)
        self.assertIn("unanswerable", p)
        self.assertIn("Explanation: A", p)

    def test_metrics_mirror_official_aggregation(self):
        def r(qid, t, label, abstention=False):
            return {"question_id": qid, "question_type": t, "label": label, "abstention": abstention}
        recs = [
            r("a", "single-session-user", True),
            r("b", "single-session-user", False),
            r("c_abs", "single-session-user", True, True),
            r("d", "multi-session", True),
            r("e", "multi-session", True),
            r("f", "knowledge-update", False),
        ]
        m = compute_metrics(recs)
        self.assertEqual(m["n_judged"], 6)
        self.assertAlmostEqual(m["overall_accuracy"], round(4 / 6, 4))
        self.assertAlmostEqual(m["task_averaged_accuracy"], round((2 / 3 + 1 + 0) / 3, 4))
        self.assertEqual(m["abstention"], {"n": 1, "correct": 1, "accuracy": 1.0})
        self.assertEqual(m["by_type"]["single-session-preference"]["n"], 0)


class SandboxTests(unittest.TestCase):
    def test_ingest_message_drops_evidence_labels(self):
        turns = [
            {"role": "user", "content": "hello", "has_answer": True},
            {"role": "assistant", "content": "hi"},
        ]
        msg = format_ingest_message("2023/05/20 (Sat) 10:00", turns)
        self.assertIn("Session date: 2023/05/20 (Sat) 10:00", msg)
        self.assertIn("hello", msg)
        self.assertNotIn("has_answer", msg)

    def test_clean_template_and_copy(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            with mock.patch.object(config, "TEMPLATE_DIR", td / "template"), \
                 mock.patch.object(config, "SANDBOX_ROOT", td / "sandboxes"):
                template = build_template()
                self.assertTrue((template / "INDEX.md").exists())
                self.assertFalse((template / "AGENTS.md").exists())
                self.assertEqual(list(template.glob("profile/*.md")), [])
                self.assertNotIn("example-", (template / "INDEX.md").read_text())
                qdir = new_sandbox("test-qid")
                self.assertTrue((qdir / "SCHEMA.md").exists())
                self.assertTrue((qdir / "scripts" / "memory-commit.sh").exists())
                result = __import__("subprocess").run(
                    ["git", "status", "--porcelain"], cwd=qdir, text=True, capture_output=True
                )
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stdout.strip(), "")


class JudgeClientTests(unittest.TestCase):
    def _call(self, payload: dict, model_price: dict):
        from eval.judge import judge_answer
        entry = {
            "question_id": "q1", "question_type": "knowledge-update",
            "question": "How many pages?", "answer": "220",
        }
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
        response.__exit__.return_value = False
        with mock.patch.object(config, "gateway", return_value=("http://127.0.0.1:1/v1", "dummy")), \
             mock.patch("eval.judge.urllib.request.urlopen", return_value=response) as urlopen:
            try:
                return judge_answer(entry=entry, hypothesis="220 pages", model_price=model_price), urlopen
            except Exception as exc:
                exc._urlopen_call = urlopen.call_args
                raise

    def test_glm_request_disables_long_reasoning_and_parses_yes(self):
        payload = {
            "model": "volcengine/glm-5-4-261123",
            "choices": [{"message": {"content": "Yes"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 436, "completion_tokens": 12,
                      "prompt_tokens_details": {"cached_tokens": 384}},
        }
        price = {"input": 1.19808, "output": 4.19328, "cacheRead": 0.29952, "cacheWrite": 0}
        result, urlopen = self._call(payload, price)
        self.assertTrue(result["label"])
        body = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(body["model"], config.JUDGE_MODEL)
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertEqual(body["temperature"], 0)
        self.assertEqual(body["max_tokens"], 128)
        self.assertAlmostEqual(result["cost_usd"], 0.00022764, places=8)

    def test_empty_content_error_keeps_usage_and_cost(self):
        from eval.judge import JudgeError
        payload = {
            "model": "volcengine/glm-5-4-261123",
            "choices": [{"message": {"content": "", "reasoning_content": "thinking"},
                         "finish_reason": "length"}],
            "usage": {"prompt_tokens": 436, "completion_tokens": 10,
                      "prompt_tokens_details": {"cached_tokens": 384}},
        }
        price = {"input": 1.19808, "output": 4.19328, "cacheRead": 0.29952, "cacheWrite": 0}
        with self.assertRaises(JudgeError) as cm:
            self._call(payload, price)
        self.assertGreater(cm.exception.cost_usd, 0)
        self.assertEqual(cm.exception.usage["completion_tokens"], 10)


if __name__ == "__main__":
    unittest.main()
