"""Nebius spend tracking + circuit breaker, built 2026-12-01 after a real
Anthropic billing outage made the team want the same thing to never happen
silently on the Nebius side. Nebius has no live balance API this app can
poll, so this is deliberately a *manual-balance* model: a superadmin reads
the real balance off the Nebius dashboard, enters it here, and this module
tracks estimated spend against it from token usage, alerts at 50/75/90% of
that balance, and refuses to place further Nebius API calls once estimated
spend reaches the balance.

This is a best-effort safety net, not a guarantee backed by Nebius's own
billing — cost is *estimated* from token counts and the PRICING table
below, which is not Nebius's own confirmed pricing (their pricing page
404'd when checked; these are third-party-aggregator-sourced rates, see
the table's own comment). It will not catch every cent of real spend, but
it will stop runaway consumption between manual balance checks, which no
other mechanism in this app currently does at all.

Persisted in the existing generic `app_settings` key-value table
(core_store.get_setting/set_setting) — no new table, reusing the same
infra the LLM provider toggle already uses. Spend is written through on
every call (not batched) so a mid-session restart (this app redeploys
often) never loses track of recent spend — the whole point is a reliable
circuit breaker, so under-persisting would be worse than one extra UPDATE
per Nebius call.
"""
from __future__ import annotations

import logging
import threading

from . import core_store

# Nebius Token Factory pricing, USD per 1,000,000 tokens (input, output).
# Confirmed first-party figures, read directly off the account's own
# Billing -> Prices page (eu-north1 region, the region this account's
# requests actually run in) on 2026-12-01. Qwen3-Embedding-8B is
# input-only billing (no output-token charge for embeddings). Re-check
# this page if Nebius revises these — no live pricing API to pull from.
#
# Keyed by exact model string, which app/config.py lets each role's env
# var override independently (READER_MODEL, GRAPH_BUILDER_MODEL, ...).
# Found live, 2026-12-01: GLM-5.3-Flash and Kimi-K3 both have hidden
# chain-of-thought that no tried extra_body shape actually disables on
# this account, making them unsuitable for the fast, high-call-volume
# roles (Answer Engine/Checker) — RETRIEVAL_MODEL and CHECKER_LLM_MODEL
# are back on Qwen3-30B-A3B-Instruct-2507 (confirmed no hidden reasoning,
# ~0.2-0.3s/call) for that reason; Kimi-K3 stays on REASONER_MODEL (the
# one call where thinking is wanted) and GLM-5.3-Flash/DeepSeek on
# READER_MODEL/GRAPH_BUILDER_MODEL. All are kept priced here regardless
# of which role currently uses which, so a reconfigured role never
# silently tracks as free spend — see record_cost()'s unknown-model
# warning for what happens when one points at a model not listed here.
PRICING_PER_1M_TOKENS: dict[str, tuple[float, float]] = {
    "Qwen/Qwen3-30B-A3B-Instruct-2507": (0.10, 0.30),
    "Qwen/Qwen3-235B-A22B-Instruct-2507": (0.20, 0.60),
    "Qwen/Qwen3-Embedding-8B": (0.01, 0.0),
    "zai-org/GLM-5.3-Flash": (0.15, 0.5),
    "moonshotai/Kimi-K3": (3.00, 15.00),
    # GRAPH_BUILDER_MODEL's replacement for the inaccessible
    # Qwen3-235B-A22B-Instruct-2507, 2026-12-01 — see nebius_budget's
    # CHANGELOG-equivalent discussion: that model isn't in this account's
    # catalog at all (confirmed via models.list(), not just a 403 on a
    # listed model), so this is a real model swap, not a pricing-only fix.
    "deepseek-ai/DeepSeek-V4.1-Flash-1017": (0.30, 1.20),
    "deepseek-ai/DeepSeek-V4.1-Flash-1017-fast": (0.60, 2.40),
    "deepseek-ai/DeepSeek-V4-Pro-0813": (1.32, 3.96),
    "nvidia/Nemotron-3.5-Super-VL": (0.20, 0.60),
}

ALERT_THRESHOLDS_PCT = (50, 75, 90)

_DEFAULT_BALANCE_USD = 95.0
_BALANCE_KEY = "nebius_budget_balance_usd"
_SPENT_KEY = "nebius_budget_spent_usd"
_ALERTED_KEY = "nebius_budget_alerted_thresholds"

_lock = threading.Lock()
_balance_usd = _DEFAULT_BALANCE_USD
_spent_usd = 0.0
_alerted: set[int] = set()
_loaded = False


class NebiusBudgetExhausted(RuntimeError):
    """Raised instead of placing a Nebius API call once tracked spend has
    reached the configured balance. Not a guarantee — see module
    docstring — but a real stop against runaway spend between manual
    balance checks."""


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """$0.0 for a model not in PRICING_PER_1M_TOKENS (an Anthropic model,
    reached through a different client class entirely — see
    llm_client.py's LLMClient vs. AnthropicLLMClient — or simply a model
    this table hasn't been updated for yet)."""
    rates = PRICING_PER_1M_TOKENS.get(model)
    if rates is None:
        return 0.0
    in_rate, out_rate = rates
    return (max(0, input_tokens) / 1_000_000) * in_rate + (max(0, output_tokens) / 1_000_000) * out_rate


