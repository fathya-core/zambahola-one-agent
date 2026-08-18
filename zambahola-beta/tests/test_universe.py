"""Tests for the market-wide trend scanner."""

from __future__ import annotations

import numpy as np
import pandas as pd

from zambahola_beta.universe import (
    fetch_top_symbols,
    market_regime,
    scan,
    trend_score,
)


def _frame(values: np.ndarray) -> pd.DataFrame:
    t = pd.date_range("2023-01-01", periods=len(values), freq="D")
    return pd.DataFrame({"open_time": t, "close": values})


def _frames() -> dict[str, pd.DataFrame]:
    n = 260
    up = np.linspace(100.0, 300.0, n)        # strong uptrend, high momentum
    up_mild = np.linspace(100.0, 150.0, n)   # mild uptrend, lower momentum
    down = np.linspace(300.0, 100.0, n)      # downtrend -> should be cash
    return {"UPUSDT_X": _frame(up), "MILDUSDT": _frame(up_mild), "DOWNUSDT_X": _frame(down)}


def test_trend_score_directions():
    f = _frames()
    up = trend_score(f["UPUSDT_X"]["close"].reset_index(drop=True))
    down = trend_score(f["DOWNUSDT_X"]["close"].reset_index(drop=True))
    assert up["consensus"] >= 0.75 and up["momentum"] > 0
    assert down["consensus"] <= 0.25 and down["momentum"] < 0


def test_scan_picks_uptrends_and_ranks_smart():
    # disable the correlation filter here (synthetic linear coins are ~identical)
    res = scan(_frames(), top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0, min_vol=0.0)
    assert res["scanned"] == 3
    # downtrend coin must not be funded
    assert "DOWNUSDT_X" not in res["targets"]
    # both uptrends funded; book sums to max_total * regime. With 1 of 3 coins in a
    # downtrend, market breadth trims the regime below 1.0 (multi-factor regime).
    assert set(res["targets"]) == {"UPUSDT_X", "MILDUSDT"}
    assert abs(sum(res["targets"].values()) - res["regime"]) < 1e-6
    # smart ranking: an invested uptrend on top, the downtrend last and in cash
    assert res["ranked"][0]["action"] == "INVEST"
    assert res["ranked"][-1]["symbol"] == "DOWNUSDT_X"
    assert res["ranked"][-1]["action"] == "CASH"


def test_scan_exclude_falls_through_to_next_best():
    """A banned top pick must not just idle capital — the excluded coin drops out
    of picks and the next-best uptrend gets funded instead."""
    n = 260
    frames = {
        "TOPUSDT": _frame(np.linspace(100.0, 400.0, n)),   # strongest uptrend
        "NEXTUSDT": _frame(np.linspace(100.0, 250.0, n)),  # solid uptrend
    }
    full = scan(frames, top_n=1, max_total=1.0, max_correlation=1.0, min_vol=0.0)
    picked = next(iter(full["targets"]))            # whichever the scan ranks first
    other = "NEXTUSDT" if picked == "TOPUSDT" else "TOPUSDT"
    # ban the winning pick -> the slot should go to the other, not to cash
    ex = scan(frames, top_n=1, max_total=1.0, max_correlation=1.0, min_vol=0.0,
              exclude={picked})
    assert picked not in ex["targets"]
    assert other in ex["targets"]


def test_scan_rejections_name_the_decisive_gate():
    """Every unfunded coin gets a WHY: banned coins say so, downtrends name the
    weak consensus, and one-day pumps name the pump filter (observability layer
    behind the dashboard's 'لماذا لا يشتريها؟' panel)."""
    n = 260
    pump = np.linspace(100.0, 112.0, n)
    pump[-7:-1] = np.linspace(112.0, 108.0, 6)  # 6-day soft pullback (dead base)
    pump[-1] = pump[-2] * 1.30                   # +30% single-day spike
    frames = {
        "TOPUSDT": _frame(np.linspace(100.0, 400.0, n)),
        "BANUSDT": _frame(np.linspace(100.0, 300.0, n)),
        "DOWNUSDT_X": _frame(np.linspace(300.0, 100.0, n)),
        "PUMPXUSDT": _frame(pump),
    }
    res = scan(frames, top_n=4, max_total=1.0, max_correlation=1.0, min_vol=0.0,
               exclude={"BANUSDT"}, max_spike_1d=0.10, spike_base_max=0.0)
    why = {x["symbol"]: x["why"] for x in res["rejections"]}
    assert "محظورة" in why["BANUSDT"]
    assert "توافق" in why["DOWNUSDT_X"] or "زخم" in why["DOWNUSDT_X"]
    assert "المضخة" in why["PUMPXUSDT"]
    assert "TOPUSDT" in res["targets"] and "TOPUSDT" not in why


