"""H-022 study: after a BIG signal day (daily gain >= +10% on non-negative base),
does the next 12-24h reliably offer a better fill than the 00:00 UTC close?

Compares: A) all-in at daily close   B) half at close + half at a -2% dip limit
(filled if next-12h low touches it, else the rest fills at the 12h mark price).
Measured on real 1h bars across the liquid universe. Output drives whether we
ship staged entries in the executor.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "src")

import numpy as np
import pandas as pd

from zambahola_beta.data import fetch_klines
from zambahola_beta.universe import fetch_top_symbols

DIPS = [0.01, 0.02, 0.03, 0.04]   # candidate limit depths below the close
WAIT_H = 12         # how long the dip order rests
HOLD_H = 24         # evaluation horizon from entry

syms = fetch_top_symbols(n=30, min_quote_volume=20_000_000)
print(f"universe: {len(syms)} liquid symbols")

rows = []
for s in syms:
    try:
        df = fetch_klines(s, "1h", 4800, drop_unclosed=True)
        if len(df) < 1000:
            continue
        df = df.set_index(pd.to_datetime(df["open_time"], utc=True))
        day = df["close"].resample("1D").last().dropna()
        gain = day.pct_change()
        base6 = day.pct_change(6).shift(1)  # prior 6d return, as in the pump filter
        for d, g in gain.items():
            if not (g >= 0.10 and (base6.get(d, np.nan) or 0) >= 0):
                continue
            t0 = d + pd.Timedelta(days=1)  # 00:00 UTC close moment of day d
            fwd = df[df.index >= t0]
            if len(fwd) < HOLD_H + 1:
                continue
            entry = day[d]
            w = fwd.iloc[:WAIT_H]
            lo12 = float(w["low"].min())
            exit_px = float(fwd.iloc[HOLD_H - 1]["close"])
            mark12 = float(fwd.iloc[WAIT_H - 1]["close"])
            row = {"sym": s, "day": str(d.date()), "gain": g,
                   "max_dip12": lo12 / entry - 1.0,
                   "ret_all_in": exit_px / entry - 1.0}
            for dip in DIPS:
                dip_px = entry * (1 - dip)
                rest_px = dip_px if lo12 <= dip_px else mark12
                row[f"ret_d{int(dip*100)}"] = 0.5 * (exit_px / entry - 1.0) + 0.5 * (exit_px / rest_px - 1.0)
                row[f"fill_d{int(dip*100)}"] = lo12 <= dip_px
            rows.append(row)
    except Exception as exc:  # noqa: BLE001
        print(f"skip {s}: {exc}")

r = pd.DataFrame(rows)
if r.empty:
    print("no signal days found")
    sys.exit()
print(f"\nsignal days (gain>=+10%, base>=0): {len(r)} across {r['sym'].nunique()} coins")
print(f"median max dip in next {WAIT_H}h : {r['max_dip12'].median()*100:+.2f}%")
print(f"\nALL-IN at close: avg {r['ret_all_in'].mean()*100:+.2f}%  median {r['ret_all_in'].median()*100:+.2f}%")
for dip in DIPS:
    c = f"ret_d{int(dip*100)}"
    f = f"fill_d{int(dip*100)}"
    win = (r[c] > r["ret_all_in"]).mean() * 100
    imp = (r[c] - r["ret_all_in"]).mean() * 100
    print(f"STAGED dip {dip*100:.0f}%: avg {r[c].mean()*100:+.2f}%  fill {r[f].mean()*100:.0f}%  "
          f"better {win:.0f}%  improve {imp:+.2f} pp")
