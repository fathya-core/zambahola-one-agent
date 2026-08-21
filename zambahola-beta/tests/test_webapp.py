import numpy as np
import pandas as pd

from zambahola_beta.webapp import (
    AppConfig,
    AppState,
    _active_sell_bans,
    _apply_reentry_bans,
    _book_drop_exits,
    _falling_knife_skips,
    _flex_rearm_due,
    _levered_targets,
    _margin_deleverage_usd,
    _port_tp_arm,
    _port_tp_should_bank,
    _reconcile_ledger,
    _resolve_whitelist,
    _should_rotate,
    _transfer_amount,
    compute_pnl,
    compute_signal,
)
from zambahola_beta.ledger import Ledger, Position
import time


def test_flex_rearm_fires_when_intraday_exits_empty_the_book():
    # 03:36 rotation deployed the plan; stops/book-drops emptied it by 08:00;
    # 4h later most of the planned 30% sits in cash -> one extra rotation allowed.
    reason = _flex_rearm_due(
        now_ts=10_000 + 4 * 3600, last_rotation_ts=10_000,
        flex_used_candle="", sig_as_of="2026-08-11",
        deployed_usd=0.0, target_frac=0.30, equity_usd=2700.0,
        frac_thresh=0.5, min_hours=3.0)
    assert reason != ""


def test_flex_rearm_guards_hours_once_per_candle_and_deployed_plan():
    base = dict(now_ts=10_000 + 4 * 3600, last_rotation_ts=10_000,
                flex_used_candle="", sig_as_of="2026-08-11",
                deployed_usd=0.0, target_frac=0.30, equity_usd=2700.0,
                frac_thresh=0.5, min_hours=3.0)
    # too soon after the day's rotation -> wait
    assert _flex_rearm_due(**{**base, "now_ts": 10_000 + 2 * 3600}) == ""
    # this candle already spent its single flex re-arm -> blocked
    assert _flex_rearm_due(**{**base, "flex_used_candle": "2026-08-11"}) == ""
    # plan mostly deployed (PUMP held: $505 of a 29% plan on $2688) -> no re-arm
    assert _flex_rearm_due(**{**base, "deployed_usd": 505.0, "target_frac": 0.29,
                              "equity_usd": 2688.0}) == ""
    # scan wants all-cash (nothing worth buying) -> flex must not force entries
    assert _flex_rearm_due(**{**base, "target_frac": 0.0}) == ""
    # fresh start: no rotation committed yet -> never flex before the first one
    assert _flex_rearm_due(**{**base, "last_rotation_ts": 0.0}) == ""


def test_compute_pnl_neutralizes_external_deposit():
    """A $380 deposit jumped the equity curve and painted +12% fake profit on
    the dashboard. With the flow booked, PnL must show TRADING performance only
    and the chart points must stay continuous through the deposit."""
    hist = [{"t": "2026-08-19 10:00:00", "eq": 2600.0},
            {"t": "2026-08-19 11:00:00", "eq": 2590.0},
            {"t": "2026-08-19 12:00:00", "eq": 2975.0}]  # +380 deposit at 11:30
    flows = [{"t": "2026-08-19 11:30:00", "usd": 380.0}]
    naive = compute_pnl(hist)
    assert naive["pnl_usd"] > 300  # the lie without flow accounting
    adj = compute_pnl(hist, flows)
    assert abs(adj["pnl_usd"] - (-5.0)) < 1e-6  # truth: 2975-380-2600
    assert adj["points"][-1] == 2595.0  # chart continuous, no cliff
    # withdrawal must not look like a crash either
    wd = compute_pnl([{"t": "2026-08-19 10:00:00", "eq": 2600.0},
                      {"t": "2026-08-19 12:00:00", "eq": 2100.0}],
                     [{"t": "2026-08-19 11:00:00", "usd": -500.0}])
    assert abs(wd["pnl_usd"]) < 1e-6 and wd["drawdown_pct"] == 0.0


def test_spot_flow_detector_books_stable_deposit_after_confirmation(tmp_path, monkeypatch):
    """USDT jumps $430; trades explain only $50 (one SELL) -> the remaining
    $380 is a REAL external deposit, but it must persist SPOT_FLOW_STABLE_N
    spaced samples before it's booked (single reads can be API glitches).
    While pending, samples are UNTRUSTED (no trading/recording on them)."""
    import time as _t

    import zambahola_beta.webapp as wa
    from zambahola_beta.ledger import append_trade
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    state = AppState()
    state.usdt_accepted, state.usdt_accepted_n = 1000.0, 0
    append_trade({"t": _t.strftime("%Y-%m-%d %H:%M:%S"), "side": "SELL",
                  "symbol": "XUSDT", "usd": 50.0, "price": 1.0})
    for i in range(wa.SPOT_FLOW_STABLE_N):
        state.usdt_candidate_ts -= wa.SPOT_FLOW_MIN_GAP_S + 1  # space the samples
        trusted = wa._detect_spot_flow(state, 1430.0)
        assert trusted == (i == wa.SPOT_FLOW_STABLE_N - 1)  # only the last confirms
        assert len(wa._load_flows()) == (1 if trusted else 0)
    flows = wa._load_flows()
    assert len(flows) == 1 and abs(flows[0]["usd"] - 380.0) < 1.0
    assert state.usdt_accepted == 1430.0 and state.usdt_accepted_n == 1
    # fee-sized drift stays trusted+silent — and the already-counted SELL must
    # NOT be re-counted (line-count windowing, no phantom flow)
    assert wa._detect_spot_flow(state, 1428.5) is True
    assert len(wa._load_flows()) == 1
    # first sample after boot (sentinels) only baselines, never books
    fresh = AppState()
    assert wa._detect_spot_flow(fresh, 5000.0) is True
    assert len(wa._load_flows()) == 1 and fresh.usdt_accepted == 5000.0


def test_spot_flow_detector_rejects_oscillating_glitch(tmp_path, monkeypatch):
    """The 2026-08-21 testnet incident: the API alternated between the real
    wallet (~$1.6k) and the faucet default ($10k) every few minutes. The
    glitch level must NEVER be accepted or booked as a flow, glitch samples
    must be untrusted (freeze trading), and real-level samples stay trusted."""
    import zambahola_beta.webapp as wa
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    state = AppState()
    state.usdt_accepted, state.usdt_accepted_n = 1613.0, 0
    for _ in range(6):  # 1613 -> 10000 -> 1613 -> 10000 ... (no trades at all)
        state.usdt_candidate_ts -= wa.SPOT_FLOW_MIN_GAP_S + 1
        assert wa._detect_spot_flow(state, 10000.0) is False  # glitch: untrusted
        state.usdt_candidate_ts -= wa.SPOT_FLOW_MIN_GAP_S + 1
        assert wa._detect_spot_flow(state, 1613.0) is True  # real level: trusted
    assert wa._load_flows() == []  # oscillation never books a fake deposit
    assert state.usdt_accepted == 1613.0
    # and 3 QUICK glitch reads (< min gap apart) still don't confirm the level
    for _ in range(5):
        assert wa._detect_spot_flow(state, 10000.0) is False
    assert wa._load_flows() == [] and state.usdt_accepted == 1613.0


