"""Survivorship-bias check: rerun the live-config backtest with DEAD coins included.

Delisted symbols' daily klines remain on data.binance.vision archives. If the
strategy's stops/eligibility handled the LUNA/SRM/WAVES-class blowups, metrics
should hold ~steady vs the survivors-only basket; a collapse would mean our
backtest numbers lean on survivorship.
"""
import io
import sys
import zipfile

import pandas as pd
import requests

sys.stdout.reconfigure(encoding="utf-8")

from zambahola_beta.scan_backtest import backtest_scan
from zambahola_beta.universe import fetch_top_symbols, fetch_frames

DEAD = {
    "LUNAUSDT": ("2020-08", "2022-06"),   # Terra: -99.99% May 2022, then halted
    "SRMUSDT": ("2020-08", "2023-07"),    # Serum (FTX collateral), delisted 2023
    "WAVESUSDT": ("2019-06", "2023-07"),  # delisted 2023
    "ANCUSDT": ("2021-03", "2022-09"),    # Anchor (Terra), delisted 2022
    "MIRUSDT": ("2021-03", "2022-12"),    # Mirror (Terra), delisted
    "TORNUSDT": ("2021-06", "2022-07"),   # Tornado (OFAC), delisted
}

def months(a: str, b: str):
    cur = pd.Period(a, "M")
    end = pd.Period(b, "M")
    while cur <= end:
        yield str(cur)
        cur += 1

def fetch_dead(sym: str, a: str, b: str) -> pd.DataFrame | None:
    rows = []
    with requests.Session() as s:
        for m in months(a, b):
            url = f"https://data.binance.vision/data/spot/monthly/klines/{sym}/1d/{sym}-1d-{m}.zip"
            try:
                r = s.get(url, timeout=15)
                if r.status_code != 200:
                    continue
                with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                    with z.open(z.namelist()[0]) as f:
                        df = pd.read_csv(f, header=None, usecols=[0, 4],
                                         names=["open_time", "close"])
                rows.append(df)
            except Exception as e:
                print(f"  {sym} {m}: {e}", flush=True)
    if not rows:
        return None
    df = pd.concat(rows, ignore_index=True)
    ts = df["open_time"].astype("int64")
    ts = ts.where(ts < 10**14, ts // 1000)  # newer archives use microseconds
    df["open_time"] = pd.to_datetime(ts, unit="ms", utc=True)
    return df.sort_values("open_time").reset_index(drop=True)

# --- survivors basket (same as _chopab) ---
syms = fetch_top_symbols(n=120, min_quote_volume=5_000_000)
frames = fetch_frames(syms, interval="1d", total=1600)
frames = {s: df for s, df in frames.items() if len(df) >= 1550}
print(f"survivors with 4.4y history: {len(frames)}", flush=True)

# FTT still trades (survived delisting scare) but its -90% crash week is a great
# stress candle set — include it via the normal API.
extra = fetch_frames(["FTTUSDT"], interval="1d", total=1600)
if "FTTUSDT" in extra and len(extra["FTTUSDT"]) >= 400:
    frames_ftt = extra["FTTUSDT"]
else:
    frames_ftt = None

# spine = the longest survivor frame's dates (all survivors have the full window)
spine_sym = max(frames, key=lambda s: len(frames[s]))
spine = frames[spine_sym][["open_time"]].copy()
spine["open_time"] = pd.to_datetime(spine["open_time"], utc=True)

dead_frames: dict[str, pd.DataFrame] = {}
for sym, (a, b) in DEAD.items():
    df = fetch_dead(sym, a, b)
    if df is None or len(df) < 250:
        print(f"  {sym}: no usable archive data", flush=True)
        continue
    n_real = len(df)
    # left-join onto the common spine: NaN before listing (never eligible),
    # forward-filled flat after death (ret 0; the crash candles exist in the data,
    # so a held position takes the real hit and exits via the stop).
    m = spine.merge(df, on="open_time", how="left")
    m["close"] = m["close"].ffill()
    dead_frames[sym] = m
    lo = df["close"].astype(float)
    print(f"  {sym}: {n_real} real days | peak->end {(lo.iloc[-1]/lo.max()-1)*100:.1f}%", flush=True)

if frames_ftt is not None:
    m = spine.merge(frames_ftt[["open_time", "close"]].assign(
        open_time=lambda d: pd.to_datetime(d["open_time"], utc=True)), on="open_time", how="left")
    m["close"] = m["close"].ffill()
    dead_frames["FTTUSDT"] = m
    print(f"  FTTUSDT: {len(frames_ftt)} days (still listed, -90% crash included)", flush=True)

common = dict(
    top_n=5, cost_bps=20.0,
    dd_penalty=1.0, entry_max_dd=0.12,
    max_spike_1d=0.10, spike_base_max=0.0, min_score_frac=0.30,
    regime_breadth=0.4, stop_cooldown_days=14.0,
    chop_dampener=True, chop_er_window=30,
)

for label, fr in (("ناجون فقط", frames),
                  (f"ناجون + {len(dead_frames)} ميتة", {**frames, **dead_frames})):
    r = backtest_scan(fr, **common)
    if not r.get("ok"):
        print(label, "FAIL", r.get("error"), flush=True)
        continue
    warmup, days = 210, r["days"]
    split = warmup + int(days * 0.7)
    s_is = backtest_scan(fr, end_index=split, **common).get("sharpe", 0.0)
    s_oos = backtest_scan(fr, start_index=split, **common).get("sharpe", 0.0)
    print(f"{label:18s} عملات {r['coins']:2d} | عائد {r['total_return']*100:+7.1f}% | شارب {r['sharpe']:.2f} | "
          f"أقصى تراجع {r['max_drawdown']*100:.1f}% | IS {s_is:.2f} / OOS {s_oos:.2f}", flush=True)