def test_vol_power_shifts_weight_away_from_hypervol_coin():
    """A higher vol_power should reduce the weight share of a very volatile coin
    relative to a calmer uptrend of similar trend strength."""
    n = 260
    rng = np.random.default_rng(0)
    calm = np.linspace(100.0, 240.0, n) * (1 + rng.normal(0, 0.005, n)).cumprod()
    wild = np.linspace(100.0, 240.0, n) * (1 + rng.normal(0, 0.06, n)).cumprod()
    frames = {"CALMUSDT": _frame(calm), "WILDUSDT": _frame(wild)}

    def share(vp):
        r = scan(frames, top_n=2, target_vol=0.6, max_total=1.0, max_correlation=1.0,
                 min_vol=0.0, min_consensus=0.0, vol_power=vp)
        t = r["targets"]
        tot = sum(t.values()) or 1.0
        return t.get("WILDUSDT", 0.0) / tot

    low = share(1.0)
    high = share(2.5)
    # stronger vol penalty -> wild coin gets a smaller slice of the book
    assert high <= low + 1e-9


def test_vol_aware_cap_tightens_ceiling_for_volatile_coin():
    """cap_vol_ref shrinks the per-coin ceiling for a coin whose vol exceeds the ref."""
    n = 260
    rng = np.random.default_rng(1)
    calm = np.linspace(100.0, 260.0, n) * (1 + rng.normal(0, 0.004, n)).cumprod()
    wild = np.linspace(100.0, 320.0, n) * (1 + rng.normal(0, 0.07, n)).cumprod()
    frames = {"CALMUSDT": _frame(calm), "WILDUSDT": _frame(wild)}
    # without vol-aware cap, the strong wild coin can hit the flat 0.5 cap
    base = scan(frames, top_n=2, target_vol=0.6, max_total=1.0, max_correlation=1.0,
                min_vol=0.0, min_consensus=0.0, max_weight=0.5, cap_vol_ref=0.0)
    capped = scan(frames, top_n=2, target_vol=0.6, max_total=1.0, max_correlation=1.0,
                  min_vol=0.0, min_consensus=0.0, max_weight=0.5, cap_vol_ref=1.0)
    assert capped["targets"].get("WILDUSDT", 0.0) <= base["targets"].get("WILDUSDT", 0.0) + 1e-9


def test_scan_concentration_cap_limits_single_weight():
    # with a hard cap, no single coin may exceed max_weight of the book
    res = scan(_frames(), top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
               min_vol=0.0, max_weight=0.4)
    assert res["targets"]
    assert max(res["targets"].values()) <= 0.4 + 1e-9


def test_scan_skips_coin_rolling_over_short_term():
    # 90d uptrend (consensus high) but the last ~30 bars are falling -> mom30 < 0,
    # so the quality gate must refuse it even though the medium trend is still up.
    n = 260
    base = np.linspace(100.0, 300.0, n - 20)
    dip = np.linspace(300.0, 262.0, 20)
    rollover = np.concatenate([base, dip])
    up = np.linspace(100.0, 320.0, n)
    frames = {"ROLLUSDT": _frame(rollover), "UPUSDT_X": _frame(up)}
    res = scan(frames, top_n=5, max_correlation=1.0, min_vol=0.0)
    assert "UPUSDT_X" in res["targets"]
    assert "ROLLUSDT" not in res["targets"]


def _rollover_frames():
    """A calm, trend-confirmed coin whose last ~30 bars softened (mom30<=0) but did
    NOT collapse, plus a strong clean uptrend to anchor the book."""
    n = 260
    base = np.linspace(100.0, 300.0, n - 20)
    dip = np.linspace(300.0, 285.0, 20)  # gentle 5% pullback -> soft-negative mom30
    rollover = np.concatenate([base, dip])
    up = np.linspace(100.0, 320.0, n)
    return {"ROLLUSDT": _frame(rollover), "UPUSDT_X": _frame(up)}