def test_port_tp_arm_scales_with_capital_not_stale_absolute():
    # the $2500 legacy absolute was ~5% of a $50k budget; on a $2.6k budget the
    # ratchet must arm at 5% of THAT (=$130), not demand +92% first.
    assert _port_tp_arm(2500.0, 0.05, 2600.0) == 130.0
    # big budget: fraction scales up with it
    assert _port_tp_arm(2500.0, 0.05, 50_000.0) == 2500.0
    # tiny budget: $50 floor stops noise-level "peaks" triggering fee churn
    assert _port_tp_arm(2500.0, 0.05, 400.0) == 50.0
    # no budget cap to scale from -> legacy absolute applies
    assert _port_tp_arm(2500.0, 0.05, 0.0) == 2500.0


def test_port_tp_banks_on_giveback_from_peak():
    # peaked at +$2000, gave back to +$1500 (>=20% of the gain) -> bank
    assert _port_tp_should_bank(1500.0, 2000.0, arm=150.0, giveback=0.20) is True
    # peaked at +$2000, only down to +$1800 (10% give-back, < 20%) -> hold
    assert _port_tp_should_bank(1800.0, 2000.0, arm=150.0, giveback=0.20) is False


def test_port_tp_not_armed_below_arm():
    # peak only +$100, below the +$150 arm -> never banks
    assert _port_tp_should_bank(20.0, 100.0, arm=150.0, giveback=0.20) is False


def test_port_tp_handles_none_pnl():
    assert _port_tp_should_bank(None, 2000.0, arm=150.0, giveback=0.20) is False


def _daily(close, start="2020-01-01"):
    close = np.asarray(close, float)
    n = len(close)
    return pd.DataFrame(
        {
            "open_time": pd.date_range(start, periods=n, freq="D", tz="UTC"),
            "open": np.concatenate([[close[0]], close[:-1]]),
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": np.full(n, 100.0),
            "quote_volume": np.full(n, 100.0) * close,
            "trades": np.full(n, 100.0),
            "taker_buy_base": np.full(n, 50.0),
        }
    )


def test_compute_signal_uptrend_invests():
    up = 100 * np.cumprod(1 + np.full(400, 0.004))
    frames = {"BTCUSDT": _daily(up), "ETHUSDT": _daily(up * 0.5)}
    sig = compute_signal(frames, mode="ensemble", target_vol=0.6)
    assert set(sig["targets"]) == {"BTCUSDT", "ETHUSDT"}
    # strong uptrend -> some allocation (not all cash)
    assert sum(sig["targets"].values()) > 0
    assert "reasons" in sig and "cash_weight" in sig


def test_compute_signal_downtrend_goes_cash():
    down = 100 * np.cumprod(1 + np.full(400, -0.004))
    frames = {"BTCUSDT": _daily(down)}
    sig = compute_signal(frames, mode="ensemble", target_vol=0.6)
    assert sig["targets"]["BTCUSDT"] == 0.0
    assert sig["cash_weight"] == 1.0


def test_appconfig_defaults_safe():
    cfg = AppConfig()
    assert cfg.live is False  # testnet by default
    assert cfg.mode == "scan"  # market-wide scanner by default
    assert cfg.max_total_usd <= 1000


def test_compute_pnl_gain_and_drawdown():
    hist = [
        {"t": "2026-01-01 00:00:00", "eq": 1000.0},
        {"t": "2026-01-01 01:00:00", "eq": 1200.0},  # peak
        {"t": "2026-01-01 02:00:00", "eq": 1100.0},  # pulled back from peak
    ]
    p = compute_pnl(hist)
    assert p["start"] == 1000.0 and p["current"] == 1100.0
    assert p["pnl_usd"] == 100.0
    assert p["pnl_pct"] == 10.0
    assert p["drawdown_pct"] < 0  # below the 1200 peak
    assert p["points"] == [1000.0, 1200.0, 1100.0]


def test_compute_pnl_empty_is_none():
    assert compute_pnl([]) is None


def test_resolve_whitelist_union_targets_and_holdings():
    targets = {"SOLUSDT": 0.5, "AVAXUSDT": 0.5}
    balances = {"USDT": 1000.0, "BTC": 0.01, "SOL": 2.0, "DOGE": 0.0}
    wl = _resolve_whitelist(targets, balances)
    # targets come first, held coins (qty>0) appended, USDT and zero-qty skipped
    assert "SOLUSDT" in wl and "AVAXUSDT" in wl  # enter targets
    assert "BTCUSDT" in wl  # held -> can EXIT
    assert "USDTUSDT" not in wl and "DOGEUSDT" not in wl


def test_resolve_whitelist_manages_ledger_coin_outside_universe():
    # a coin we BOUGHT (in ledger) must stay manageable even after it leaves the
    # scanned universe, so it can be rotated out to cash instead of abandoned.
    targets = {"SYNUSDT": 0.4}
    balances = {"USDT": 100.0, "DEXE": 5.0, "JUNK": 9.0}
    universe = ["SYNUSDT", "WLDUSDT"]  # DEXE no longer scanned
    wl = _resolve_whitelist(targets, balances, universe=universe, ledger_syms={"DEXEUSDT"})
    assert "DEXEUSDT" in wl  # held + in ledger -> still managed (can exit)
    assert "JUNKUSDT" not in wl  # never bought, not in universe -> left alone


def test_config_restores_live_only_with_risk_ack(tmp_path, monkeypatch):
    """A restart must NOT silently downgrade a live bot to testnet (2026-08-21:
    real positions ran unprotected while the strategy traded a faucet wallet).
    `live` is restored across restarts ONLY with the operator's risk-ack env —
    without it we still boot testnet-safe."""
    import zambahola_beta.webapp as wa
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    cfg = AppConfig()
    cfg.live = True
    wa._save_config(cfg)
    monkeypatch.delenv("ZAMBAHOLA_I_ACCEPT_REAL_TRADING", raising=False)
    c2 = AppConfig()
    wa._load_config(c2)
    assert c2.live is False  # no ack -> testnet-safe boot
    monkeypatch.setenv("ZAMBAHOLA_I_ACCEPT_REAL_TRADING", "RISK")
    c3 = AppConfig()
    wa._load_config(c3)
    assert c3.live is True  # ack present -> live survives restarts


