"""Tests for the hypothesis ledger + sealed-window judge."""

from __future__ import annotations

import numpy as np
import pandas as pd

from zambahola_beta.hypotheses import Hypothesis, Ledger, Windows, judge


def _hyp(hid="H-T1", mech="entry.filter.test", params=None, criteria=None):
    return Hypothesis(hid, "تجربة", mech,
                      causal_claim="chop entries bleed; this gate blocks them",
                      regime_scope="chop", decision_data="daily closes",
                      falsify_when="sharpe worse", params=params or {"x": 1},
                      criteria=criteria or {})


def test_register_refuses_mechanism_free_tweaks(tmp_path):
    led = Ledger(tmp_path / "h.jsonl")
    h = _hyp()
    h.causal_claim = "  "
    r = led.register(h)
    assert not r["ok"] and "causal_claim" in r["error"]


def test_register_dedups_same_family_same_params(tmp_path):
    led = Ledger(tmp_path / "h.jsonl")
    assert led.register(_hyp("H-T1"))["ok"]
    r = led.register(_hyp("H-T2"))  # same mechanism family + identical params
    assert not r["ok"] and r["prior"] == "H-T1"
    # same family, different params -> allowed (a genuinely different variant)
    assert led.register(_hyp("H-T3", params={"x": 2}))["ok"]
    # persisted across reload
    led2 = Ledger(tmp_path / "h.jsonl")
    assert not led2.register(_hyp("H-T4"))["ok"]


def test_window_burning_blocks_family_reuse(tmp_path):
    win = Windows(tmp_path / "w.json")
    win.burn("2022-01-01", "2026-08-01", "entry.filter", "H-T1")
    assert win.is_burned("2023-01-01", "2025-01-01", "entry.filter")      # inside
    assert not win.is_burned("2026-08-02", "2026-12-01", "entry.filter")  # new future
    assert not win.is_burned("2023-01-01", "2025-01-01", "book.short")    # other family


def _fake_backtest(metrics_by_marker):
    """backtest_fn stub: reads params['marker'] to return canned metrics."""
    def fn(frames, **params):
        m = dict(metrics_by_marker[params.get("marker", "base")])
        n = 60
        eq = np.cumprod(1 + np.random.default_rng(1).normal(0.001, 0.01, n))
        m.setdefault("equity_curve", list(eq))
        m["ok"] = True
        return m
    return fn


def _frames():
    t = pd.date_range("2024-01-01", periods=400, freq="D", tz="UTC")
    return {"BTCUSDT": pd.DataFrame({"open_time": t, "close": np.linspace(100, 200, 400)})}


def test_judge_enforces_criteria_and_burns_window(tmp_path):
    led = Ledger(tmp_path / "h.jsonl")
    win = Windows(tmp_path / "w.json")
    fn = _fake_backtest({
        "base": {"sharpe": 1.0, "max_drawdown": -0.40, "total_return": 3.0},
        "v": {"sharpe": 1.2, "max_drawdown": -0.38, "total_return": 3.5},
    })
    h = _hyp("H-J1", params={"marker": "v"},
             criteria={"min_sharpe_delta": 0.1, "max_mdd_worsening": 0.0})
    led.register(h)
    base = {"marker": "base"}
    r = judge(_frames(), h, base, led, win,
              window_start="2024-06-01", window_end="2024-12-01", backtest_fn=fn)
    assert r["ok"] and r["verdict"] == "PASS"
    # window is now burned for the family -> second judgment refused
    h2 = _hyp("H-J2", params={"marker": "v", "y": 9},
              criteria={"min_sharpe_delta": 0.1})
    led.register(h2)
    r2 = judge(_frames(), h2, base, led, win,
               window_start="2024-06-01", window_end="2024-12-01", backtest_fn=fn)
    assert not r2["ok"] and "burned" in r2["error"]


def test_judge_fails_variant_below_bar_and_refuses_no_criteria(tmp_path):
    led = Ledger(tmp_path / "h.jsonl")
    win = Windows(tmp_path / "w.json")
    fn = _fake_backtest({
        "base": {"sharpe": 1.0, "max_drawdown": -0.40, "total_return": 3.0},
        "v": {"sharpe": 1.02, "max_drawdown": -0.55, "total_return": 3.2},
    })
    h = _hyp("H-J3", mech="exit.trailing.test", params={"marker": "v"},
             criteria={"min_sharpe_delta": 0.1, "max_mdd_worsening": 0.02})
    led.register(h)
    r = judge(_frames(), h, {"marker": "base"}, led, win,
              window_start="2025-01-01", window_end="2025-06-01", backtest_fn=fn)
    assert r["ok"] and r["verdict"] == "FAIL"
    row = [e for e in led.entries if e["id"] == "H-J3"][0]
    assert row["status"] == "REJECTED"
    h2 = _hyp("H-J4", mech="exposure.regime.test", params={"marker": "v"}, criteria={})
    led.register(h2)
    r2 = judge(_frames(), h2, {"marker": "base"}, led, win,
               window_start="2025-01-01", window_end="2025-06-01", backtest_fn=fn)
    assert not r2["ok"] and "criteria" in r2["error"]