def test_starter_off_keeps_rollover_coin_in_cash():
    # default behaviour: a coin rolling over short-term is refused entirely
    res = scan(_rollover_frames(), top_n=5, max_correlation=1.0, min_vol=0.0,
               starter_frac=0.0)
    assert "ROLLUSDT" not in res["targets"]


def test_starter_on_funds_calm_rollover_coin():
    # with a starter fraction, the calm confirmed uptrend gets an allocation instead
    # of sitting in cash
    st = scan(_rollover_frames(), top_n=5, max_correlation=1.0, min_vol=0.0,
              starter_frac=0.5)
    assert "ROLLUSDT" in st["targets"]
    assert st["targets"]["ROLLUSDT"] > 0.0


def test_starter_deploys_idle_cash_when_full_picks_are_capped():
    """The real value: when the only full pick is hyper-volatile it gets cap-trimmed
    (vol-aware cap) and leaves idle cash. A CALM starter has a loose cap, so it soaks
    up that trimmed budget -> more of the book is deployed instead of sitting out."""
    n = 260
    rng = np.random.default_rng(7)
    # hyper-volatile clean uptrend -> passes mom30 gate but gets cap-trimmed hard
    wild = np.linspace(100.0, 400.0, n) * (1 + rng.normal(0, 0.09, n)).cumprod()
    # calm confirmed uptrend that softened short-term -> a starter candidate
    base = np.linspace(100.0, 300.0, n - 20)
    dip = np.linspace(300.0, 288.0, 20)
    calm_roll = np.concatenate([base, dip]) * (1 + rng.normal(0, 0.003, n)).cumprod()
    frames = {"WILDUSDT": _frame(wild), "CALMUSDT": _frame(calm_roll)}
    common = dict(top_n=5, max_correlation=1.0, min_vol=0.0, max_weight=0.35,
                  cap_vol_ref=1.5, vol_power=2.0, use_regime=False)
    off = scan(frames, starter_frac=0.0, **common)
    on = scan(frames, starter_frac=0.5, **common)
    # starter on deploys strictly more of the book than the cash-heavy default
    assert sum(on["targets"].values()) > sum(off["targets"].values()) + 1e-6
    assert "CALMUSDT" in on["targets"]


def test_starter_regime_gate_suppresses_in_weak_market():
    # the regime gate must switch starters OFF when the market is not risk-on enough,
    # even though the coin would otherwise qualify (this removes the choppy-market drag).
    # A downtrending leader (BTC) drags the regime below the gate.
    n = 260
    base = np.linspace(100.0, 300.0, n - 20)
    dip = np.linspace(300.0, 285.0, 20)
    frames = {
        "BTCUSDT": _frame(np.linspace(400.0, 120.0, n)),   # leader DOWN -> weak regime
        "UPUSDT_X": _frame(np.linspace(100.0, 320.0, n)),  # a real uptrend to anchor
        "ROLLUSDT": _frame(np.concatenate([base, dip])),   # calm rollover -> starter cand.
    }
    weak = scan(frames, top_n=5, max_correlation=1.0, min_vol=0.0, starter_frac=0.5)
    assert weak["regime"] < 0.65  # market is not risk-on
    ungated = scan(frames, top_n=5, max_correlation=1.0, min_vol=0.0,
                   starter_frac=0.5, starter_regime_min=0.0)
    gated = scan(frames, top_n=5, max_correlation=1.0, min_vol=0.0,
                 starter_frac=0.5, starter_regime_min=0.65)
    assert "ROLLUSDT" in ungated["targets"]      # no gate -> starter fires
    assert "ROLLUSDT" not in gated["targets"]    # gate -> suppressed in the weak market