def test_managed_balances_clamps_wallet_to_ledger():
    """Managed capital = USDT cash + LEDGER positions only. A faucet reset (or
    the user's private coins on live) must be invisible: foreign assets dropped,
    ledger coins clamped to min(wallet, ledger) — the Aug-21 reset stuffed the
    wallet with 468 assets worth $402k and sizing ballooned 130x without this."""
    from zambahola_beta.ledger import Ledger
    from zambahola_beta.webapp import _managed_balances
    led = Ledger()
    led.record("BUY", "LINKUSDT", usd=380.0, price=10.5, fee_bps=0)   # ~36.19 LINK
    led.record("BUY", "METUSDT", usd=374.0, price=0.213, fee_bps=0)   # ~1755 MET
    wallet = {"USDT": 10000.0, "BTC": 1.0, "ETH": 1.0, "WBETH": 1.0,  # faucet junk
              "LINK": 36.0,   # slightly less than ledger (fees) -> wallet wins
              "MET": 99999.0}  # faucet refill way above ledger -> ledger wins
    mng = _managed_balances(wallet, led)
    assert mng["USDT"] == 10000.0
    assert "BTC" not in mng and "ETH" not in mng and "WBETH" not in mng
    assert mng["LINK"] == 36.0
    assert abs(mng["MET"] - led.positions["METUSDT"].qty) < 1e-9
    # downstream: whitelist built from managed balances never manages faucet
    # coins even when they ARE in the scanned universe (BTC/ETH always are)
    uni = ["BTCUSDT", "ETHUSDT", "LINKUSDT", "METUSDT", "SOLUSDT"]
    wl = _resolve_whitelist({"SOLUSDT": 1.0}, mng, universe=uni,
                            ledger_syms={"LINKUSDT", "METUSDT"})
    assert "BTCUSDT" not in wl and "ETHUSDT" not in wl
    assert {"SOLUSDT", "LINKUSDT", "METUSDT"} <= set(wl)


def test_appstate_log_caps_history():
    st = AppState()
    for i in range(150):
        st.log(f"event {i}")
    assert len(st.actions) == 100
    assert "event 149" in st.actions[-1]


def test_reentry_ban_blocks_buy_targets():
    st = AppState()
    st.sell_ban_until = {"WLDUSDT": time.time() + 3600}
    targets = {"WLDUSDT": 0.2, "HEIUSDT": 0.1}
    blocked = _apply_reentry_bans(targets, st)
    assert blocked == ["WLDUSDT"]
    assert targets["WLDUSDT"] == 0.0
    assert targets["HEIUSDT"] == 0.1
    assert "WLDUSDT" in _active_sell_bans(st)


def test_stop_cooldown_default_is_two_weeks():
    cfg = AppConfig()
    assert cfg.stop_cooldown_hours == 336.0  # ~14 days, backtested anti-whipsaw
    assert cfg.vol_power >= 1.0 and cfg.cap_vol_ref > 0


def test_reconcile_dust_aligns_silently_without_phantom_trade(tmp_path, monkeypatch):
    # a tiny wallet<ledger gap (exchange lot-size rounding / fee) must NOT book a
    # phantom trade — just quietly align the ledger qty to the wallet
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    led = Ledger(positions={"TIAUSDT": Position(qty=1000.0, cost=100.0, peak=0.11)})
    st = AppState()
    changed = _reconcile_ledger(led, {"TIA": 998.0}, {"TIAUSDT": 0.1}, st)
    assert changed is True
    assert led.positions["TIAUSDT"].qty == 998.0  # aligned down to wallet
    assert led.realized == 0.0                     # no phantom PnL booked
    trades_file = tmp_path / "trades.jsonl"
    assert not trades_file.exists()                # no reconcile-phantom record written


def test_reconcile_books_material_phantom(tmp_path, monkeypatch):
    # a large ledger-ahead-of-wallet gap (a real failed/out-of-band order) IS booked
    # as a reconcile-phantom sell so risk logic stops acting on the ghost
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    led = Ledger(positions={"SYNUSDT": Position(qty=1000.0, cost=100.0, peak=0.11)})
    st = AppState()
    changed = _reconcile_ledger(led, {"SYN": 0.0}, {"SYNUSDT": 0.1}, st)
    assert changed is True
    assert led.positions["SYNUSDT"].qty <= 1e-9    # ghost fully closed
    trades_file = tmp_path / "trades.jsonl"
    assert trades_file.exists()
    assert "reconcile-phantom" in trades_file.read_text(encoding="utf-8")


def test_min_hold_allows_exit_when_dropped_from_book():
    """Young position the signal dropped from picks -> min_hold must NOT block exit."""
    targets = {"OLDCOINUSDT": 0.0}
    sig_targets = {"HEIUSDT": 0.04}  # OLDCOIN not in scan book
    cur_w = {"OLDCOINUSDT": 0.05}
    protected = []
    for s, tgt in list(targets.items()):
        if tgt > 0:
            continue
        if s not in sig_targets:
            continue  # dropped from book -> allow exit
        cw = cur_w.get(s, 0.0)
        if cw > 0:
            targets[s] = round(cw, 4)
            protected.append(s)
    assert protected == []
    assert targets["OLDCOINUSDT"] == 0.0


def test_min_hold_blocks_full_exit_not_trim():
    """Young positions: block rotation to 0, but allow target below current (trim)."""
    targets = {"HEIUSDT": 0.04, "OLDCOINUSDT": 0.0}
    cur_w = {"HEIUSDT": 0.40, "OLDCOINUSDT": 0.05}
    protected = []
    for s, tgt in list(targets.items()):
        if tgt > 0:
            continue
        cw = cur_w.get(s, 0.0)
        if cw > 0:
            targets[s] = round(cw, 4)
            protected.append(s)
    assert "OLDCOINUSDT" in protected
    assert targets["OLDCOINUSDT"] == 0.05
    assert targets["HEIUSDT"] == 0.04  # trim allowed — not bumped to 0.40


def test_falling_knife_blocks_stale_entry():
    """A NEW pick that already crashed below the decision candle is skipped to cash."""
    targets = {"EPICUSDT": 0.10, "ALLOUSDT": 0.06}
    close_ref = {"EPICUSDT": 0.728, "ALLOUSDT": 0.351}
    prices = {"EPICUSDT": 0.553, "ALLOUSDT": 0.357}  # EPIC -24% vs close, ALLO +2%
    knifed = _falling_knife_skips(targets, close_ref, prices, held=set(), max_gap=0.10)
    assert targets["EPICUSDT"] == 0.0          # falling knife -> blocked
    assert targets["ALLOUSDT"] == 0.06         # healthy -> untouched
    assert any("EPIC" in k for k in knifed)


def test_falling_knife_leaves_held_positions_alone():
    """A coin we already hold is never zeroed by the entry guard (exits manage it)."""
    targets = {"EPICUSDT": 0.10}
    close_ref = {"EPICUSDT": 0.728}
    prices = {"EPICUSDT": 0.553}
    knifed = _falling_knife_skips(targets, close_ref, prices,
                                  held={"EPICUSDT"}, max_gap=0.10)
    assert targets["EPICUSDT"] == 0.10  # held -> untouched
    assert knifed == []


def test_rotate_gate_blocks_same_candle():
    """Anti-churn: same candle as last rotation -> no rotation (protection still runs)."""
    stamp = "2026-07-11 00:00:00+00:00"
    assert _should_rotate(stamp, stamp, force=False) is False


def test_rotate_gate_allows_new_candle():
    """A new daily candle closed -> rotation is allowed."""
    assert _should_rotate("2026-07-12 00:00:00+00:00",
                          "2026-07-11 00:00:00+00:00", force=False) is True


