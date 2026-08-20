"""H-023c stability check: is the LATE-WINDOW early entry (cross +10% at hour
>= 12 UTC) positive in BOTH halves of the sample, or a slicing artifact?
Fades priced at the daily close (next rotation sells unconfirmed coins)."""
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "src")

import numpy as np
import pandas as pd

from zambahola_beta.data import fetch_klines
from zambahola_beta.universe import fetch_top_symbols

HOLD_H = 24
CROSS = 0.10
H_MIN = 12

syms = fetch_top_symbols(n=30, min_quote_volume=20_000_000)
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
            run = (intra["close"] / pc - 1.0).to_numpy()
            ok = run >= CROSS
            idx = int(np.argmax(ok)) if ok.any() else -1
            if idx < 0 or idx < H_MIN:
                continue
            e_px = float(intra.iloc[idx]["close"])
            confirmed = g >= CROSS
            ret = (float(fwd.iloc[HOLD_H - 1]["close"]) / e_px - 1.0) if confirmed \
                else (float(day[d]) / e_px - 1.0)
            rows.append({"day": d, "sym": s, "confirmed": confirmed, "ret": ret,
                         "hour": idx})
    except Exception as exc:  # noqa: BLE001
        print(f"skip {s}: {exc}")

x = pd.DataFrame(rows).sort_values("day")
if x.empty:
    print("no late crossings")
    sys.exit()
mid = x["day"].iloc[len(x) // 2]
for name, part in (("first half", x[x["day"] < mid]), ("second half", x[x["day"] >= mid]),
                   ("ALL", x)):
    if not len(part):
        continue
    f = part[~part["confirmed"]]
    print(f"{name:>11}: n={len(part):>3}  confirm {part['confirmed'].mean()*100:>3.0f}%  "
          f"EV {part['ret'].mean()*100:+.2f}%  (fade cost {f['ret'].mean()*100 if len(f) else 0:+.2f}%)")
print(f"\nspan: {x['day'].min().date()} → {x['day'].max().date()}  ·  median cross hour: {x['hour'].median():.0f}")
