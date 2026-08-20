"""H-023b: can filters make EARLY intraday entries (+10% cross) net-positive?

Sweeps CROSS threshold x persistence (1 vs 2 consecutive hourly closes above),
prices fades at their realistic exit (next rotation sells an unconfirmed coin
at ~the daily close), confirmed days at the +24h close. Also reports confirm
rate by crossing-hour bucket — late crossings have less time left to fade.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "src")

import numpy as np
import pandas as pd

from zambahola_beta.data import fetch_klines
from zambahola_beta.universe import fetch_top_symbols

HOLD_H = 24
CONFIRM = 0.10                       # a day "confirms" when its CLOSE gain >= this
GRID = [(0.10, 1), (0.10, 2), (0.12, 1), (0.12, 2), (0.15, 1), (0.15, 2)]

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
        prev = day.shift(1)
        gain = day.pct_change()
        base6 = day.pct_change(6).shift(1)
        for d, g in gain.items():
            pc = prev.get(d, np.nan)
            if not (np.isfinite(pc) and pc > 0 and (base6.get(d, np.nan) or -1) >= 0):
                continue
            t0 = d + pd.Timedelta(days=1)
            intra = df[(df.index >= d) & (df.index < t0)]
            fwd = df[df.index >= t0]
            if len(fwd) < HOLD_H + 1 or len(intra) < 20:
                continue
            exit24 = float(fwd.iloc[HOLD_H - 1]["close"])
            close_d = float(day[d])
            run = (intra["close"] / pc - 1.0).to_numpy()
            for cross, persist in GRID:
                ok = run >= cross
                if persist == 2:
                    ok = ok & np.roll(ok, 1)
                    ok[0] = False
                idx = int(np.argmax(ok)) if ok.any() else -1
                if idx < 0:
                    continue
                e_px = float(intra.iloc[idx]["close"])
                confirmed = g >= CONFIRM
                ret = (exit24 / e_px - 1.0) if confirmed else (close_d / e_px - 1.0)
                rows.append({"cross": cross, "persist": persist, "sym": s,
                             "hour": idx, "confirmed": confirmed, "ret": ret})
    except Exception as exc:  # noqa: BLE001
        print(f"skip {s}: {exc}")

x = pd.DataFrame(rows)
if x.empty:
    print("no crossings")
    sys.exit()

print("\ncross  persist |   n  fade%  EV/trade  conf-day ret  fade cost")
for cross, persist in GRID:
    c = x[(x["cross"] == cross) & (x["persist"] == persist)]
    if not len(c):
        continue
    fade = c[~c["confirmed"]]
    conf = c[c["confirmed"]]
    print(f"{cross*100:>4.0f}%     {persist}    | {len(c):>4}  {len(fade)/len(c)*100:>4.0f}%  "
          f"{c['ret'].mean()*100:>+7.2f}%  {conf['ret'].mean()*100:>+9.2f}%  "
          f"{fade['ret'].mean()*100 if len(fade) else 0:>+8.2f}%")

base = x[(x["cross"] == 0.10) & (x["persist"] == 1)]
print("\nconfirm rate by crossing hour (cross=10%, persist=1):")
for lo, hi in ((0, 6), (6, 12), (12, 18), (18, 24)):
    b = base[(base["hour"] >= lo) & (base["hour"] < hi)]
    if len(b):
        print(f"  h{lo:02d}-{hi:02d}: n={len(b):>3}  confirm {b['confirmed'].mean()*100:>3.0f}%  "
              f"EV {b['ret'].mean()*100:+.2f}%")