def test_rotate_gate_force_overrides():
    """Manual execute button forces rotation even on the same candle."""
    stamp = "2026-07-11 00:00:00+00:00"
    assert _should_rotate(stamp, stamp, force=True) is True


def test_rotate_gate_fails_open_without_stamp():
    """No candle stamp (unknown) -> act rather than freeze."""
    assert _should_rotate("", "whatever", force=False) is True


def test_book_drop_exit_sells_coin_that_left_the_picks():
    """A held coin no longer in the book must exit promptly (ATM stuck -4% bug)."""
    held = {"ATMUSDT", "DEXEUSDT", "UNIUSDT"}
    book = {"DEXEUSDT", "UNIUSDT", "AAVEUSDT"}
    assert _book_drop_exits(held, book, exclude=set()) == {"ATMUSDT"}


def test_book_drop_exit_keeps_in_book_positions():
    """Coins still among the picks are NOT force-exited (trims stay gated)."""
    held = {"DEXEUSDT", "UNIUSDT"}
    book = {"DEXEUSDT", "UNIUSDT", "AAVEUSDT"}
    assert _book_drop_exits(held, book, exclude=set()) == set()


def test_book_drop_exit_skips_coins_already_stopped():
    """A coin already handled by a stop/lock exit is excluded (no double-sell)."""
    held = {"ATMUSDT", "ZECUSDT"}
    book = {"DEXEUSDT"}
    assert _book_drop_exits(held, book, exclude={"ZECUSDT"}) == {"ATMUSDT"}



# ---------------------------------------------------------------- small-capital consolidation

def test_consolidate_small_targets_merges_subnotional_into_fillable():
    from zambahola_beta.webapp import _consolidate_small_targets
    # COTI at 2% of a $180 book = $3.6 < half of $11 -> dropped, weight moved to A/B
    targets = {"AUSDT": 0.30, "BUSDT": 0.15, "COTIUSDT": 0.02}
    dropped, bumped = _consolidate_small_targets(targets, equity_usd=180.0, min_usd=11.0,
                                                 held=set(), cap_w=0.35)
    assert dropped == ["COTIUSDT"] and bumped == []
    assert targets["COTIUSDT"] == 0.0
    assert targets["AUSDT"] > 0.30 and targets["BUSDT"] > 0.15
    assert targets["AUSDT"] <= 0.35 + 1e-9
    assert abs(sum(targets.values()) - 0.47) < 0.01  # freed weight redeployed, not lost


def test_consolidate_small_targets_leaves_held_trims_alone():
    from zambahola_beta.webapp import _consolidate_small_targets
    # a HELD coin with a small target is a TRIM instruction - must not be zeroed
    targets = {"AUSDT": 0.30, "HELDUSDT": 0.04}
    dropped, bumped = _consolidate_small_targets(targets, 180.0, 11.0, {"HELDUSDT"}, 0.35)
    assert dropped == [] and bumped == []
    assert targets["HELDUSDT"] == 0.04


def test_consolidate_small_targets_respects_cap_leftover_to_cash():
    from zambahola_beta.webapp import _consolidate_small_targets
    # the only fillable pick is already at cap -> freed weight stays cash
    # ($3 target on a $100 book is below half the $11 minimum -> true drop)
    targets = {"AUSDT": 0.35, "BUSDT": 0.03}
    dropped, bumped = _consolidate_small_targets(targets, 100.0, 11.0, set(), 0.35)
    assert dropped == ["BUSDT"] and bumped == []
    assert targets["AUSDT"] == 0.35
    assert targets["BUSDT"] == 0.0


def test_consolidate_bumps_near_minimum_pick_instead_of_dropping():
    from zambahola_beta.webapp import _consolidate_small_targets
    # EPIC case: vol-sizer gave 6.5% of a $145 book = $9.4 — a REAL pick just under
    # the $11 minimum. It must be bumped TO the minimum (+15% headroom), not dropped
    # (it rallied +8% the same day while we sat in cash).
    targets = {"AUSDT": 0.17, "EPICUSDT": 0.065}
    dropped, bumped = _consolidate_small_targets(targets, 145.0, 11.0, set(), 0.35)
    assert dropped == [] and bumped == ["EPICUSDT"]
    assert abs(targets["EPICUSDT"] * 145.0 - 11.0 * 1.15) < 0.2  # ≈ $12.65
    assert targets["AUSDT"] == 0.17  # others untouched


def test_consolidate_bump_respects_cap_and_total_budget():
    from zambahola_beta.webapp import _consolidate_small_targets
    # bump would push total above 99% -> not affordable, falls back to drop
    targets = {"AUSDT": 0.60, "BUSDT": 0.33, "CUSDT": 0.062}
    dropped, bumped = _consolidate_small_targets(targets, 145.0, 11.0, set(), 0.62)
    assert "CUSDT" in dropped and bumped == []
    assert targets["CUSDT"] == 0.0


def test_live_load_config_clamps_leverage_to_1x(tmp_path, monkeypatch):
    import json as _json
    import zambahola_beta.webapp as wa
    p = tmp_path / "config.json"
    p.write_text(_json.dumps({"max_total": 3.0}), "utf-8")
    monkeypatch.setattr(wa, "_config_path", lambda: p)
    cfg = wa.AppConfig(live=True)
    wa._load_config(cfg)
    assert cfg.max_total == 1.0  # live spot: leverage neutralised
    cfg2 = wa.AppConfig(live=False)
    wa._load_config(cfg2)
    assert cfg2.max_total == 3.0  # testnet keeps it (experiments allowed)


def test_force_sell_books_actual_fill_from_exchange_response(tmp_path, monkeypatch):
    """Forced exits must book the EXCHANGE fill (executedQty/cummulativeQuoteQty),
    not the pre-trade estimate — partial fills / price drift stay in sync."""
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    from zambahola_beta.webapp import _force_sell_symbols

    class _Client:
        def market_sell_all(self, symbol, wallet_qty):
            # fills only 9.5 of 10 units, at VWAP 110 (not the stale $100 mark)
            return {"executedQty": "9.5", "cummulativeQuoteQty": "1045.0",
                    "status": "FILLED"}

    led = Ledger()
    led.record("BUY", "SYNUSDT", usd=1000.0, price=100.0, fee_bps=0)  # 10 @ 100
    balances = {"SYN": 10.0}
    placed, sold = _force_sell_symbols(
        _Client(), {"SYNUSDT"}, balances, {"SYNUSDT": 100.0}, led,
        AppConfig(), AppState(), why="test")
    assert placed == 1 and sold == ["SYNUSDT"]
    assert abs(led.positions["SYNUSDT"].qty - 0.5) < 1e-9  # 10 - 9.5 actually sold
    assert abs(balances["SYN"] - 0.5) < 1e-9               # wallet mirrors the fill
    assert led.realized > 90  # (110-100)*9.5 minus fee — PnL from the REAL fill