def test_starter_refuses_collapsing_coin():
    # a coin that fell hard (>10% in 30d) must NOT be started even with starter on
    n = 260
    base = np.linspace(100.0, 300.0, n - 20)
    crash = np.linspace(300.0, 230.0, 20)  # ~23% drop -> below starter_min_mom30
    collapsing = np.concatenate([base, crash])
    up = np.linspace(100.0, 320.0, n)
    frames = {"CRASHUSDT": _frame(collapsing), "UPUSDT_X": _frame(up)}
    res = scan(frames, top_n=5, max_correlation=1.0, min_vol=0.0,
               starter_frac=0.5, starter_min_mom30=-0.10)
    assert "CRASHUSDT" not in res["targets"]


def test_trend_score_drawdown_from_high():
    close = pd.Series(np.concatenate([np.linspace(100.0, 300.0, 200),
                                      np.linspace(300.0, 210.0, 30)]))
    s = trend_score(close)
    assert s["dd_high"] <= -0.25  # ~30% below the recent 300 high


def test_scan_trailing_stop_excludes_crashed_coin():
    # rose to a high then fell ~28% off it within the 60-bar window
    close = np.concatenate([
        np.linspace(100.0, 280.0, 160),
        np.linspace(280.0, 360.0, 40),
        np.linspace(360.0, 260.0, 30),
    ])
    res = scan({"CRASHUSDT": _frame(close)}, top_n=5, stop_pct=0.25)
    assert "CRASHUSDT" not in res["targets"]
    row = next(r for r in res["ranked"] if r["symbol"] == "CRASHUSDT")
    assert row["dd_high"] <= -0.25


def test_scan_funded_coins_are_near_highs():
    res = scan(_frames(), stop_pct=0.25, min_vol=0.0)
    for r in res["ranked"]:
        if r["symbol"] in res["targets"]:
            assert r["dd_high"] > -0.25  # never funds a coin past its stop


def test_trend_score_reports_spike_and_base():
    """ret1d and base_prior isolate a one-day pump from a sustained trend."""
    n = 260
    pump = np.linspace(100.0, 112.0, n)
    pump[-7:-1] = np.linspace(112.0, 108.0, 6)   # soft 6-day pullback (dead base)
    pump[-1] = pump[-2] * 1.44                    # +44% single-day spike
    s = trend_score(pd.Series(pump).reset_index(drop=True))
    assert s["ret1d"] >= 0.20 and s["base_prior"] <= 0.0  # pump signature


def test_scan_rejects_single_day_pump_keeps_real_trend():
    """DODO trap: a +44% one-day spike flips consensus->1.0 so the old gate buys the
    top. The pump filter rejects it while keeping a genuine sustained uptrend (DEXE)."""
    n = 260
    real = np.linspace(100.0, 300.0, n)          # sustained multi-week climb
    pump = np.linspace(100.0, 112.0, n)          # gentle base ...
    pump[-7:-1] = np.linspace(112.0, 108.0, 6)   # ... 6-day soft pullback (dead base)
    pump[-1] = pump[-2] * 1.44                    # ... then +44% single-day spike
    frames = {"REALUSDT": _frame(real), "PUMPUSDT": _frame(pump)}
    off = scan(frames, top_n=5, max_correlation=1.0, min_vol=0.0, max_spike_1d=0.0)
    on = scan(frames, top_n=5, max_correlation=1.0, min_vol=0.0,
              max_spike_1d=0.20, spike_base_max=0.0)
    assert "PUMPUSDT" in off["targets"]      # old gate buys the pump (the DODO trap)
    assert "PUMPUSDT" not in on["targets"]   # filter rejects the one-day pump
    assert "REALUSDT" in on["targets"]       # the genuine trend is preserved


def test_scan_rejects_bounce_inside_downtrend_at_tight_threshold():
    """KAITO trap (2026-08-02): a +12.9% one-day BOUNCE on a -10% prior-6d base
    slipped under the 20% spike threshold, we bought the dead-cat top and bled
    -11.5% the same day. At the tightened 10% threshold the bounce is rejected;
    a real trend with a strong day on a POSITIVE base still passes."""
    n = 260
    real = np.linspace(100.0, 300.0, n)              # sustained climb, positive base
    kaito = np.full(n, 100.0)
    kaito[:-9] = np.linspace(80.0, 129.0, n - 9)     # old run-up to the peak
    # replicate the actual closes: chop down 118→107→126→111→107, then +12.9% bounce
    kaito[-9:] = [129.0, 120.4, 125.6, 111.1, 106.5, 106.5, 106.5, 106.5, 120.2]
    frames = {"REALUSDT": _frame(real), "KAITOUSDT": _frame(kaito)}
    new = scan(frames, top_n=5, max_correlation=1.0, min_vol=0.0,
               max_spike_1d=0.10, spike_base_max=0.0)
    assert "KAITOUSDT" not in new["targets"]  # bounce-on-weak-base rejected
    assert "REALUSDT" in new["targets"]       # genuine trend still funded


