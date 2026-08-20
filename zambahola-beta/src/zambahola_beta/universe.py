"""Market-wide trend scanner — widen the agent's horizon to ALL liquid coins.

Instead of a fixed BTC/ETH pair, fetch the most liquid USDT markets, score each
by trend strength, and rotate capital into the strongest uptrends. If the whole
market is down it correctly goes to cash; otherwise market breadth means there is
almost always something trending, so the agent stays active and "looks at the
whole market" like an expert.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from .data import fetch_klines
from .strategy import realized_vol, trend_consensus

TICKER_24H = "https://api.binance.com/api/v3/ticker/24hr"

# last-seen 24h quote volume per symbol (populated by fetch_top_symbols); used by
# the executor for liquidity-aware order sizing without re-hitting the API.
_LAST_VOLUMES: dict[str, float] = {}


def last_volumes() -> dict[str, float]:
    """Most recent 24h quote-volume map from the latest fetch_top_symbols call."""
    return dict(_LAST_VOLUMES)

# established coins with multi-year daily history (for a full-cycle backtest)
LONG_UNIVERSE = [
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "SOLUSDT",
    "LTCUSDT", "LINKUSDT", "DOTUSDT", "AVAXUSDT", "ATOMUSDT", "XLMUSDT", "TRXUSDT",
    "ETCUSDT", "BCHUSDT", "FILUSDT", "ALGOUSDT", "NEARUSDT", "EOSUSDT",
]

# leveraged tokens / stablecoins / wrapped — exclude from the tradable universe
_EXCLUDE_SUFFIX = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
_STABLES = {
    "USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "BUSDUSDT", "DAIUSDT", "EURUSDT",
    "USDPUSDT", "USTUSDT", "PAXGUSDT", "WBTCUSDT", "USD1USDT", "USDEUSDT",
    "USDDUSDT", "GUSDUSDT", "FRAXUSDT", "LUSDUSDT", "USDJUSDT", "AEURUSDT",
    "EURIUSDT", "USDSUSDT", "XUSDUSDT", "RLUSDUSDT", "USDXUSDT", "BFUSDUSDT",
    "USDQUSDT", "EURQUSDT",
}


# absolute dust guard: never trade a coin below this 24h quote volume regardless of
# market conditions — real-world slippage on a market order into a sub-$5M/day coin
# is unacceptable, so this is the hard live-safety floor beneath the dynamic one.
DUST_FLOOR_USD = 5_000_000.0


def fetch_top_symbols(
    n: int = 25,
    *,
    quote: str = "USDT",
    min_quote_volume: float = 50_000_000.0,
    adaptive: bool = False,
    gainers_extra: int = 0,
    session: requests.Session | None = None,
) -> list[str]:
    """Top `n` `quote` markets by 24h quote volume (excludes leveraged/stables).

    Two liquidity modes:

    - Fixed (`adaptive=False`): drop everything below `min_quote_volume`. Safe but
      in a quiet market this can starve the universe to a handful of coins.
    - Dynamic (`adaptive=True`): keep everything above the hard DUST_FLOOR_USD guard
      and take the top `n` by volume. The *effective* floor then floats with the
      market — high when volume is plentiful, lower (but never below the dust guard)
      when the whole market is quiet — so the agent always has a workable universe
      of the most-liquid coins AVAILABLE, while order-sizing (participation cap)
      separately protects each fill against slippage on the thinner names.

    `gainers_extra` > 0 additionally APPENDS the strongest 24h GAINERS (by
    priceChangePercent, still above the liquidity floor) that didn't make the
    volume cut — the exact coins a user sees on the Binance "top gainers" screen.
    Ranking by volume alone can miss a mid-cap coin up 30% today; appending it
    here only means the SCANNER sees and scores it — every entry filter (trend,
    pump, drawdown, conviction) still applies before any buy.

    Symbols must be pure-ASCII tickers (real Binance uses Latin symbols; anything
    else is filtered defensively). The 24h volume map is cached in _LAST_VOLUMES.
    """
    floor = DUST_FLOOR_USD if adaptive else min_quote_volume
    sess = session or requests.Session()
    r = sess.get(TICKER_24H, timeout=20)
    r.raise_for_status()
    rows = r.json()
    cand = []
    for t in rows:
        sym = t.get("symbol", "")
        if not sym.endswith(quote) or not sym.isascii():
            continue
        if sym in _STABLES or any(sym.endswith(s) for s in _EXCLUDE_SUFFIX):
            continue
        try:
            vol = float(t.get("quoteVolume", 0.0))
        except (TypeError, ValueError):
            continue
        if vol < floor:
            continue
        try:
            pct = float(t.get("priceChangePercent", 0.0) or 0.0)
        except (TypeError, ValueError):
            pct = 0.0
        cand.append((sym, vol, pct))
    cand.sort(key=lambda x: x[1], reverse=True)
    _LAST_VOLUMES.clear()
    _LAST_VOLUMES.update({s: v for s, v, _ in cand})
    out = [s for s, _, _ in cand[:n]]
    if gainers_extra > 0:
        chosen = set(out)
        gainers = sorted((c for c in cand[n:] if c[0] not in chosen and c[2] > 0),
                         key=lambda x: x[2], reverse=True)
        out.extend(s for s, _, _ in gainers[:gainers_extra])
    return out


def fetch_frames(
    symbols: list[str],
    *,
    interval: str = "1d",
    total: int = 400,
    min_bars: int = 120,
    max_workers: int = 8,
    session: requests.Session | None = None,
) -> dict[str, pd.DataFrame]:
    """Resilient PARALLEL multi-symbol fetch: skip any symbol that errors/short.

    Each worker uses its own Session (requests Sessions are not thread-safe).
    Parallelism turns a ~20s sequential scan into a few seconds.
    """
    def _one(sym: str) -> tuple[str, pd.DataFrame | None]:
        try:
            df = fetch_klines(sym, interval, total, session=requests.Session())
        except Exception:  # noqa: BLE001
            return sym, None
        return sym, df if len(df) >= min_bars else None

    out: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for sym, df in ex.map(_one, symbols):
            if df is not None:
                out[sym] = df
    return out


def trend_score(close: pd.Series, *, leader: pd.Series | None = None) -> dict:
    """Multi-factor trend strength for one coin (causal, last bar):

    - consensus: fraction of bullish trend votes (SMA50/100/200 + 90d).
    - mom90 / mom30: medium and short momentum.
    - vol: annualised realised vol (risk).
    - risk_adj: mom90 / vol (Sharpe-like — reward per unit of risk).
    - accel: mom30 - mom90/3 (is the move accelerating vs its own pace?).
    - rel_strength: 90d return minus the market leader's (BTC) — true alpha.
    """
    cons = float(trend_consensus(close).iloc[-1])
    mom90 = float(close.pct_change(90).iloc[-1]) if len(close) > 90 else 0.0
    mom30 = float(close.pct_change(30).iloc[-1]) if len(close) > 30 else 0.0
    rv = float(realized_vol(close, 30).iloc[-1]) if len(close) > 30 else 0.0
    risk_adj = (mom90 / rv) if rv > 0 else 0.0
    accel = mom30 - mom90 / 3.0
    rel = 0.0
    if leader is not None and len(leader) > 90:
        rel = mom90 - float(leader.pct_change(90).iloc[-1])
    # trailing drawdown: how far below the recent (60-bar) high we are now
    win = min(60, len(close))
    hi = float(close.rolling(win).max().iloc[-1]) if win > 0 else float(close.iloc[-1])
    dd_high = (float(close.iloc[-1]) / hi - 1.0) if hi > 0 else 0.0
    # single-day spike vs the base trend BEFORE it: a genuine uptrend builds over many
    # days (base_prior high); a pump is one green day sitting on a dead/negative week
    # (base_prior <= 0) — the exact DODO trap (+44% in 1 day, -5% the prior 6 days).
    ret1d = float(close.pct_change(1).iloc[-1]) if len(close) > 1 else 0.0
    base_prior = (float(close.iloc[-2]) / float(close.iloc[-8]) - 1.0) if len(close) >= 8 else 0.0
    return {
        "consensus": cons,
        "momentum": round(mom90, 4),
        "mom30": round(mom30, 4),
        "vol": round(rv, 3),
        "risk_adj": round(risk_adj, 3),
        "accel": round(accel, 4),
        "rel_strength": round(rel, 4),
        "dd_high": round(dd_high, 4),
        "ret1d": round(ret1d, 4),
        "base_prior": round(base_prior, 4),
    }


def smart_score(s: dict, dd_penalty: float = 0.0) -> float:
    """Composite conviction for an uptrend: reward risk-adjusted momentum,
    acceleration, and relative strength vs the market — gated by trend
    consensus so we never chase a coin that isn't actually trending up.

    dd_penalty>0 scales the score DOWN for coins trading deep below their recent
    high (rolling over), so clean trends near their highs are preferred over
    'high past-momentum but now bleeding' names. 0 = original behaviour."""
    if s["consensus"] < 0.5 or s["momentum"] <= 0:
        return 0.0
    base = s["consensus"] * (
        max(0.0, s["risk_adj"])
        + 0.5 * max(0.0, s["accel"])
        + 0.3 * max(0.0, s["rel_strength"])
        + 0.2 * max(0.0, s["momentum"])
    )
    if dd_penalty > 0:
        # dd_high <= 0 (drawdown from recent high); deeper -> larger cut.
        base *= max(0.0, 1.0 + dd_penalty * s.get("dd_high", 0.0))
    return base


def suggest_leverage(
    vol_ann: float,
    score: float,
    best_score: float,
    consensus: float,
    regime: float,
    dd_high: float,
    ret1d: float,
    *,
    lev_target_vol: float = 0.9,
    max_lev: float = 10.0,
    liq_sigmas: float = 3.0,
    spike_1x: float = 0.15,
    periods_per_year: float = 365.0,
    is_held: bool = False,
) -> float:
    """Per-coin leverage suggestion (x1..x`max_lev`) from a PRECISE risk read —
    the multiplier a futures position could carry so that:

    1. VOL BUDGET — the levered position's annualised vol ~= `lev_target_vol`:
       raw = lev_target_vol / vol_ann. A calm 30%-vol trend can carry ~3x; a
       150%-vol coin gets 0.6 -> floored to 1x. Same math as the spot vol-target,
       extended above 1.
    2. CONVICTION TILT — scaled by score relative to the book's best pick
       (0.6 + 0.4 * score/best): the strongest signal keeps the full budget,
       marginal picks get ~60% of it. "This one is very strong -> take more."
    3. REGIME — multiplied by the market risk-on scale [0.4..1]: no max leverage
       in a weak market even for a pretty chart.
    4. LIQUIDATION SAFETY (hard cap) — an isolated futures position at L
       liquidates ~1/L below entry; require that distance to be >= `liq_sigmas`
       daily standard deviations: L <= 1 / (liq_sigmas * daily_vol). A coin
       moving 8%/day can NEVER carry 10x (one normal day = wipeout).
    5. NEVER LEVER A SPIKE — if the last day already jumped >= `spike_1x` the
       entry is chase-risk: hard 1x regardless of score (DODO-type protection).
       Applies to NEW entries only (`is_held=False`): forcing an already-held
       winner down to 1x on its best day is a forced sell into strength followed
       by a re-lever the next day — pure churn (fees both ways). A held position
       keeps its vol-budget leverage; rising vol shrinks it naturally.
    6. TREND QUALITY — consensus below ~0.9 shaves the budget linearly (a 0.75
       consensus trend is not "very strong" evidence).

    Returns a value rounded to 0.1, clamped to [1.0, max_lev]. This is the
    ADVISOR: spot execution ignores it (spot cannot lever); futures execution
    (when enabled) uses it per position.
    """
    if max_lev <= 1.0 or vol_ann <= 0 or best_score <= 0 or score <= 0:
        return 1.0
    if ret1d >= spike_1x and not is_held:
        return 1.0  # fresh vertical candle -> never lever a NEW chase entry
    raw = (lev_target_vol / vol_ann)
    raw *= 0.6 + 0.4 * min(1.0, score / best_score)          # conviction tilt
    # market regime: SOFT here (sqrt) — full market caution is applied once at the
    # PORTFOLIO level (gross notional <= lev_gross_cap * regime). Cutting per-coin by
    # the full regime too would double-count it and choke leverage to ~1x in any
    # non-euphoric market, hiding the coin's real risk-capacity from the advisor.
    raw *= max(0.6, min(1.0, regime ** 0.5))
    raw *= max(0.5, min(1.0, consensus / 0.9))               # trend quality
    raw *= max(0.5, 1.0 + dd_high / 0.24)                    # freshness: -12% dd -> x0.5
    daily_vol = vol_ann / (periods_per_year ** 0.5)
    if daily_vol > 0:
        raw = min(raw, 1.0 / (liq_sigmas * daily_vol))       # liquidation safety cap
    return float(max(1.0, min(max_lev, round(raw, 1))))


def market_regime(frames: dict[str, pd.DataFrame], leader: str = "BTCUSDT",
                  chop_dampener: bool = True, chop_er_window: int = 30) -> float:
    """Risk-on/off scale from THREE factors, not just BTC:

    1. Leader trend (BTC consensus) — alts crash with BTC.
    2. Market breadth — the fraction of the scanned universe that is itself in an
       uptrend. BTC can look fine while the rest of the market rolls over (a
       classic "BTC-only" trap); breadth catches that internal weakness.
    3. Chop dampener — Kaufman Efficiency Ratio of the leader (|net move| /
       sum |daily moves| over `chop_er_window` days). Momentum entries whipsaw in
       trendless tape even when consensus/breadth look fine; below ER 0.25 the
       regime is scaled by 0.5+2*ER (smooth, floor 0.5x). A/B on the 4.4y basket:
       Sharpe 1.05->1.22, max DD -47%->-40%, return +349%->+437% at LESS exposure
       (63%->52%); plateau is stable across ER windows 20-40 (peak at 30).

    Trend factors combine 60/40 so a strong BTC with collapsing breadth still
    de-risks. Never zero — strong relative trends can still earn at reduced size."""
    btc_cons = 1.0
    er = 1.0
    if leader in frames:
        close = frames[leader]["close"].astype(float).reset_index(drop=True)
        if len(close) >= 200:
            btc_cons = float(trend_consensus(close).iloc[-1])
        if chop_dampener and len(close) > chop_er_window:
            net_move = abs(float(close.iloc[-1]) - float(close.iloc[-1 - chop_er_window]))
            path_len = float(close.diff().abs().iloc[-chop_er_window:].sum())
            if path_len > 0:
                er = net_move / path_len

    up = 0
    tot = 0
    for sym, df in frames.items():
        c = df["close"].astype(float).reset_index(drop=True)
        if len(c) < 200:
            continue
        tot += 1
        if float(trend_consensus(c).iloc[-1]) >= 0.5:
            up += 1
    breadth = (up / tot) if tot else btc_cons

    combined = 0.6 * btc_cons + 0.4 * breadth
    regime = 0.4 + 0.6 * combined
    if chop_dampener:
        regime *= min(1.0, 0.5 + 2.0 * er)
    return round(regime, 3)


def scan(
    frames: dict[str, pd.DataFrame],
    *,
    top_n: int = 5,
    target_vol: float = 0.6,
    max_total: float = 1.0,
    min_consensus: float = 0.75,
    stop_pct: float = 0.35,
    conviction_power: float = 1.5,
    vol_power: float = 1.0,
    cap_vol_ref: float = 0.0,
    max_correlation: float = 0.85,
    corr_window: int = 60,
    min_vol: float = 0.10,
    max_weight: float = 1.0,
    held: set | None = None,
    hold_buffer: int = 2,
    leader: str = "BTCUSDT",
    use_regime: bool = True,
    exclude: set | None = None,
    starter_frac: float = 0.0,
    starter_max_vol: float = 1.5,
    starter_min_mom30: float = -0.10,
    starter_regime_min: float = 0.0,
    dd_penalty: float = 0.0,
    entry_max_dd: float = 0.12,
    max_spike_1d: float = 0.0,
    spike_base_max: float = 0.0,
    min_score_frac: float = 0.0,
    chop_dampener: bool = True,
    max_lev: float = 0.0,
    lev_target_vol: float = 0.9,
    lev_gross_cap: float = 3.0,
    lev_overrides: dict | None = None,
) -> dict:
    """Rank coins by a smart composite score, allocate to the strongest
    uptrends (vol-targeted, conviction-tilted), scaled by market regime, with a
    trailing stop that refuses coins that have fallen hard from their highs.

    `exclude` drops symbols from PICK eligibility (e.g. coins under a re-entry
    ban) so the book fills with the next-best available uptrend instead of leaving
    that capital idle in cash — the ban is honoured without wasting the slot."""
    lead_close = None
    if leader in frames:
        lead_close = frames[leader]["close"].astype(float).reset_index(drop=True)

    scored = []
    for sym, df in frames.items():
        close = df["close"].astype(float).reset_index(drop=True)
        if len(close) < 120:
            continue
        s = trend_score(close, leader=lead_close)
        s["symbol"] = sym
        s["price"] = round(float(close.iloc[-1]), 6)
        s["score"] = round(smart_score(s, dd_penalty=dd_penalty), 4)
        s["stopped"] = s["dd_high"] <= -abs(stop_pct)
        scored.append(s)

    regime = market_regime(frames, leader, chop_dampener=chop_dampener) if use_regime else 1.0
    effective_total = max_total * regime

    # eligible = clear uptrend, positive conviction, not stopped out, AND real
    # volatility (min_vol auto-excludes stablecoins/pegged tokens — vol ~0).
    # mom30 > 0 also required: refuse a coin that's rolling over short-term even if
    # its medium trend is still up -> fewer marginal entries, auto-smaller book in
    # weak markets (we just hold more cash instead of forcing weak picks).
    banned = set(exclude or [])

    def _core_ok(s: dict) -> bool:
        return (s["consensus"] >= min_consensus and s["score"] > 0
                and not s["stopped"] and s["vol"] >= min_vol
                and s["symbol"] not in banned)

    def _not_pump(s: dict) -> bool:
        # reject a fresh single-day SPIKE sitting on a dead/negative base — that's a
        # pump, not a sustained trend (DODO +44% in 1 day on a -5% prior 6d -> reverted
        # -12%). A real trend that also popped today keeps a strongly positive base
        # (DEXE +25% on a +59% prior 6d) and is NOT rejected. Off when max_spike_1d<=0.
        if max_spike_1d <= 0:
            return True
        return not (s.get("ret1d", 0.0) >= max_spike_1d
                    and s.get("base_prior", 0.0) <= spike_base_max)

    # FULL picks: pass the strict short-term-momentum gate (mom30 > 0), be near their
    # recent high (dd_high > -entry_max_dd), and NOT be a one-day pump (_not_pump).
    # Coins already rolled over >12% from peak are 'past momentum' traps — refuse new
    # entries (ZEC -24%, TLM -23% bled on stale 90d momentum; DODO was a 1-day spike).
    full = [s for s in scored if _core_ok(s) and s["mom30"] > 0
            and s["dd_high"] > -abs(entry_max_dd) and _not_pump(s)]
    # relative CONVICTION FLOOR: in a weak market only a couple of coins score well;
    # funding a marginal-score pick next to a conviction pick just bleeds (and on a
    # small live book its slice can't even fill). Drop full picks scoring below
    # min_score_frac x the best full score — hold cash instead. Long-basket A/B
    # (4.4y, 20 coins): +173%->+179% return, dd -41%->-40%, WFE ~2.0 at 0.30.
    floor_val = 0.0
    if min_score_frac > 0 and full:
        floor_val = min_score_frac * max(s["score"] for s in full)
        full = [s for s in full if s["score"] >= floor_val]
    for s in full:
        s["_starter"] = False

    # STARTER picks (optional): CALM, trend-confirmed coins whose short momentum only
    # softened (mom30 in (starter_min_mom30, 0]) enter at a reduced weight so idle cash
    # is deployed into confirmed uptrends instead of sitting out. Backtest (starter A/B):
    # in trending markets this lifted return +94%->+116% and CUT drawdown -33%->-27%.
    # A walk-forward split showed the edge is REGIME-DEPENDENT (big in trends, a small
    # drag in chop), so starters are gated to risk-on markets (regime >= starter_regime_min):
    # that keeps ~96% of the trend upside while removing the choppy-market drag entirely.
    starters: list[dict] = []
    if starter_frac > 0 and regime >= starter_regime_min:
        starters = [
            s for s in scored
            if _core_ok(s) and s["mom30"] <= 0 and s["mom30"] > starter_min_mom30
            and s["vol"] <= starter_max_vol
        ]
        for s in starters:
            s["_starter"] = True

    # full picks first (best score), starters after — a starter never displaces a coin
    # that clears the strict gate
    full.sort(key=lambda s: s["score"], reverse=True)
    starters.sort(key=lambda s: s["score"], reverse=True)
    eligible = full + starters

    # diversification: greedily take the highest scores, skipping any candidate
    # too correlated with one already picked (avoid a book that all crashes together)
    def _ret(sym: str) -> pd.Series:
        c = frames[sym]["close"].astype(float)
        return c.pct_change().tail(corr_window).reset_index(drop=True)

    held = set(held or [])
    # build a diversified shortlist a bit longer than top_n (grace zone for held)
    shortlist_n = top_n + (hold_buffer if held else 0)
    diversified: list[dict] = []
    corr_skipped: set[str] = set()
    for s in eligible:
        if len(diversified) >= shortlist_n:
            break
        if max_correlation < 1.0 and diversified:
            r = _ret(s["symbol"])
            too_corr = False
            for p in diversified:
                try:
                    c = r.corr(_ret(p["symbol"]))
                except Exception:  # noqa: BLE001
                    c = None
                if c is not None and c > max_correlation:
                    too_corr = True
                    break
            if too_corr:
                corr_skipped.add(s["symbol"])
                continue
        diversified.append(s)

    # hysteresis: keep coins we already hold while they stay in the shortlist
    # (don't churn on borderline rank flips); fill the rest with the best new trends
    kept = [s for s in diversified if s["symbol"] in held][:top_n]
    kept_syms = {s["symbol"] for s in kept}
    fill = [s for s in diversified if s["symbol"] not in kept_syms]
    picks = (kept + fill)[:top_n]
    picks.sort(key=lambda s: s["score"], reverse=True)

    targets: dict[str, float] = {}
    if picks:
        # weight = vol-target x conviction; normalise to the regime-scaled budget
        raw = {}
        for s in picks:
            # vol-target with an adjustable power: vol_power>1 penalises hyper-volatile
            # coins much harder, so a 400%-vol coin can't dominate the book on score alone.
            vscale = min(1.0, (target_vol / s["vol"]) ** vol_power) if s["vol"] > 0 else 0.0
            conviction = max(0.1, s["score"]) ** conviction_power
            mult = starter_frac if s.get("_starter") else 1.0
            raw[s["symbol"]] = max(0.0, vscale) * conviction * mult
        ssum = sum(raw.values()) or 1.0
        for sym, w in raw.items():
            targets[sym] = round(w / ssum * effective_total, 4)
        # concentration cap: no single coin above max_weight of the book; the
        # trimmed excess simply stays in cash (safer than forcing it into a weaker coin)
        if max_weight < 1.0:
            cap = max_weight * effective_total
            vmap = {s["symbol"]: s["vol"] for s in picks}
            for sym in list(targets):
                c = cap
                # vol-aware cap: a hyper-volatile coin gets a tighter ceiling so it
                # can't dominate the book on score alone (cap_vol_ref=0 disables).
                if cap_vol_ref > 0 and vmap.get(sym, 0.0) > 0:
                    c = cap * min(1.0, cap_vol_ref / vmap[sym])
                if targets[sym] > c:
                    targets[sym] = round(c, 4)

    # PER-COIN LEVERAGE ADVISOR (x1..x`max_lev`): how much a futures position in each
    # pick could carry, from vol budget + conviction + regime + liquidation safety
    # (see suggest_leverage). A MANUAL override (lev_overrides[SYM]) is EXPLICIT: it
    # replaces the advisor for that coin (clamped to [1, max_lev]) for experimentation.
    # Portfolio guard: total levered notional (sum w*lev) is capped at
    # lev_gross_cap * regime; the scale-down protects manual overrides first and only
    # trims them as a last resort. ADVISORY on spot (execution stays 1x); futures
    # execution consumes it directly.
    ov = {k: float(v) for k, v in (lev_overrides or {}).items() if float(v) >= 1.0}
    leverage: dict[str, float] = {}
    overridden: set[str] = set()
    if picks:
        best = max(s["score"] for s in picks)
        ceil = max(max_lev, 1.0)
        for s in picks:
            sym = s["symbol"]
            if sym in ov:
                leverage[sym] = max(1.0, min(ceil, ov[sym]))
                overridden.add(sym)
            elif s.get("_starter"):
                leverage[sym] = 1.0  # starters are probes: never levered
            else:
                leverage[sym] = suggest_leverage(
                    s["vol"], s["score"], best, s["consensus"], regime,
                    s["dd_high"], s.get("ret1d", 0.0),
                    lev_target_vol=lev_target_vol, max_lev=max_lev,
                    is_held=sym in held,  # spike guard is for NEW chase entries only
                )
        cap_gross = lev_gross_cap * regime
        gross = sum(targets.get(sym, 0.0) * leverage.get(sym, 1.0) for sym in targets)
        if max_lev > 1.0 and lev_gross_cap > 0 and gross > cap_gross > 0:
            # protect overrides: scale advisor coins down first, trim overrides last
            adv_syms = [s for s in targets if s not in overridden]
            ov_gross = sum(targets.get(s, 0.0) * leverage.get(s, 1.0) for s in overridden)
            adv_gross = sum(targets.get(s, 0.0) * leverage.get(s, 1.0) for s in adv_syms)
            room = cap_gross - ov_gross
            if room > 0 and adv_gross > room:
                scale = room / adv_gross
                for sym in adv_syms:
                    leverage[sym] = max(1.0, round(leverage[sym] * scale, 1))
            elif room <= 0:  # overrides alone exceed the cap -> trim everything (safety)
                scale = cap_gross / gross
                for sym in leverage:
                    leverage[sym] = max(1.0, round(leverage[sym] * scale, 1))

    # WHY-NOT report: for every scored coin that got no allocation, name the FIRST
    # decisive gate that rejected it. This is pure observability (no strategy change):
    # it answers "the top gainer is flying, why didn't you buy it?" with the exact
    # tested rule that said no, instead of leaving the operator guessing.
    def _why_not(s: dict) -> str:
        dd = s["dd_high"] * 100
        if s["symbol"] in banned:
            return "محظورة مؤقتاً (تبريد وقف/حظر يدوي)"
        if s["stopped"]:
            return f"هابطة {abs(dd):.0f}% من قمتها (وقف الدخول)"
        if s["consensus"] < min_consensus:
            return f"توافق ترند ضعيف ({s['consensus']:.2f})"
        if s["score"] <= 0:
            return "نقاط ≤ صفر (لا ترند صافي)"
        if s["vol"] < min_vol:
            return "تذبذب شبه معدوم (مستقرة/مربوطة)"
        if s["mom30"] <= 0:
            return f"زخم 30 يوم سالب ({s['mom30'] * 100:+.0f}%)"
        if s["dd_high"] <= -abs(entry_max_dd):
            return f"بعيدة {abs(dd):.0f}% عن قمتها (حد الدخول {abs(entry_max_dd) * 100:.0f}%)"
        if not _not_pump(s):
            return (f"فلتر المضخة: قفزة يوم {s.get('ret1d', 0.0) * 100:+.0f}% "
                    f"على قاعدة {s.get('base_prior', 0.0) * 100:+.0f}%")
        if floor_val > 0 and s["score"] < floor_val:
            return f"تحت أرضية القناعة ({s['score']:.2f} < {floor_val:.2f})"
        if s["symbol"] in corr_skipped:
            return "مرتبطة بمركز مُختار (قاعدة التنويع)"
        return "خارج المقاعد المتاحة (نقاط أقل من المختارين)"

    rejections = [
        {"symbol": s["symbol"], "score": s["score"], "why": _why_not(s)}
        for s in sorted(scored, key=lambda s: s["score"], reverse=True)
        if s["symbol"] not in targets
    ][:15]

    ranked = []
    for s in sorted(scored, key=lambda s: s["score"], reverse=True):
        if s["symbol"] in targets:
            action = "INVEST"
        elif s["consensus"] >= min_consensus and s["stopped"]:
            action = "STOP"  # would qualify, but trailing stop hit -> protect
        elif s["consensus"] >= min_consensus:
            action = "UPTREND"
        else:
            action = "CASH"
        ranked.append({
            "symbol": s["symbol"],
            "price": s["price"],
            "trend_consensus": round(s["consensus"], 2),
            "momentum": s["momentum"],
            "mom30": s.get("mom30", 0.0),
            "risk_adj": s["risk_adj"],
            "rel_strength": s["rel_strength"],
            "score": s["score"],
            "dd_high": s["dd_high"],
            "realized_vol_ann": s["vol"],
            # ret1d/base_prior feed the H-022 staged-entry split and the H-023
            # early scout — dropping them here silently disabled both features.
            "ret1d": s.get("ret1d", 0.0),
            "base_prior": s.get("base_prior", 0.0),
            "target_weight": targets.get(s["symbol"], 0.0),
            "lev": leverage.get(s["symbol"], 0.0),
            "lev_manual": s["symbol"] in overridden,
            "action": action,
        })

    cash = round(max(0.0, 1.0 - sum(targets.values())), 4)
    return {
        "mode": "scan",
        "scanned": len(scored),
        "regime": regime,
        "picks": list(targets.keys()),
        "targets": targets,
        "leverage": leverage,
        "lev_overridden": sorted(overridden),
        "gross_exposure": round(sum(
            targets.get(sym, 0.0) * leverage.get(sym, 1.0) for sym in targets), 4),
        "cash_weight": cash,
        "ranked": ranked,
        "rejections": rejections,
    }


def best_uptrends(ranked: list[dict], k: int = 8) -> list[dict]:
    return ranked[:k]
