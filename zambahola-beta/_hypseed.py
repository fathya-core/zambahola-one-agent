"""Seed the hypothesis ledger with the REAL experiment history of this project.

Every entry below was actually run (sessions 2026-08-10..17). Windows consumed by
those experiments are burned per family: their next judgment requires new future.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")

from pathlib import Path

from zambahola_beta.hypotheses import Hypothesis, Ledger, Windows

LED = Ledger(Path("research/hypotheses.jsonl"))
WIN = Windows(Path("research/windows.json"))
W44 = ("2022-06-01", "2026-08-17")  # the 4.4y basket window all A/Bs consumed

H = [
    # ---- shipped (evidence-positive) ----
    Hypothesis("H-001", "مخمد التقطع ER30", "exposure.regime.trendiness_er",
               "momentum entries whipsaw in trendless tape; scaling exposure by leader efficiency-ratio cuts chop losses more than trend gains",
               "binds only when leader ER<0.25", "daily closes t-30..t",
               "A/B 4.4y: Sharpe/MDD worse than base OR unstable across ER 20-40",
               {"chop_dampener": True, "chop_er_window": 30},
               status="SHIPPED",
               result={"sharpe": "1.05->1.22", "mdd": "-47->-40", "ret": "+349->+437", "exposure": "63->52"}),
    Hypothesis("H-008", "تبريد 14 يوم بعد الوقف", "cooldown.stop.reentry",
               "post-stop rebuys re-enter the same whipsaw; a long cooldown skips the dead zone",
               "after any trailing/hard stop", "stop event time",
               "cooldown sweep: shorter beats 14d",
               {"stop_cooldown_days": 14.0}, status="SHIPPED",
               result={"sweep": "14d best vs 3/7/21"}),
    Hypothesis("H-009", "فلتر المضخة", "entry.filter.pump_spike",
               "a 1-day spike on a dead 6-day base is distribution, not trend (DODO/KAITO); refusing it avoids -10..-30% reversion",
               "entry time only", "daily closes t-7..t",
               "A/B: filter reduces return more than it reduces MDD",
               {"max_spike_1d": 0.10, "spike_base_max": 0.0}, status="SHIPPED",
               result={"KAITO_class_entries": "blocked; backtest neutral-positive"}),
    Hypothesis("H-010", "حارس السكين الطايح", "entry.filter.live_gap",
               "signal candle close vs live price gap >10% means the entry premise died intraday; buying the gap is catching a knife",
               "execution moment", "live ticker vs signal candle close",
               "guard blocks entries that then outperform",
               {"max_entry_gap_pct": 0.10}, status="SHIPPED",
               result={"ACE_week": "blocked 20+ entries, coin fell -39%", "saved_usd": "~50+"}),
    Hypothesis("H-011", "جودة الدخول (تراجع من القمة)", "entry.filter.drawdown",
               "coins >12% below their 60d high carry stale momentum (ZEC/TLM); refuse full entries",
               "entry time", "daily closes t-60..t",
               "A/B: dd gate cuts winners more than losers",
               {"entry_max_dd": 0.12, "dd_penalty": 1.0}, status="SHIPPED",
               result={"ab": "improved expectancy; shipped with dd_penalty"}),
    Hypothesis("H-012", "أرضية القناعة النسبية", "allocation.conviction_floor",
               "marginal-score picks next to a strong best pick bleed fees (UNI 0.05 vs DEXE 3.83); funding only >=30% of best score concentrates capital",
               "allocation time", "scan scores",
               "A/B: floor reduces diversification benefit more than marginal bleed",
               {"min_score_frac": 0.30}, status="SHIPPED",
               result={"ab": "dd -41->-40, WFE ~2.0, fewer sub-$10 slices"}),
    Hypothesis("H-013", "طبقة البادئ", "allocation.starter_tier",
               "calm uptrends whose short momentum only softened deserve reduced-weight entries instead of pure cash",
               "regime>=starter_regime_min", "daily closes",
               "A/B: starter tier drags Sharpe",
               {"starter_frac": 0.5}, status="SHIPPED",
               result={"ab": "deploys idle cash, neutral Sharpe, higher utilization"}),
    Hypothesis("H-014", "صمام ربح المحفظة النسبي", "exit.portfolio_ratchet",
               "portfolio-level giveback after a real run should be banked; arming threshold must scale with capital (fixed $ dies on capital change)",
               "pnl > arm threshold", "equity curve",
               "ratchet fires on noise or blocks big runners",
               {"port_tp_arm_frac": 0.05}, status="SHIPPED",
               result={"fix": "stale $2500 arm needed +92% on small capital; now 5% of budget"}),
    Hypothesis("H-015", "التدوير المرن", "rotation.flex_rearm",
               "when stops empty the book intraday, freed budget idles ~19h; ONE extra same-candle rotation recycles it under guards",
               "deployed<50% of plan & >=3h since rotation", "book state",
               "flex causes churn or negative expectancy entries",
               {"flex_rearm": True, "flex_rearm_frac": 0.5}, status="SHIPPED",
               result={"live": "not yet fired; guards verified"}),
    Hypothesis("H-017", "بوابة التدوير اليومية", "rotation.daily_gate",
               "intraday re-ranking churns fees on noise; entries only on a NEW closed daily candle",
               "always", "candle close times",
               "gate misses profitable intraday rotations systematically",
               {"rotation": "daily_candle"}, status="SHIPPED",
               result={"live": "churn eliminated; exits stay intraday via guards"}),
    # ---- rejected (evidence-negative) — the memory that stops zombie ideas ----
    Hypothesis("H-002", "تأكيد زخم الأسبوع", "entry.filter.momentum_confirm",
               "green last-week filters chop entries",
               "entry time", "daily closes t-7..t",
               "MDD or Sharpe worse",
               {"mom7_confirm": True}, status="REJECTED",
               result={"ret": "+506%", "sharpe": "1.18<1.22", "mdd": "-54.8 vs -40.2 (+15pts WORSE)"}),
    Hypothesis("H-003", "تأكيد خط أسبوعي (SMA98/140)", "entry.filter.level_confirm",
               "price above ~20w line = higher-timeframe agreement",
               "entry time", "daily closes t-140..t",
               "no Sharpe/MDD improvement beyond noise",
               {"weekly_sma": 140}, status="REJECTED",
               result={"sma140": "worse everywhere", "sma98": "delta 0.01 sharpe = noise"}),
    Hypothesis("H-004", "مظلة القائد للكاش الخامل", "allocation.leader_fallback",
               "idle cash rides BTC when BTC itself trends (leader-led bounces)",
               "BTC consensus>=0.6 & mom30>0", "daily closes",
               "no return/Sharpe gain on 4.4y",
               {"leader_fallback": 1.0}, status="REJECTED",
               result={"ret": "313-315 vs 317 base", "note": "gate never opens in counter-trend bounces — the felt missed-bounce is not capturable by trend logic"}),
    Hypothesis("H-005", "دفتر الشورت على الهابط", "book.short.downtrend",
               "strongest downtrends earn on the short side while spot sits in cash",
               "consensus<=0.25 & mom90<0", "daily closes",
               "return/Sharpe worse than long-only",
               {"allow_short": True}, status="REJECTED",
               result={"ret": "144 vs 288 base (HALVED)", "sharpe": "0.75 vs 1.06", "last120d": "-6%",
                       "why": "alt downtrends contain +30% squeeze days; short skew is terrible"}),
    Hypothesis("H-006", "وقف متدرج يشتد مع الربح", "exit.trailing.progressive",
               "tightening the trail as gains grow banks winners earlier",
               "position in profit", "position peak",
               "total return drops (winners cut early)",
               {"trail": "progressive"}, status="REJECTED",
               result={"trailsweep": "hurt returns in every tier tested"}),
    Hypothesis("H-007", "عائلة الجني الضيق/أرضية التعادل", "exit.banking.tight",
               "bank small gains / never let green turn red",
               "position in profit", "position pnl",
               "expectancy falls (kills the few big runners that fund the system)",
               {"family": "tight_banking"}, status="REJECTED",
               result={"ab": "lost in every variant; the engine earns from rare +25% runners"}),
    # ---- knowledge (not a strategy: honesty upgrades) ----
    Hypothesis("H-016", "ضريبة الناجين مقاسة", "knowledge.survivorship",
               "backtest on survivors overstates returns; dead coins (LUNA/SRM/WAVES/MIR/TORN/FTT) quantify the tax",
               "all", "delisted-coin archives (data.binance.vision)",
               "n/a (measurement)",
               {"dead_coins": 6}, status="KNOWLEDGE",
               result={"sharpe": "1.22->1.13", "mdd": "-40.2->-41.8", "verdict": "no blow-up; expect ~0.75-0.8x of survivor backtest"}),
]

n_ok = 0
for h in H:
    r = LED.register(h)
    if r.get("ok"):
        n_ok += 1
    else:
        print("skip", h.id, r.get("error"), "->", r.get("prior"))
print(f"registered {n_ok}/{len(H)}")

# burn the consumed evidence window per tested family (honest anti-leakage:
# every family above was developed AND judged while looking at this window)
fams = {"exposure.regime", "cooldown.stop", "entry.filter", "allocation.conviction_floor",
        "allocation.starter_tier", "allocation.leader_fallback", "exit.portfolio_ratchet",
        "rotation.flex_rearm", "rotation.daily_gate", "book.short", "exit.trailing",
        "exit.banking"}
for f in sorted(fams):
    WIN.burn(W44[0], W44[1], f, "seed-history")
print(f"burned {len(fams)} families on window {W44[0]}..{W44[1]}")