def test_scan_diversification_skips_correlated():
    rng = np.random.default_rng(0)
    n = 260
    shocks_a = rng.normal(0.005, 0.012, n)          # uptrend + noise
    a = 100 * np.cumprod(1 + shocks_a)
    b = 100 * np.cumprod(1 + shocks_a + rng.normal(0, 0.0004, n))  # ~ same shocks -> corr
    c = 100 * np.cumprod(1 + rng.normal(0.005, 0.012, n))          # independent uptrend
    frames = {"AUSDT": _frame(a), "BUSDT": _frame(b), "CUSDT": _frame(c)}
    res = scan(frames, top_n=2, max_correlation=0.8)
    picks = set(res["targets"])
    # the independent coin is kept; the two near-identical coins aren't both funded
    assert "CUSDT" in picks
    assert not ({"AUSDT", "BUSDT"} <= picks)


def test_scan_hysteresis_keeps_held_coin():
    rng = np.random.default_rng(2)
    n = 260

    def s(drift: float) -> np.ndarray:
        return 100 * np.cumprod(1 + rng.normal(drift, 0.01, n))

    frames = {f"C{i}USDT": _frame(s(0.006 - i * 0.0004)) for i in range(6)}
    base = scan(frames, top_n=4, max_correlation=1.0, held=set())
    # a coin that was eligible but did NOT make the top 4
    eligible = [r["symbol"] for r in base["ranked"] if r["action"] in ("INVEST", "UPTREND")]
    not_picked = [s for s in eligible if s not in base["targets"]]
    assert not_picked, "need an eligible-but-unpicked coin for this test"
    cand = not_picked[0]
    # holding it -> hysteresis keeps it in the book (no churn on a borderline rank)
    kept = scan(frames, top_n=4, max_correlation=1.0, held={cand}, hold_buffer=2)
    assert cand in kept["targets"]


def test_scan_all_down_goes_cash():
    n = 260
    down = {"AUSDT": _frame(np.linspace(200.0, 100.0, n)),
            "BUSDT": _frame(np.linspace(300.0, 90.0, n))}
    res = scan(down, top_n=5)
    assert res["targets"] == {}
    assert res["cash_weight"] == 1.0


def test_scan_respects_max_total_leverage():
    # book scales with max_total (leverage) * regime; assert it tracks the cap
    res = scan(_frames(), top_n=5, max_total=2.0, max_correlation=1.0, min_vol=0.0)
    assert abs(sum(res["targets"].values()) - 2.0 * res["regime"]) < 1e-6


def test_market_regime_scales_with_leader():
    n = 260
    up = _frame(np.linspace(100.0, 300.0, n))
    down = _frame(np.linspace(300.0, 100.0, n))
    assert market_regime({"BTCUSDT": up}) > 0.9     # BTC up -> risk on
    assert market_regime({"BTCUSDT": down}) < 0.5   # BTC down -> risk off
    assert market_regime({}) == 1.0                 # unknown -> neutral


def test_scan_regime_cuts_exposure_when_btc_weak():
    n = 260
    frames = {
        "BTCUSDT": _frame(np.linspace(300.0, 100.0, n)),     # market leader DOWN
        "ALTUSDT": _frame(np.linspace(100.0, 320.0, n)),     # a strong alt uptrend
    }
    res = scan(frames, top_n=5, max_total=1.0, min_vol=0.0)
    # alt still funded, but total exposure is scaled down by the risk-off regime.
    # BTC down + only half the (2-coin) universe up -> regime well below neutral.
    assert res["regime"] < 0.6
    assert 0 < sum(res["targets"].values()) <= res["regime"] + 1e-6