def _load() -> None:
    global _balance_usd, _spent_usd, _alerted, _loaded
    with _lock:
        if _loaded:
            return
        _balance_usd = float(core_store.get_setting(_BALANCE_KEY, str(_DEFAULT_BALANCE_USD)))
        _spent_usd = float(core_store.get_setting(_SPENT_KEY, "0"))
        raw = core_store.get_setting(_ALERTED_KEY, "")
        _alerted = {int(x) for x in raw.split(",") if x.strip()}
        _loaded = True


def get_status() -> dict:
    _load()
    with _lock:
        balance, spent = _balance_usd, _spent_usd
    remaining = max(0.0, balance - spent)
    pct_used = round((spent / balance * 100), 1) if balance > 0 else 100.0
    return {
        "balance_usd": round(balance, 4),
        "spent_usd": round(spent, 4),
        "remaining_usd": round(remaining, 4),
        "pct_used": pct_used,
        "over_budget": spent >= balance,
    }


def is_over_budget() -> bool:
    _load()
    with _lock:
        return _spent_usd >= _balance_usd


def check_budget() -> None:
    """Call before every Nebius API request — see llm_client.py's
    LLMClient methods. Raises NebiusBudgetExhausted if spend has already
    reached the balance, so the call is never placed at all."""
    if is_over_budget():
        status = get_status()
        raise NebiusBudgetExhausted(
            f"Nebius budget exhausted: ${status['spent_usd']:.2f} spent of "
            f"${status['balance_usd']:.2f} balance. A superadmin needs to "
            f"check the real Nebius balance and update it in Settings "
            f"before further requests can go through."
        )


def record_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Call after every Nebius call completes (chat or embedding) with its
    real usage. Returns the incremental cost in USD (0.0 for a
    non-Nebius-priced model). Logs one audit event the first time spend
    crosses each of ALERT_THRESHOLDS_PCT for the current balance — never
    repeats an already-fired threshold until set_balance() resets it."""
    cost = estimate_cost_usd(model, input_tokens, output_tokens)
    if cost <= 0:
        # Every record_cost() caller is a real Nebius call (LLMClient is
        # the only caller — AnthropicLLMClient never reaches this), so a
        # nonzero token count that still prices at $0 means this model
        # isn't in PRICING_PER_1M_TOKENS at all, not that it's genuinely
        # free — tracked spend would silently undercount otherwise.
        if model not in PRICING_PER_1M_TOKENS and (input_tokens or output_tokens):
            logging.warning(
                "Nebius budget: no pricing for model %r — this call's spend "
                "is NOT being tracked. Add it to PRICING_PER_1M_TOKENS.", model)
        return 0.0
    _load()
    newly_crossed: list[int] = []
    with _lock:
        global _spent_usd
        _spent_usd += cost
        spent, balance = _spent_usd, _balance_usd
        pct = (spent / balance * 100) if balance > 0 else 100.0
        for threshold in ALERT_THRESHOLDS_PCT:
            if pct >= threshold and threshold not in _alerted:
                _alerted.add(threshold)
                newly_crossed.append(threshold)
        try:
            core_store.set_setting(_SPENT_KEY, str(spent))
            if newly_crossed:
                core_store.set_setting(_ALERTED_KEY, ",".join(str(t) for t in sorted(_alerted)))
        except Exception as exc:
            logging.warning("failed to persist Nebius spend: %s", exc)
    for threshold in newly_crossed:
        try:
            core_store.log(
                "system", "nebius_budget_alert",
                f"Nebius spend crossed {threshold}% of the ${balance:.2f} "
                f"balance (${spent:.2f} spent).")
        except Exception as exc:
            logging.warning("failed to log Nebius budget alert: %s", exc)
    return cost


def set_balance(new_balance_usd: float, actor: str = "superadmin") -> dict:
    """Superadmin action: records the real current Nebius balance (read
    off Nebius's own dashboard) and resets the spend counter to $0 — this
    is a fresh reading, not a top-up delta, so entering it always starts
    tracking clean from this point."""
    if new_balance_usd < 0:
        raise ValueError("balance must be >= 0")
    _load()
    with _lock:
        global _balance_usd, _spent_usd, _alerted
        old_balance = _balance_usd
        _balance_usd = float(new_balance_usd)
        _spent_usd = 0.0
        _alerted = set()
        core_store.set_setting(_BALANCE_KEY, str(_balance_usd))
        core_store.set_setting(_SPENT_KEY, "0")
        core_store.set_setting(_ALERTED_KEY, "")
    try:
        core_store.log(
            actor, "nebius_budget_balance_set",
            f"Nebius balance updated: ${old_balance:.2f} -> ${new_balance_usd:.2f} "
            f"(spend counter reset to $0).")
    except Exception as exc:
        logging.warning("failed to log Nebius balance update: %s", exc)
    return get_status()
