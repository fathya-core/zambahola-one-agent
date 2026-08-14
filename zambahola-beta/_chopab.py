"""A/B: chop dampener (BTC efficiency ratio) on the long basket, live-parity params."""
import sys

sys.stdout.reconfigure(encoding="utf-8")

from zambahola_beta.scan_backtest import backtest_scan
from zambahola_beta.universe import fetch_top_symbols, fetch_frames

syms = fetch_top_symbols(n=120, min_quote_volume=5_000_000)
print(f"basket: {len(syms)} coins", flush=True)
frames = fetch_frames(syms, interval="1d", total=1600)
# align_closes intersects dates: one young coin would clip the whole window,
# so keep only established coins with the full 4.4y history.
frames = {s: df for s, df in frames.items() if len(df) >= 1550}
print(f"with >=1550d history: {len(frames)}", flush=True)

common = dict(
    top_n=5, cost_bps=20.0,
    dd_penalty=1.0, entry_max_dd=0.12,
    max_spike_1d=0.10, spike_base_max=0.0, min_score_frac=0.30,
    regime_breadth=0.4, stop_cooldown_days=14.0,
)

def wfe(extra: dict) -> tuple[dict, float, float]:
    full = backtest_scan(frames, **common, **extra)
    if not full.get("ok"):
        return full, 0.0, 0.0
    warmup, days = 210, full["days"]
    split = warmup + int(days * 0.7)
    is_r = backtest_scan(frames, end_index=split, **common, **extra)
    oos_r = backtest_scan(frames, start_index=split, **common, **extra)
    return full, is_r.get("sharpe", 0.0), oos_r.get("sharpe", 0.0)

base = {"chop_dampener": True, "chop_er_window": 30}  # live config now
variants = [
    ("أساس (مخمد ER30 فقط)", dict(base)),
    ("+ زخم أسبوع mom7>0", dict(base, mom7_confirm=True)),
    ("+ خط 20 أسبوع SMA140", dict(base, weekly_sma=140)),
    ("+ خط 14 أسبوع SMA98", dict(base, weekly_sma=98)),
    ("+ الاثنين معاً", dict(base, mom7_confirm=True, weekly_sma=140)),
]

for label, extra in variants:
    r, s_is, s_oos = wfe(extra)
    if not r.get("ok"):
        print(label, "FAIL", r.get("error"))
        continue
    w = (s_oos / s_is) if s_is > 0 else 0.0
    # recent-chop window: the kind of market that bled live (last ~120 days)
    rec = backtest_scan(frames, start_index=max(210, r["days"] + 210 - 120), **common, **extra)
    rr = rec.get("total_return", 0.0) * 100 if rec.get("ok") else float("nan")
    print(f"{label:22s} عائد {r['total_return']*100:+7.1f}% | شارب {r['sharpe']:.2f} | "
          f"أقصى تراجع {r['max_drawdown']*100:.1f}% | تعرض {r['avg_gross']*100:.0f}% | "
          f"IS {s_is:.2f} / OOS {s_oos:.2f} (WFE {w:.2f}) | آخر120ي {rr:+.1f}%", flush=True)