def test_market_regime_chop_dampener_cuts_trendless_tape():
    n = 260
    alt = _frame(np.linspace(100.0, 320.0, n))
    # monotonic leader (up OR down): efficiency ratio ~1 -> dampener is a no-op;
    # the ER measures trendINESS, not direction (direction is consensus's job).
    trend = {"BTCUSDT": _frame(np.linspace(100.0, 300.0, n)), "ALTUSDT": alt}
    assert abs(market_regime(trend) - market_regime(trend, chop_dampener=False)) < 1e-9
    # pure zigzag leader: huge daily path, ~zero net move -> ER ~0 -> regime halved.
    zig = 100.0 * (1.0 + 0.03 * np.where(np.arange(n) % 2 == 0, 1.0, -1.0))
    chop = {"BTCUSDT": _frame(zig), "ALTUSDT": alt}
    damped = market_regime(chop)
    raw = market_regime(chop, chop_dampener=False)
    assert damped <= 0.55 * raw + 1e-9


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _Sess:
    def __init__(self, payload):
        self._payload = payload

    def get(self, *a, **k):
        return _Resp(self._payload)


def test_fetch_top_symbols_filters_and_sorts():
    payload = [
        {"symbol": "BTCUSDT", "quoteVolume": "100"},
        {"symbol": "ETHUSDT", "quoteVolume": "90"},
        {"symbol": "SOLUSDT", "quoteVolume": "80"},
        {"symbol": "USDCUSDT", "quoteVolume": "9999"},   # stablecoin -> excluded
        {"symbol": "BTCUPUSDT", "quoteVolume": "5000"},  # leveraged -> excluded
        {"symbol": "ETHBTC", "quoteVolume": "7000"},     # not USDT -> excluded
    ]
    # min_quote_volume=0 to isolate the filter/sort logic from the liquidity floor
    out = fetch_top_symbols(2, min_quote_volume=0.0, session=_Sess(payload))
    assert out == ["BTCUSDT", "ETHUSDT"]


def test_fetch_top_symbols_liquidity_floor_and_ascii():
    payload = [
        {"symbol": "BTCUSDT", "quoteVolume": "80000000"},   # liquid -> kept
        {"symbol": "ETHUSDT", "quoteVolume": "60000000"},   # liquid -> kept
        {"symbol": "THINUSDT", "quoteVolume": "1000000"},   # thin -> dropped
        {"symbol": "币安人生USDT", "quoteVolume": "90000000"},  # non-ascii -> dropped
    ]
    out = fetch_top_symbols(10, min_quote_volume=50_000_000.0, session=_Sess(payload))
    assert out == ["BTCUSDT", "ETHUSDT"]


def test_adaptive_floor_uses_dust_guard_not_fixed_floor():
    """Dynamic mode ignores the high fixed floor and keeps everything above the
    $5M dust guard, so a quiet-market mid-cap ($8M) still makes the universe."""
    payload = [
        {"symbol": "BTCUSDT", "quoteVolume": "80000000"},   # big -> kept
        {"symbol": "MIDUSDT", "quoteVolume": "8000000"},    # $8M: below fixed 50M, above dust
        {"symbol": "DUSTUSDT", "quoteVolume": "2000000"},   # $2M: below dust guard -> dropped
    ]
    # fixed mode with a 50M floor would keep only BTC
    fixed = fetch_top_symbols(10, min_quote_volume=50_000_000.0, session=_Sess(payload))
    assert fixed == ["BTCUSDT"]
    # adaptive mode keeps the $8M mid-cap too (dynamic floor = dust guard), drops $2M dust
    adaptive = fetch_top_symbols(10, min_quote_volume=50_000_000.0, adaptive=True,
                                 session=_Sess(payload))
    assert adaptive == ["BTCUSDT", "MIDUSDT"]