def test_force_sell_falls_back_to_estimate_on_bare_response(tmp_path, monkeypatch):
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    from zambahola_beta.webapp import _force_sell_symbols

    class _Bare:
        def market_sell_all(self, symbol, wallet_qty):
            return {}

    led = Ledger()
    led.record("BUY", "SYNUSDT", usd=1000.0, price=100.0, fee_bps=0)
    balances = {"SYN": 10.0}
    placed, _ = _force_sell_symbols(
        _Bare(), {"SYNUSDT"}, balances, {"SYNUSDT": 100.0}, led,
        AppConfig(), AppState(), why="test")
    assert placed == 1
    assert led.positions["SYNUSDT"].qty <= 1e-9  # estimate books the full wallet
    assert balances["SYN"] == 0.0


# ---------- REAL leverage (cross-margin) ----------

def test_margin_deleverage_usd_math():
    # assets $300 vs debt $200 -> level 1.5; to recover level 2.0 sell
    # x = (2*200 - 300)/(2-1) = $100 (each sold $ repays $1 of debt)
    assert _margin_deleverage_usd(300.0, 200.0, 2.0) == 100.0
    # healthy book (level 4.0) -> nothing to sell
    assert _margin_deleverage_usd(400.0, 100.0, 2.0) == 0.0
    # no debt -> no deleverage ever
    assert _margin_deleverage_usd(100.0, 0.0) == 0.0


def test_levered_targets_multiplies_only_positive_weights():
    t = _levered_targets({"AUSDT": 0.3, "BUSDT": 0.2, "CUSDT": 0.0},
                         {"AUSDT": 2.0, "BUSDT": 0.5})  # <1 clamps to 1
    assert t == {"AUSDT": 0.6, "BUSDT": 0.2, "CUSDT": 0.0}


def test_platform_limit_error_matcher():
    """Binance per-token platform caps (collateral pool full / borrow pool empty)
    must be recognised so the buy budget rotates instead of retrying forever."""
    from zambahola_beta.webapp import _is_platform_limit_error
    assert _is_platform_limit_error(
        "Binance 51169: Token UNI reaches platform max pledged collateral amount. "
        "The max transfer in quantity is 0.")
    assert _is_platform_limit_error("Binance -3045: The system does not have enough asset now.")
    assert _is_platform_limit_error("borrow amount exceeds the limit")
    # margin-untradeable pairs are permanent platform limits too
    assert _is_platform_limit_error("Binance -3027: Not a valid margin asset.")
    assert _is_platform_limit_error("Binance -11001: Isolated margin account does not exist.")
    # ordinary failures are NOT platform bans (insufficient balance, timeouts...)
    assert not _is_platform_limit_error("Binance -2010: Account has insufficient balance")
    assert not _is_platform_limit_error("HTTP 504: gateway timeout")


class _GuardClient:
    """Minimal client for do_fast_guard: prices + balances + full-fill orders."""

    def __init__(self, prices, balances):
        self._prices = prices
        self.balances_map = balances
        self.sells: list[str] = []
        self.buys: list[str] = []

    def sync_time(self):
        pass

    def all_prices(self):
        return dict(self._prices)

    def balances(self):
        return dict(self.balances_map)

    def market_sell_all(self, symbol, wallet_qty):
        self.sells.append(symbol)
        px = self._prices[symbol]
        return {"executedQty": str(wallet_qty),
                "cummulativeQuoteQty": str(wallet_qty * px), "status": "FILLED"}

    def market_order(self, symbol, side, quote_qty=None, **kw):
        assert side == "BUY", "guard client only market-buys (tranches)"
        self.buys.append(symbol)
        px = self._prices[symbol]
        return {"executedQty": str(quote_qty / px),
                "cummulativeQuoteQty": str(quote_qty), "status": "FILLED"}


def _fast_guard_env(tmp_path, monkeypatch, client, klines=None):
    import zambahola_beta.data as data_mod
    import zambahola_beta.webapp as wa
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(wa, "_connect", lambda live, margin=False: client)

    def _kl(symbol, interval="1m", total=8, **kw):
        if klines and symbol in klines:
            return klines[symbol]
        raise RuntimeError("no klines in test (network blocked)")

    monkeypatch.setattr(data_mod, "fetch_klines", _kl)
    return wa


def test_stage_split_partitions_only_big_day_entries():
    """H-022: entries after a >=+10% signal day are split (half now, half on a
    -3% dip limit); ordinary entries, tiny orders, and disabled staging stay
    all-in exactly as backtested."""
    import zambahola_beta.webapp as wa
    cfg = AppConfig()
    now_usd, tr = wa._stage_split(600.0, 0.12, 2.0, cfg)
    assert now_usd == 300.0 and tr is not None and tr["usd"] == 300.0
    assert abs(tr["limit"] - 2.0 * 0.97) < 1e-9
    assert tr["deadline"] > time.time() + 11 * 3600
    # ordinary day -> evidence scope says all-in
    assert wa._stage_split(600.0, 0.05, 2.0, cfg) == (600.0, None)
    # too small to make two valid exchange orders -> all-in
    assert wa._stage_split(20.0, 0.15, 2.0, cfg)[1] is None
    # disabled -> all-in
    cfg.staged_entry = False
    assert wa._stage_split(600.0, 0.15, 2.0, cfg)[1] is None


def test_fast_guard_fills_tranche_on_dip_and_at_deadline(tmp_path, monkeypatch):
    """The rested half must fill when price touches the dip limit AND complete
    at market once the deadline passes — both booked in the ledger, tranche
    cleared either way."""
    from zambahola_beta.ledger import Ledger, load_ledger, save_ledger
    client = _GuardClient({"AAAUSDT": 0.97, "BBBUSDT": 1.02},
                          {"AAA": 100.0, "BBB": 100.0, "USDT": 500.0})
    wa = _fast_guard_env(tmp_path, monkeypatch, client)
    led = Ledger()
    led.record("BUY", "AAAUSDT", usd=100.0, price=1.0, fee_bps=0)
    led.record("BUY", "BBBUSDT", usd=100.0, price=1.0, fee_bps=0)
    save_ledger(led)
    state = AppState()
    state.pending_tranches = {
        "AAAUSDT": {"usd": 100.0, "limit": 0.97, "deadline": time.time() + 9999},  # dip touched
        "BBBUSDT": {"usd": 100.0, "limit": 0.90, "deadline": time.time() - 1},     # deadline hit
    }
    res = wa.do_fast_guard(AppConfig(), state)
    assert res["ok"] and sorted(client.buys) == ["AAAUSDT", "BBBUSDT"]
    assert state.pending_tranches == {}
    led2 = load_ledger()
    assert led2.positions["AAAUSDT"].qty > 100.0 + 1e-9  # entry 100 + tranche fill
    assert led2.positions["BBBUSDT"].qty > 100.0 + 1e-9


