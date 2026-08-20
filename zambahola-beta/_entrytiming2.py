"""H-023 study: can HOURLY candles improve the daily-candle entry beyond H-022?

Policies compared on the same signal days (daily gain >= +10%, base >= 0):
  A  all-in at the 00:00 UTC close                       (original baseline)
  B  50/50 with a -3% dip LIMIT touch, 12h deadline      (shipped H-022)
  C  50/50, tranche fills at the CLOSE of the first GREEN 1h candle after a
     -3% touch (bounce confirmation instead of knife-catching), 12h deadline
  D  100% delayed to the close of the first green 1h candle within 6h
  E  EARLY entry: buy at the close of the FIRST hour whose running gain (vs
     prev daily close) crosses +10% — hours before the daily close confirms.
     Includes the honest cost: days that cross intraday but FADE by the close
     (we'd be holding an unconfirmed coin).
All variants exit at the same +24h close — only entry timing differs.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "src")

import numpy as np
import pandas as pd

from zambahola_beta.data import fetch_klines
from zambahola_beta.universe import fetch_top_symbols

DIP = 0.03
WAIT_H = 12
HOLD_H = 24
GREEN_WIN_D = 6      # policy D: max hours to wait for a green candle
CROSS = 0.10         # policy E: intraday running-gain trigger

syms = fetch_top_symbols(n=30, min_quote_volume=20_000_000)
print(f"universe: {len(syms)} liquid symbols")

sig_rows, cross_rows = [], []
for s in syms:
    try:
        df = fetch_klines(s, "1h", 4800, drop_unclosed=True)
        if len(df) < 1000:
            continue
        df = df.set_index(pd.to_datetime(df["open_time"], utc=True))
        day = df["close"].resample("1D").last().dropna()
        prev = day.shift(1)
        gain = day.pct_change()
        base6 = day.pct_change(6).shift(1)
        for d, g in gain.items():
            pc = prev.get(d, np.nan)
            if not (np.isfinite(pc) and pc > 0 and (base6.get(d, np.nan) or -1) >= 0):
                continue
            t0 = d + pd.Timedelta(days=1)          # close moment of day d
            intra = df[(df.index >= d) & (df.index < t0)]
            fwd = df[df.index >= t0]
            if len(fwd) < HOLD_H + 1 or len(intra) < 20:
                continue
            exit_px = float(fwd.iloc[HOLD_H - 1]["close"])
            # ---- policy E universe: every day whose hourly closes CROSS +10%
            run = intra["close"] / pc - 1.0
            hit = run[run >= CROSS]
            if len(hit):
                e_px = float(intra.loc[hit.index[0], "close"])
                h_idx = int(intra.index.get_loc(hit.index[0]))
                cross_rows.append({
                    "sym": s, "day": str(d.date()), "confirmed": bool(g >= CROSS),
                    "hours_early": len(intra) - 1 - h_idx,
                    "ret_e_24h": exit_px / e_px - 1.0,
                    "ret_e_to_close": float(day[d]) / e_px - 1.0,
                })
            if not (g >= CROSS):
                continue
            # ---- signal day: policies A..D
            entry = float(day[d])
            w = fwd.iloc[:WAIT_H]
            lo12 = float(w["low"].min())
            mark12 = float(fwd.iloc[WAIT_H - 1]["close"])
            ret_a = exit_px / entry - 1.0
            # B: limit touch at -3%
            dip_px = entry * (1 - DIP)
            rest_b = dip_px if lo12 <= dip_px else mark12
            ret_b = 0.5 * ret_a + 0.5 * (exit_px / rest_b - 1.0)
            # C: after a -3% touch, fill on the first GREEN hourly close
            rest_c = mark12
            touched = w["low"] <= dip_px
            if touched.any():
                i0 = int(np.argmax(touched.values))
                for j in range(i0, WAIT_H):
                    bar = w.iloc[j]
                    if float(bar["close"]) > float(bar["open"]):
                        rest_c = float(bar["close"])
                        break
            ret_c = 0.5 * ret_a + 0.5 * (exit_px / rest_c - 1.0)
            # D: everything waits for the first green candle (max GREEN_WIN_D h)
            d_px = float(fwd.iloc[GREEN_WIN_D - 1]["close"])
            for j in range(GREEN_WIN_D):
                bar = fwd.iloc[j]
                if float(bar["close"]) > float(bar["open"]):
                    d_px = float(bar["close"])
                    break
            ret_d = exit_px / d_px - 1.0
            sig_rows.append({"sym": s, "day": str(d.date()),
                             "ret_a": ret_a, "ret_b": ret_b,
                             "ret_c": ret_c, "ret_d": ret_d})
    except Exception as exc:  # noqa: BLE001
        print(f"skip {s}: {exc}")

r = pd.DataFrame(sig_rows)
x = pd.DataFrame(cross_rows)
if r.empty:
    print("no signal days")
    sys.exit()
print(f"\nsignal days: {len(r)} | intraday +10% crossings: {len(x)} "
      f"(confirmed by close: {int(x['confirmed'].sum())}, faded: {int((~x['confirmed']).sum())})")

print(f"\nA all-in at close      : avg {r['ret_a'].mean()*100:+.2f}%  median {r['ret_a'].median()*100:+.2f}%")
for k, lbl in (("ret_b", "B limit -3% (shipped) "), ("ret_c", "C green after -3%     "),
               ("ret_d", "D all wait green (6h) ")):
    win = (r[k] > r["ret_a"]).mean() * 100
    imp = (r[k] - r["ret_a"]).mean() * 100
    print(f"{lbl}: avg {r[k].mean()*100:+.2f}%  better {win:.0f}%  improve {imp:+.2f} pp")

conf = x[x["confirmed"]]
fade = x[~x["confirmed"]]
print(f"\nE early @ +10% cross (confirmed days): avg 24h {conf['ret_e_24h'].mean()*100:+.2f}% "
      f"(vs A {r['ret_a'].mean()*100:+.2f}%)  hours early: median {conf['hours_early'].median():.0f}")
if len(fade):
    print(f"E faded days (cost)                  : {len(fade)} days · to-close {fade['ret_e_to_close'].mean()*100:+.2f}% "
          f"· held 24h {fade['ret_e_24h'].mean()*100:+.2f}%")
    pol_e = x["ret_e_24h"].mean()
    print(f"E policy incl. fades                 : avg {pol_e*100:+.2f}% over {len(x)} trades "
          f"(fade rate {len(fade)/len(x)*100:.0f}%)")