def test_fetch_top_symbols_gainers_union_appends_hot_movers():
    """gainers_extra: a mid-cap up +38% today (above the liquidity floor but
    outside the top-N by volume) is APPENDED so the scanner at least sees it —
    exactly the 'top gainers' the user watches on the Binance app."""
    payload = [
        {"symbol": "BTCUSDT", "quoteVolume": "900", "priceChangePercent": "1.0"},
        {"symbol": "ETHUSDT", "quoteVolume": "800", "priceChangePercent": "-2.0"},
        {"symbol": "SOLUSDT", "quoteVolume": "700", "priceChangePercent": "3.0"},
        {"symbol": "HOTUSDT", "quoteVolume": "100", "priceChangePercent": "38.0"},   # gainer
        {"symbol": "WARMUSDT", "quoteVolume": "90", "priceChangePercent": "12.0"},   # gainer
        {"symbol": "COLDUSDT", "quoteVolume": "80", "priceChangePercent": "-9.0"},   # loser -> never appended
    ]
    # without the union the top-3 by volume misses every mover
    base = fetch_top_symbols(3, min_quote_volume=0.0, session=_Sess(payload))
    assert base == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    # with it, the strongest gainers are appended (best first), losers are not
    out = fetch_top_symbols(3, min_quote_volume=0.0, gainers_extra=2, session=_Sess(payload))
    assert out == ["BTCUSDT", "ETHUSDT", "SOLUSDT", "HOTUSDT", "WARMUSDT"]
    # a gainer already inside the volume top-N is not duplicated
    out2 = fetch_top_symbols(4, min_quote_volume=0.0, gainers_extra=2, session=_Sess(payload))
    assert out2.count("HOTUSDT") == 1


def test_scan_conviction_floor_drops_marginal_full_picks():
    """min_score_frac: the lower-conviction pick is dropped (hold cash) once the
    floor sits between the two scores; both are funded when the floor is off."""
    f = {k: v for k, v in _frames().items() if k != "DOWNUSDT_X"}
    off = scan(f, top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
               min_vol=0.0, min_score_frac=0.0)
    scores = {r["symbol"]: r["score"] for r in off["ranked"] if r["score"] > 0}
    hi = max(scores, key=scores.get)
    lo = min(scores, key=scores.get)
    assert hi != lo and {hi, lo} <= set(off["targets"])  # both funded when off
    frac = (scores[lo] + scores[hi]) / 2 / scores[hi]  # floor midway between them
    on = scan(f, top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
              min_vol=0.0, min_score_frac=frac)
    assert hi in on["targets"]
    assert lo not in on["targets"]  # floored out -> capital stays cash


def test_suggest_leverage_precise_risk_read():
    from zambahola_beta.universe import suggest_leverage
    # calm strong trend near its high in a risk-on market -> multi-x leverage
    hi = suggest_leverage(0.30, 3.0, 3.0, 1.0, 1.0, 0.0, 0.02,
                          lev_target_vol=0.9, max_lev=10.0)
    assert hi >= 2.5
    # hyper-volatile coin -> vol budget refuses leverage (floored to 1x)
    assert suggest_leverage(1.8, 3.0, 3.0, 1.0, 1.0, 0.0, 0.02) == 1.0
    # fresh vertical candle (+20% in a day) -> NEVER levered regardless of score
    assert suggest_leverage(0.30, 3.0, 3.0, 1.0, 1.0, 0.0, 0.20) == 1.0
    # weak regime cuts the multiplier for the same coin
    weak = suggest_leverage(0.30, 3.0, 3.0, 1.0, 0.45, 0.0, 0.02)
    assert weak < hi
    # liquidation-safety cap binds even with a huge vol budget:
    # daily sigma = 0.9/sqrt(365) ~ 4.7% -> cap ~ 1/(3*0.047) ~ 7.1x
    capped = suggest_leverage(0.9, 3.0, 3.0, 1.0, 1.0, 0.0, 0.0,
                              lev_target_vol=20.0, max_lev=10.0)
    assert capped <= 7.2
    # marginal pick (10% of best score) gets less than the conviction leader
    lead = suggest_leverage(0.30, 3.0, 3.0, 1.0, 1.0, 0.0, 0.02)
    marginal = suggest_leverage(0.30, 0.3, 3.0, 1.0, 1.0, 0.0, 0.02)
    assert marginal < lead


