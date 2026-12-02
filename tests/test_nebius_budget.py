import os
import unittest
from unittest.mock import patch

os.environ.setdefault("NEBIUS_API_KEY", "test")

from app import nebius_budget


class _FakeSettings:
    """Stands in for core_store.get_setting/set_setting against a plain dict,
    so these tests don't need a real Postgres connection."""

    def __init__(self):
        self.values: dict[str, str] = {}

    def get(self, key, default):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class NebiusBudgetTestCase(unittest.TestCase):
    def setUp(self):
        self.settings = _FakeSettings()
        self.logged: list[tuple[str, str, str]] = []
        patcher_get = patch("app.nebius_budget.core_store.get_setting", side_effect=self.settings.get)
        patcher_set = patch("app.nebius_budget.core_store.set_setting", side_effect=self.settings.set)
        patcher_log = patch("app.nebius_budget.core_store.log", side_effect=lambda a, b, c: self.logged.append((a, b, c)))
        self.addCleanup(patcher_get.stop)
        self.addCleanup(patcher_set.stop)
        self.addCleanup(patcher_log.stop)
        patcher_get.start()
        patcher_set.start()
        patcher_log.start()

        # Reset module-level state so tests don't leak into each other.
        nebius_budget._loaded = False
        nebius_budget._balance_usd = nebius_budget._DEFAULT_BALANCE_USD
        nebius_budget._spent_usd = 0.0
        nebius_budget._alerted = set()


class EstimateCostTests(NebiusBudgetTestCase):
    def test_known_model_computes_cost(self):
        cost = nebius_budget.estimate_cost_usd("Qwen/Qwen3-Embedding-8B", 1_000_000, 0)
        in_rate, _ = nebius_budget.PRICING_PER_1M_TOKENS["Qwen/Qwen3-Embedding-8B"]
        self.assertAlmostEqual(cost, in_rate)

    def test_unknown_model_is_free(self):
        self.assertEqual(nebius_budget.estimate_cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000), 0.0)

    def test_zero_tokens_is_free(self):
        self.assertEqual(nebius_budget.estimate_cost_usd("Qwen/Qwen3-Embedding-8B", 0, 0), 0.0)


class RecordCostTests(NebiusBudgetTestCase):
    def test_accumulates_spend_and_persists(self):
        model = "Qwen/Qwen3-235B-A22B-Instruct-2507"
        in_rate, out_rate = nebius_budget.PRICING_PER_1M_TOKENS[model]
        nebius_budget.record_cost(model, 1_000_000, 1_000_000)
        status = nebius_budget.get_status()
        self.assertAlmostEqual(status["spent_usd"], in_rate + out_rate)
        self.assertEqual(float(self.settings.values[nebius_budget._SPENT_KEY]), status["spent_usd"])

    def test_unpriced_model_does_not_move_spend(self):
        nebius_budget.record_cost("claude-sonnet-5-5", 1_000_000, 1_000_000)
        self.assertEqual(nebius_budget.get_status()["spent_usd"], 0.0)

    def test_crossing_a_threshold_logs_once(self):
        nebius_budget.set_balance(10.0)
        self.logged.clear()
        model = "Qwen/Qwen3-235B-A22B-Instruct-2507"
        # Drive spend to 60% of the $10 balance -> crosses the 50% threshold.
        in_rate, _ = nebius_budget.PRICING_PER_1M_TOKENS[model]
        tokens_for_6_dollars = int(6 / in_rate * 1_000_000)
        nebius_budget.record_cost(model, tokens_for_6_dollars, 0)
        alerts = [entry for entry in self.logged if entry[1] == "nebius_budget_alert"]
        self.assertEqual(len(alerts), 1)
        # A second call that doesn't cross a new threshold logs nothing more.
        nebius_budget.record_cost(model, 1, 0)
        alerts_after = [entry for entry in self.logged if entry[1] == "nebius_budget_alert"]
        self.assertEqual(len(alerts_after), 1)


class BudgetGateTests(NebiusBudgetTestCase):
    def test_under_budget_does_not_raise(self):
        nebius_budget.check_budget()  # no exception

    def test_over_budget_raises_and_blocks(self):
        nebius_budget.set_balance(1.0)
        model = "Qwen/Qwen3-235B-A22B-Instruct-2507"
        in_rate, _ = nebius_budget.PRICING_PER_1M_TOKENS[model]
        tokens_for_1_dollar = int(1 / in_rate * 1_000_000) + 1
        nebius_budget.record_cost(model, tokens_for_1_dollar, 0)
        self.assertTrue(nebius_budget.is_over_budget())
        with self.assertRaises(nebius_budget.NebiusBudgetExhausted):
            nebius_budget.check_budget()


class SetBalanceTests(NebiusBudgetTestCase):
    def test_resets_spend_and_alerts(self):
        model = "Qwen/Qwen3-235B-A22B-Instruct-2507"
        nebius_budget.record_cost(model, 10_000_000, 0)
        self.assertGreater(nebius_budget.get_status()["spent_usd"], 0.0)

        nebius_budget.set_balance(200.0)
        status = nebius_budget.get_status()
        self.assertEqual(status["balance_usd"], 200.0)
        self.assertEqual(status["spent_usd"], 0.0)
        self.assertEqual(nebius_budget._alerted, set())

    def test_rejects_negative_balance(self):
        with self.assertRaises(ValueError):
            nebius_budget.set_balance(-5.0)

    def test_token_tracker_per_model_and_subagent_costs(self):
        from app import token_tracker
        token_tracker.record_tokens("reasoner", 10_000, 2_000, "deepseek-ai/DeepSeek-V4.1-Flash-1017")
        data = token_tracker.get_agent_models_and_tokens()
        reasoner = next(a for a in data["agents"] if a["role"] == "reasoner")
        self.assertGreater(reasoner["cost_usd"], 0.0)
        self.assertEqual(reasoner["last_total_tokens"], 12_000)
        self.assertGreater(reasoner["avg_tokens_per_call"], 0.0)
        model_row = next(m for m in data["models"] if m["model"] == "deepseek-ai/DeepSeek-V4.1-Flash-1017")
        self.assertEqual(model_row["last_total_tokens"], 12_000)
        self.assertGreater(model_row["cost_usd"], 0.0)
        self.assertIn("Reasoner", model_row["roles"])


if __name__ == "__main__":
    unittest.main()