def test_fast_guard_fills_tranche_on_1m_wick_between_passes(tmp_path, monkeypatch):
    """Resting-limit semantics: a wick that touched the dip limit BETWEEN 5-min
    passes must fill the tranche even though the live ticker already bounced
    (MET touched 0.20632 and bounced; the ticker-only check missed it)."""
    from zambahola_beta.ledger import Ledger, save_ledger
    client = _GuardClient({"WICKUSDT": 1.00}, {"WICK": 100.0, "USDT": 500.0})
    klines = {"WICKUSDT": pd.DataFrame({
        "open": [1.0] * 8, "high": [1.01] * 8,
        "low": [1.0] * 7 + [0.96],   # one wick under the 0.97 limit
        "close": [1.0] * 8, "open_time": range(8)})}
    wa = _fast_guard_env(tmp_path, monkeypatch, client, klines=klines)
    led = Ledger()
    led.record("BUY", "WICKUSDT", usd=100.0, price=1.0, fee_bps=0)
    save_ledger(led)
    state = AppState()
    state.pending_tranches = {
        "WICKUSDT": {"usd": 100.0, "limit": 0.97, "deadline": time.time() + 9999}}
    res = wa.do_fast_guard(AppConfig(), state)
    assert res["ok"] and client.buys == ["WICKUSDT"]
    assert state.pending_tranches == {}


def test_fast_guard_cancels_tranche_for_exited_or_banned_coin(tmp_path, monkeypatch):
    """No dip-buying ghosts: a tranche whose position is gone (stopped out) or
    whose symbol is banned gets CANCELLED, never filled — even if the dip limit
    is touched."""
    from zambahola_beta.ledger import Ledger, save_ledger
    client = _GuardClient({"HOLDUSDT": 1.0, "GONEUSDT": 0.50, "BANUSDT": 0.98},
                          {"HOLD": 100.0, "BAN": 100.0, "USDT": 500.0})
    wa = _fast_guard_env(tmp_path, monkeypatch, client)
    led = Ledger()
    led.record("BUY", "HOLDUSDT", usd=100.0, price=1.0, fee_bps=0)
    led.record("BUY", "BANUSDT", usd=100.0, price=1.0, fee_bps=0)
    save_ledger(led)
    state = AppState()
    state.sell_ban_until = {"BANUSDT": time.time() + 3600}
    state.pending_tranches = {
        "GONEUSDT": {"usd": 50.0, "limit": 0.60, "deadline": time.time() + 9999},  # position gone
        "BANUSDT": {"usd": 50.0, "limit": 0.99, "deadline": time.time() + 9999},   # banned, dip touched
    }
    res = wa.do_fast_guard(AppConfig(), state)
    assert res["ok"] and client.buys == []
    assert state.pending_tranches == {}


def _scout_env(tmp_path, monkeypatch, client, hour_gain=0.12):
    """Env for _early_scout: signal snapshot + hourly-close confirmation klines."""
    import zambahola_beta.data as data_mod
    wa = _fast_guard_env(tmp_path, monkeypatch, client)

    def _kl(symbol, interval="1h", total=3, **kw):
        pc = 1.0  # matches candle_close below
        return pd.DataFrame({"open": [pc, pc], "high": [pc * 1.2, pc * 1.2],
                             "low": [pc, pc], "close": [pc * (1 + hour_gain)] * 2,
                             "open_time": [1, 2]})

    monkeypatch.setattr(data_mod, "fetch_klines", _kl)
    return wa


def test_early_scout_buys_late_crossing_and_dedupes(tmp_path, monkeypatch):
    """H-023: a coin crossing >= +10% above yesterday's close AFTER 12:00 UTC on
    a non-negative base gets a half-slot scout entry ONCE per candle; before the
    window hour nothing fires."""
    from zambahola_beta.ledger import load_ledger
    client = _GuardClient({"UPUSDT": 1.12, "FLATUSDT": 1.01},
                          {"USDT": 1000.0})
    wa = _scout_env(tmp_path, monkeypatch, client)
    cfg = AppConfig(top_n=4, max_order_usd=500.0)
    state = AppState()
    state.auto_execute = True
    state.signal = {"as_of": "2026-08-20", "regime": 1.0,
                    "candle_close": {"UPUSDT": 1.0, "FLATUSDT": 1.0},
                    "ranked": [{"symbol": "UPUSDT", "base_prior": 0.05},
                               {"symbol": "FLATUSDT", "base_prior": 0.05}]}
    led = load_ledger()
    # before the window: no scout
    assert wa._early_scout(cfg, state, client, led, client.all_prices(),
                           client.balances(), now_hour=9) == 0
    # inside the window: UPUSDT (+12%) fires, FLAT (+1%) doesn't
    n = wa._early_scout(cfg, state, client, led, client.all_prices(),
                        client.balances(), now_hour=15)
    assert n == 1 and client.buys == ["UPUSDT"]
    assert state.scout_candle.get("UPUSDT") == "2026-08-20"
    led2 = load_ledger()
    assert led2.positions["UPUSDT"].qty > 0
    # same candle again: deduped, no second buy
    assert wa._early_scout(cfg, state, client, led2, client.all_prices(),
                           client.balances(), now_hour=16) == 0
    assert client.buys == ["UPUSDT"]


def test_early_scout_respects_base_ban_ceiling_and_cap(tmp_path, monkeypatch):
    """No scout for: negative 6d base (DODO trap), banned symbols, vertical
    runners over the pump ceiling (the close-time filter would dump them), or
    beyond scout_max concurrent scouts per candle."""
    from zambahola_beta.ledger import load_ledger
    client = _GuardClient({"AUSDT": 1.15, "BUSDT": 1.15, "CUSDT": 1.15,
                           "DUSDT": 1.15, "VERTUSDT": 1.45},
                          {"USDT": 1000.0})
    wa = _scout_env(tmp_path, monkeypatch, client)
    cfg = AppConfig(top_n=4, max_order_usd=500.0, scout_max=2)  # max_spike_1d=0.20
    state = AppState()
    state.auto_execute = True
    state.sell_ban_until = {"BUSDT": time.time() + 3600}
    state.signal = {"as_of": "2026-08-20", "regime": 1.0,
                    "candle_close": {s: 1.0 for s in
                                     ("AUSDT", "BUSDT", "CUSDT", "DUSDT", "VERTUSDT")},
                    "ranked": [{"symbol": "AUSDT", "base_prior": -0.05},   # dead-week pump
                               {"symbol": "BUSDT", "base_prior": 0.05},    # banned
                               {"symbol": "VERTUSDT", "base_prior": 0.0},  # +45% > ceiling
                               {"symbol": "CUSDT", "base_prior": 0.05},
                               {"symbol": "DUSDT", "base_prior": 0.05}]}
    n = wa._early_scout(cfg, state, client, led := load_ledger(),
                        client.all_prices(), client.balances(), now_hour=20)
    # only C and D qualify; cap=2 allows both; A (base<0), B (ban), VERT (ceiling) skipped
    assert n == 2 and sorted(client.buys) == ["CUSDT", "DUSDT"]
    assert "AUSDT" not in state.scout_candle and "BUSDT" not in state.scout_candle
    assert "VERTUSDT" not in state.scout_candle