def test_suggest_leverage_spike_guard_is_for_new_entries_only():
    """A +20% day forces a NEW entry to 1x (chase risk) but must NOT force an
    already-HELD position down to 1x — that's a forced sell into strength followed
    by a re-lever the next day (fees both ways, no risk gain: rising vol already
    shrinks the vol-budget leverage naturally)."""
    from zambahola_beta.universe import suggest_leverage
    new = suggest_leverage(0.30, 3.0, 3.0, 1.0, 1.0, 0.0, 0.20, max_lev=10.0)
    held = suggest_leverage(0.30, 3.0, 3.0, 1.0, 1.0, 0.0, 0.20, max_lev=10.0,
                            is_held=True)
    assert new == 1.0          # spike -> no leverage on a fresh chase
    assert held > 1.0          # held keeps its vol-budget leverage
    # and the liquidation-safety cap still binds for held positions
    wild = suggest_leverage(2.0, 3.0, 3.0, 1.0, 1.0, 0.0, 0.20, max_lev=10.0,
                            is_held=True)
    assert wild == 1.0         # hyper-vol coin can't carry leverage, held or not


def test_scan_leverage_advisor_and_gross_cap():
    f = _frames()
    res = scan(f, top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
               min_vol=0.0, max_lev=10.0, lev_target_vol=0.9, lev_gross_cap=2.0)
    assert set(res["leverage"]) == set(res["targets"])  # advisor covers every pick
    assert all(v >= 1.0 for v in res["leverage"].values())
    # portfolio guard: total levered notional <= cap x regime (+rounding slack)
    gross = sum(res["targets"][s] * res["leverage"][s] for s in res["targets"])
    assert gross <= 2.0 * res["regime"] + 0.06
    assert abs(res["gross_exposure"] - gross) < 0.05


def test_scan_manual_leverage_override_replaces_advisor():
    """A manual override forces a specific coin's leverage past what the advisor
    would give (e.g. a volatile coin the advisor floors to x1), for experimentation."""
    f = {k: v for k, v in _frames().items() if k != "DOWNUSDT_X"}
    auto = scan(f, top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
                min_vol=0.0, max_lev=10.0, lev_gross_cap=10.0)
    sym = next(iter(auto["targets"]))
    forced = scan(f, top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
                  min_vol=0.0, max_lev=10.0, lev_gross_cap=10.0,
                  lev_overrides={sym: 8.0})
    assert forced["leverage"][sym] == 8.0          # explicit value honoured
    assert sym in forced["lev_overridden"]
    assert forced["leverage"][sym] > auto["leverage"][sym]  # overrode the advisor


def test_scan_manual_override_clamped_to_max_lev():
    f = {k: v for k, v in _frames().items() if k != "DOWNUSDT_X"}
    sym = "UPUSDT_X"
    r = scan(f, top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
             min_vol=0.0, max_lev=5.0, lev_gross_cap=10.0, lev_overrides={sym: 20.0})
    assert r["leverage"][sym] == 5.0  # clamped to max_lev ceiling


def test_scan_gross_cap_protects_override_first():
    """When the gross cap binds, advisor coins are trimmed before the manual override
    (as long as the override alone fits under the cap)."""
    f = {k: v for k, v in _frames().items() if k != "DOWNUSDT_X"}
    sym = "MILDUSDT"  # smaller-weight pick -> its override fits comfortably under cap
    r = scan(f, top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
             min_vol=0.0, max_lev=10.0, lev_gross_cap=3.0, lev_overrides={sym: 6.0})
    assert r["leverage"][sym] == 6.0  # override protected
    gross = sum(r["targets"][x] * r["leverage"][x] for x in r["targets"])
    assert gross <= 3.0 * r["regime"] + 0.06  # book still respects the cap


def test_scan_gross_cap_backstop_trims_override_when_alone_over_cap():
    """Safety backstop: if the override ALONE exceeds the cap, it is trimmed too so
    the book can never blow past lev_gross_cap x regime."""
    f = {k: v for k, v in _frames().items() if k != "DOWNUSDT_X"}
    r = scan(f, top_n=5, target_vol=0.6, max_total=1.0, max_correlation=1.0,
             min_vol=0.0, max_lev=10.0, lev_gross_cap=1.0, lev_overrides={"UPUSDT_X": 6.0})
    gross = sum(r["targets"][x] * r["leverage"][x] for x in r["targets"])
    assert gross <= 1.0 * r["regime"] + 0.06  # cap still honoured (safety wins)
