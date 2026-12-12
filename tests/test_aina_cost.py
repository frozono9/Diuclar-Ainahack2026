import json
import tempfile
import unittest
from pathlib import Path

from eval.aina.cost import calculate


class AinaCostTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.trace = self.root / "trials.jsonl"
        self.fx = {"eur_per_usd": 0.9, "source": "Test scenario"}
        self.profile = {"trace": self.trace.name, "planned_trials": 2, "outcome_basis": "text",
                        "charges": []}

    def write_trials(self, *statuses):
        rows = ({"profile": "model", "task": task, "trial": 1, "attempt": attempt, "status": status}
                for task, attempt, status in statuses)
        self.trace.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def cost(self, scope="text"):
        return calculate({"fx": self.fx, "scope": scope, "profiles": {"model": self.profile}}, self.root)["profiles"]["model"]

    def test_bill_failed_attempts_and_count_recovered_success_once(self):
        self.write_trials(("a", 1, "infrastructure"), ("a", 2, "pass"), ("b", 1, "fail"))
        self.profile["charges"] = [{
            "kind": "metered", "covers": ["llm"], "source": "Provider invoice",
            "rates": [{"unit": "uncached input tokens", "quantity": 3000, "per": 1_000_000,
                       "price": 4, "currency": "USD"},
                      {"unit": "output tokens", "quantity": 1000, "per": 1_000_000,
                       "price": 2, "currency": "EUR"}],
        }]
        result = self.cost()
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["confirmed_successes"], 1)
        self.assertEqual(result["final_status"], {"pass": 1, "fail": 1})
        self.assertEqual(result["attempt_status"], {"infrastructure": 1, "pass": 1, "fail": 1})
        self.assertAlmostEqual(result["cost_per_attempt"]["eur"], 0.0128 / 3)
        self.assertAlmostEqual(result["cost_per_success"]["eur"], 0.0128)

    def test_capacity_divides_by_occupied_slots_and_counts_shared_gpu_once(self):
        self.write_trials(("a", 1, "pass"), ("b", 1, "fail"))
        self.profile["charges"] = [{
            "kind": "h100", "covers": ["llm", "asr", "tts"], "source": "H100 scenario",
            "price_per_gpu_hour": 3.6, "currency": "USD", "gpus": 1,
            "concurrency": 2, "slot_utilization": 0.5, "seconds": {"mean_attempt": 50},
        }]
        result = self.cost(scope="voice")
        self.assertAlmostEqual(result["charges"][0]["allocated_seconds"], 100)
        self.assertAlmostEqual(result["cost_per_attempt"]["usd"], 0.05)
        self.assertAlmostEqual(result["cost_per_success"]["eur"], 0.09)

        self.profile["charges"].append({"kind": "metered", "covers": ["tts"], "source": "Voice provider"})
        with self.assertRaisesRegex(ValueError, "overlapping.*tts"):
            self.cost(scope="voice")

    def test_wall_seconds_are_already_billed_and_zero_success_is_undefined(self):
        self.write_trials(("a", 1, "fail"), ("b", 1, "needs_review"))
        self.profile["charges"] = [{
            "kind": "h100", "covers": ["llm"], "source": "H100 allocation",
            "price_per_gpu_hour": 2, "currency": "EUR", "gpus": 2,
            "concurrency": 8, "slot_utilization": 0.5, "seconds": {"allocated": 900},
        }]
        result = self.cost()
        self.assertEqual(result["total"]["eur"], 1)
        self.assertEqual(result["cost_per_attempt"]["eur"], 0.5)
        self.assertIsNone(result["cost_per_success"])

    def test_unpriced_stages_hide_total_but_keep_observed_outcomes(self):
        self.write_trials(("a", 1, "pass"))
        result = self.cost(scope="voice")
        self.assertEqual(result["confirmed_successes"], 1)
        self.assertEqual(result["missing_trials"], 1)
        self.assertEqual(result["unpriced_components"], ["asr", "llm", "tts"])
        self.assertIsNone(result["cost_per_attempt"])
        self.assertIsNone(result["cost_per_success"])

    def test_duplicate_attempt_or_orphan_retry_is_rejected(self):
        self.write_trials(("a", 1, "pass"), ("a", 1, "pass"))
        with self.assertRaisesRegex(ValueError, "duplicate attempt"):
            self.cost()
        self.write_trials(("a", 2, "pass"))
        with self.assertRaisesRegex(ValueError, "missing attempt"):
            self.cost()

    def test_trace_turn_timing_requires_complete_attempts(self):
        rows = [
            {"profile": "model", "task": task, "trial": 1, "status": "pass",
             "turns": [{"latency_without_local_queue_ms": ms, "latency_ms": 1500} for ms in latencies]}
            for task, latencies in (("a", [800, 200]), ("b", [1000]))
        ]
        self.trace.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.profile["charges"] = [{
            "kind": "h100", "covers": ["llm"], "source": "H100 scenario",
            "price_per_gpu_hour": 3.6, "currency": "USD", "gpus": 1,
            "concurrency": 4, "slot_utilization": 0.5, "seconds": {"trace_turns": True},
        }]
        result = self.cost()
        self.assertEqual(result["charges"][0]["allocated_seconds"], 1)
        self.assertAlmostEqual(result["cost_per_attempt"]["usd"], 0.0005)
        rows[1]["execution_error"] = "infrastructure"
        self.trace.write_text("".join(json.dumps(row) + "\n" for row in rows))
        with self.assertRaisesRegex(ValueError, "full attempt timings"):
            self.cost()