def test_manual_sell_books_bans_reentry_and_requires_balance(tmp_path, monkeypatch):
    """Dashboard single-coin sell: full exit booked in the ledger + >=24h re-buy
    ban (the human kicked it out; auto must not re-buy it next cycle)."""
    from zambahola_beta.ledger import Ledger, save_ledger, load_ledger
    client = _GuardClient({"PUMPUSDT": 0.0028}, {"PUMP": 100000.0, "USDT": 10.0})
    wa = _fast_guard_env(tmp_path, monkeypatch, client)
    led = Ledger()
    led.record("BUY", "PUMPUSDT", usd=300.0, price=0.00285, fee_bps=0)
    save_ledger(led)
    cfg = AppConfig()
    state = AppState()
    res = wa.do_sell_symbol(cfg, state, "pump")  # lowercase, bare base name ok
    assert res["ok"] and res["symbol"] == "PUMPUSDT"
    assert client.sells == ["PUMPUSDT"]
    assert load_ledger().positions["PUMPUSDT"].qty <= 1e-9
    assert state.sell_ban_until.get("PUMPUSDT", 0) >= time.time() + 23 * 3600
    client.balances_map["PUMP"] = 0.0
    res2 = wa.do_sell_symbol(cfg, state, "PUMPUSDT")
    assert not res2["ok"]  # nothing left to sell -> clean refusal


def test_fast_guard_profit_floor_banks_green_and_bans_rebuy(tmp_path, monkeypatch):
    """H-021: a position that peaked +12% then fell back to +0.5% must be sold
    GREEN by the 5-min guard instead of riding down to the -12% hard stop, and
    re-entry must be banned so the next cycle doesn't walk it right back in."""
    from zambahola_beta.ledger import Ledger, save_ledger, load_ledger
    client = _GuardClient({"GPSUSDT": 100.5}, {"GPS": 10.0, "USDT": 50.0})
    wa = _fast_guard_env(tmp_path, monkeypatch, client)
    led = Ledger()
    led.record("BUY", "GPSUSDT", usd=1000.0, price=100.0, fee_bps=0)
    led.update_peaks({"GPSUSDT": 112.0})  # ran to +12% overnight
    save_ledger(led)
    cfg = AppConfig()
    state = AppState()
    res = wa.do_fast_guard(cfg, state)
    assert res["ok"] and res["sold"] == 1
    assert client.sells == ["GPSUSDT"]
    assert load_ledger().positions["GPSUSDT"].qty <= 1e-9
    assert state.sell_ban_until.get("GPSUSDT", 0) > time.time()


def test_fast_guard_arms_floor_from_kline_high_between_samples(tmp_path, monkeypatch):
    """THE sampling-gap flaw: price spikes to +8% and round-trips BETWEEN two
    5-min guard passes. Sampled ticker never sees the high — but the 1m kline
    backfill must record it, arm the floor, and bank the position at +0.5%
    instead of letting the peak evaporate to a -12% stop."""
    import pandas as pd
    from zambahola_beta.ledger import Ledger, save_ledger, load_ledger
    spike = pd.DataFrame({"high": [100.2, 108.0, 100.9]})  # the unseen +8% print
    client = _GuardClient({"GPSUSDT": 100.5}, {"GPS": 10.0, "USDT": 50.0})
    wa = _fast_guard_env(tmp_path, monkeypatch, client, klines={"GPSUSDT": spike})
    led = Ledger()
    led.record("BUY", "GPSUSDT", usd=1000.0, price=100.0, fee_bps=0)
    save_ledger(led)  # peak still = entry: the ticker never sampled the spike
    res = wa.do_fast_guard(AppConfig(), AppState())
    assert res["ok"] and res["sold"] == 1
    assert client.sells == ["GPSUSDT"]
    assert load_ledger().positions["GPSUSDT"].qty <= 1e-9


def test_fast_guard_sells_hard_stopped_coin_and_bans_rebuy(tmp_path, monkeypatch):
    """A coin 15% underwater must be cut by the 5-min guard (not wait for the
    hourly cycle) and re-entry banned for the stop cooldown."""
    from zambahola_beta.ledger import Ledger, save_ledger, load_ledger
    client = _GuardClient({"SYNUSDT": 85.0}, {"SYN": 10.0, "USDT": 50.0})
    wa = _fast_guard_env(tmp_path, monkeypatch, client)
    led = Ledger()
    led.record("BUY", "SYNUSDT", usd=1000.0, price=100.0, fee_bps=0)  # now -15%
    save_ledger(led)
    cfg = AppConfig()
    state = AppState()
    res = wa.do_fast_guard(cfg, state)
    assert res["ok"] and res["sold"] == 1
    assert client.sells == ["SYNUSDT"]
    assert load_ledger().positions["SYNUSDT"].qty <= 1e-9
    assert state.sell_ban_until.get("SYNUSDT", 0) > time.time()  # anti-whipsaw


def test_fast_guard_locks_profit_with_vol_adaptive_giveback(tmp_path, monkeypatch):
    """+30% winner that pulled back 8% from its peak: locks with the DEFAULT
    floor (7%), but a wild coin (high realized vol in the last scan) gets the
    wider adaptive band and is left to run — same maths as the hourly cycle."""
    from zambahola_beta.ledger import Ledger, save_ledger
    prices = {"CALMUSDT": 130.0 * 0.92, "WILDUSDT": 130.0 * 0.92}
    client = _GuardClient(prices, {"CALM": 10.0, "WILD": 10.0})
    wa = _fast_guard_env(tmp_path, monkeypatch, client)
    led = Ledger()
    for sym in ("CALMUSDT", "WILDUSDT"):
        led.record("BUY", sym, usd=1000.0, price=100.0, fee_bps=0)
        led.positions[sym].peak = 130.0  # ran to +30%, now gave back 8%
    save_ledger(led)
    cfg = AppConfig()
    state = AppState()
    # last scan snapshot: WILD is hyper-volatile -> adaptive giveback ≈ 16% > 8%
    state.signal = {"ranked": [{"symbol": "WILDUSDT", "realized_vol_ann": 1.25}]}
    res = wa.do_fast_guard(cfg, state)
    assert res["ok"] and res["sold"] == 1
    assert client.sells == ["CALMUSDT"]  # wild coin keeps running


def test_fast_guard_idle_book_makes_no_network_calls(tmp_path, monkeypatch):
    from zambahola_beta.ledger import Ledger, save_ledger

    class _Boom:
        def __getattr__(self, name):
            raise AssertionError("no client calls expected with a flat book")

    wa = _fast_guard_env(tmp_path, monkeypatch, _Boom())
    save_ledger(Ledger())
    res = wa.do_fast_guard(AppConfig(), AppState())
    assert res == {"ok": True, "sold": 0}


class _TrimClient:
    """Sell-only client for _trim_take_profits (full fills at the quoted price)."""

    def __init__(self, prices):
        self._prices = prices
        self.sells: list = []

    def market_order(self, symbol, side, quote_qty=None, **kw):
        assert side == "SELL"
        self.sells.append((symbol, quote_qty))
        px = self._prices[symbol]
        return {"executedQty": str(quote_qty / px),
                "cummulativeQuoteQty": str(quote_qty), "status": "FILLED"}


def test_take_profit_trim_sells_directly_and_latches_per_candle(tmp_path, monkeypatch):
    """A +25% winner banks its trim IMMEDIATELY via market order — on 2026-08-21
    ONG spiked +25%, the trim was logged, and NO order existed because the trim
    rode the rotation plan that the candle gate blocked until tomorrow. The
    tp_candle latch caps it to once per candle (hourly cycles re-fire all day);
    a new candle re-arms; sub-$10 trims are skipped (exchange would refuse)."""
    import zambahola_beta.webapp as wa
    from zambahola_beta.ledger import Ledger, load_ledger, save_ledger
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    led = Ledger()
    led.record("BUY", "UPUSDT", usd=200.0, price=100.0, fee_bps=0)   # 2.0 qty
    led.record("BUY", "DUSTUSDT", usd=20.0, price=1.0, fee_bps=0)    # trim ≈ $7.5 < $10
    save_ledger(led)
    allp = {"UPUSDT": 126.0, "DUSTUSDT": 1.26}  # both +26%
    balances = {"UP": 2.0, "DUST": 20.0, "USDT": 50.0}
    client = _TrimClient(allp)
    cfg = AppConfig()
    state = AppState()
    n = wa._trim_take_profits(client, ["UPUSDT", "DUSTUSDT"], balances, allp,
                              led, cfg, state, "2026-08-21")
    assert n == 1 and [s for s, _ in client.sells] == ["UPUSDT"]
    led2 = load_ledger()
    want_qty = 2.0 * (1 - cfg.take_profit_frac)
    assert abs(led2.positions["UPUSDT"].qty - want_qty) < 0.03
    assert led2.realized > 0  # partial sale above avg banked real profit
    assert state.tp_candle["UPUSDT"] == "2026-08-21"
    assert balances["UP"] < 2.0  # wallet cache reduced so the plan can't resell it
    # same candle -> latched, nothing sold even though still +26%
    assert wa._trim_take_profits(client, ["UPUSDT"], balances, allp,
                                 led2, cfg, state, "2026-08-21") == 0
    # new candle -> re-armed, trims the (still-winning) remainder again
    assert wa._trim_take_profits(client, ["UPUSDT"], balances, allp,
                                 led2, cfg, state, "2026-08-22") == 1
    assert state.tp_candle["UPUSDT"] == "2026-08-22"


def test_exec_mutex_makes_overlapping_order_paths_skip(tmp_path, monkeypatch):
    """If the hourly cycle is mid-flight, the fast guard skips instead of
    double-selling the same coin (and vice versa)."""
    import zambahola_beta.webapp as wa
    monkeypatch.setenv("ZAMBAHOLA_DATA_DIR", str(tmp_path))
    assert wa._EXEC_MUTEX.acquire(blocking=False)
    try:
        res = wa.do_fast_guard(AppConfig(), AppState())
        assert res.get("skipped") == "busy"
        res2 = wa.do_execute(AppConfig(), AppState())
        assert res2.get("skipped") == "busy"
    finally:
        wa._EXEC_MUTEX.release()


def test_net_external_flow_signs_values_and_watermark():
    """ROLL_IN adds, ROLL_OUT subtracts, non-USDT rows are valued at the live
    price, and the watermark advances even for rows we can't value — the exact
    incident: user pulled 76.52 ONDO + $28.93 out and pushed $36.45 back."""
    from zambahola_beta.webapp import _net_external_flow
    rows = [
        {"timestamp": 900, "type": "ROLL_IN", "asset": "USDT", "amount": "999", "status": "CONFIRMED"},  # old
        {"timestamp": 1_000, "type": "ROLL_OUT", "asset": "ONDO", "amount": "76.52", "status": "CONFIRMED"},
        {"timestamp": 1_100, "type": "ROLL_IN", "asset": "USDT", "amount": "29.86", "status": "CONFIRMED"},
        {"timestamp": 1_200, "type": "ROLL_IN", "asset": "USDT", "amount": "6.59", "status": "CONFIRMED"},
        {"timestamp": 1_300, "type": "ROLL_OUT", "asset": "USDT", "amount": "28.93", "status": "CONFIRMED"},
        {"timestamp": 1_400, "type": "ROLL_IN", "asset": "USDT", "amount": "50", "status": "PENDING"},  # not settled
    ]
    net, latest = _net_external_flow(rows, 950, lambda s: 0.39)
    assert latest == 1_300
    assert abs(net - (-76.52 * 0.39 + 29.86 + 6.59 - 28.93)) < 0.01

    # unpriceable asset rows are skipped but still advance the watermark
    def no_price(_s):
        raise RuntimeError("no ticker")
    net2, latest2 = _net_external_flow(
        [{"timestamp": 2_000, "type": "ROLL_OUT", "asset": "XXX", "amount": "5", "status": "CONFIRMED"}],
        1_500, no_price)
    assert net2 == 0.0 and latest2 == 2_000


def test_marginable_universe_fails_open_when_margin_off():
    """Spot/testnet mode never filters the universe — the marginable list only
    matters when orders actually go to the margin wallet."""
    from zambahola_beta.webapp import AppConfig, _marginable_universe
    cfg = AppConfig()
    cfg.margin, cfg.live = False, True
    assert _marginable_universe(cfg) is None
    cfg.margin, cfg.live = True, False
    assert _marginable_universe(cfg) is None


def test_transfer_amount_floors_with_buffer():
    assert _transfer_amount(178.567) == 178.55
    assert _transfer_amount(0.5) == 0.49
    assert _transfer_amount(0.0) == 0.0


def test_dashboard_inline_js_has_valid_syntax(tmp_path):
    """The dashboard went blank TWICE from a broken inline <script> (a stray
    PowerShell line once, a Python-interpreted \\n inside a JS string once).
    Gate the whole UI on `node --check` so that class of regression can't ship."""
    import re
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    from zambahola_beta.webapp import DASHBOARD_HTML

    scripts = re.findall(r"<script>(.*?)</script>", DASHBOARD_HTML, re.S)
    assert scripts, "dashboard must contain an inline <script>"
    for i, js in enumerate(scripts):
        p = tmp_path / f"dash{i}.js"
        p.write_text(js, encoding="utf-8")
        r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True)
        assert r.returncode == 0, f"dashboard script #{i} syntax error:\n{r.stderr[:1200]}"


def test_rearm_rotation_only_when_all_buys_platform_refused():
    from zambahola_beta.webapp import _should_rearm_rotation
    # all planned buys refused by platform caps -> re-arm (retry alternates)
    assert _should_rearm_rotation(2, 0, 2) is True
    assert _should_rearm_rotation(1, 0, 1) is True
    # partial deployment owns the day -> stay consumed
    assert _should_rearm_rotation(2, 1, 1) is False
    # failures for OTHER reasons (network etc.) -> no platform bans, no re-arm
    assert _should_rearm_rotation(2, 0, 0) is False
    # nothing was planned -> nothing to retry
    assert _should_rearm_rotation(0, 0, 0) is False
