"""First NEW-LANGUAGE hypothesis: funding-rate crowding (positioning.funding).

Protocol (pre-registered BEFORE any data readout, per research/hypotheses.jsonl):
  P1  top-tercile positive funding  -> forward 3d return BELOW mid tercile (crowding penalty)
  P2  bottom-tercile funding        -> forward 3d return ABOVE mid tercile (squeeze fuel)
  P3  P1 penalty is LARGER when BTC 30d momentum < 0 (stress regimes unwind harder)

Windows: train 2023-01-01..2025-06-30 (exploration allowed),
         sealed holdout 2025-07-01..2026-08-15 (ONE readout, then burned).
PASS rule: >=2 of 3 predictions hold on holdout with train-consistent sign.

This vocabulary (who pays whom to hold leverage) is NOT derivable from any
combination of our existing daily-close words — that is what makes it phi_new.
"""
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")

from pathlib import Path

import numpy as np
import pandas as pd
import requests

from zambahola_beta.hypotheses import Hypothesis, Ledger, Windows
from zambahola_beta.universe import fetch_frames, fetch_top_symbols

LED = Ledger(Path("research/hypotheses.jsonl"))
WIN = Windows(Path("research/windows.json"))
TRAIN = ("2023-01-01", "2025-06-30")
HOLD = ("2025-07-01", "2026-08-15")

# ---- 1. pre-register (memory first, data second) ----
hyp = Hypothesis(
    "H-018", "ازدحام التمويل (لغة جديدة: تموضع)", "positioning.funding.crowding",
    causal_claim=("extreme positive funding = crowded paying longs; crowded leverage "
                  "unwinds violently, degrading forward returns; extreme negative funding "
                  "fuels squeezes. Mechanism is positioning, invisible to price-only words."),
    regime_scope="all; P3 predicts amplification when BTC mom30<0",
    decision_data="funding rates up to t (public fapi), daily closes up to t",
    falsify_when=("holdout: <2 of 3 pre-declared predictions hold with train-consistent "
                  "sign -> concept dead, family window burned"),
    params={"buckets": "within-symbol train terciles", "fwd_days": 3},
    criteria={"predictions": ["P1 crowding penalty", "P2 squeeze fuel", "P3 stress amplification"],
              "pass_rule": ">=2/3 hold on sealed holdout, sign-consistent with train"})
r = LED.register(hyp)
print("register:", r, flush=True)
if not r.get("ok"):
    sys.exit(1)
if WIN.is_burned(*HOLD, "positioning.funding"):
    print("holdout burned — abort")
    sys.exit(1)

# ---- 2. fetch vocabulary: funding history (public, no key) ----
S = requests.Session()
start_ms = int(pd.Timestamp("2022-12-01", tz="UTC").timestamp() * 1000)


def funding(sym: str) -> pd.Series | None:
    rows, t0 = [], start_ms
    for _ in range(12):
        try:
            rr = S.get("https://fapi.binance.com/fapi/v1/fundingRate",
                       params={"symbol": sym, "startTime": t0, "limit": 1000}, timeout=15)
            if rr.status_code != 200:
                return None
            batch = rr.json()
        except Exception:
            return None
        if not batch:
            break
        rows += batch
        t0 = batch[-1]["fundingTime"] + 1
        if len(batch) < 1000:
            break
        time.sleep(0.12)
    if len(rows) < 500:
        return None
    df = pd.DataFrame(rows)
    df["d"] = pd.to_datetime(df["fundingTime"], unit="ms", utc=True).dt.floor("D")
    return df.groupby("d")["fundingRate"].apply(lambda x: x.astype(float).mean())


syms = fetch_top_symbols(n=60, min_quote_volume=5_000_000)
print(f"basket {len(syms)}; fetching funding…", flush=True)
fund = {}
for s in syms:
    f = funding(s)
    if f is not None:
        fund[s] = f
print(f"funding available for {len(fund)} symbols", flush=True)

frames = fetch_frames(list(fund), interval="1d", total=1600)

# ---- 3. panel: daily funding + forward 3d spot return ----
recs = []
btc = frames.get("BTCUSDT")
btc_ts = pd.to_datetime(btc["open_time"], utc=True).dt.floor("D")
btc_close = pd.Series(btc["close"].to_numpy(dtype=float), index=btc_ts)
btc_mom30 = btc_close.pct_change(30)

for s, df in frames.items():
    ts = pd.to_datetime(df["open_time"], utc=True).dt.floor("D")
    close = pd.Series(df["close"].to_numpy(dtype=float), index=ts)
    fwd3 = close.shift(-3) / close - 1.0
    f = fund[s]
    common = fwd3.index.intersection(f.index)
    for d in common:
        recs.append((s, d, f.loc[d], fwd3.loc[d], btc_mom30.get(d, np.nan)))

P = pd.DataFrame(recs, columns=["sym", "d", "fr", "fwd3", "btcmom"]).dropna()
P["train"] = (P["d"] >= pd.Timestamp(TRAIN[0], tz="UTC")) & (P["d"] <= pd.Timestamp(TRAIN[1], tz="UTC"))
P["hold"] = (P["d"] >= pd.Timestamp(HOLD[0], tz="UTC")) & (P["d"] <= pd.Timestamp(HOLD[1], tz="UTC"))
print(f"panel: {len(P)} obs | train {P.train.sum()} | holdout {P.hold.sum()}", flush=True)

# within-symbol terciles from TRAIN quantiles only (no holdout leakage)
qs = P[P.train].groupby("sym")["fr"].quantile([1 / 3, 2 / 3]).unstack()
P = P[P.sym.isin(qs.index)]
q1 = P.sym.map(qs[1 / 3])
q2 = P.sym.map(qs[2 / 3])
P["bucket"] = np.where(P.fr <= q1, "lo", np.where(P.fr >= q2, "hi", "mid"))


def stats(mask, label):
    g = P[mask].groupby("bucket")["fwd3"]
    m, n = g.mean() * 100, g.size()
    sem = g.std() * 100 / np.sqrt(n)
    p1 = m.get("hi", np.nan) - m.get("mid", np.nan)      # want NEGATIVE
    p2 = m.get("lo", np.nan) - m.get("mid", np.nan)      # want POSITIVE
    stress = P[mask & (P.btcmom < 0)]
    calm = P[mask & (P.btcmom >= 0)]
    pen_s = stress[stress.bucket == "hi"].fwd3.mean() - stress[stress.bucket == "mid"].fwd3.mean()
    pen_c = calm[calm.bucket == "hi"].fwd3.mean() - calm[calm.bucket == "mid"].fwd3.mean()
    p3 = (pen_s - pen_c) * 100                            # want NEGATIVE (worse in stress)
    print(f"\n[{label}] fwd3d% by funding bucket (± sem):")
    for b in ("lo", "mid", "hi"):
        if b in m:
            print(f"  {b:3s}: {m[b]:+7.3f} ±{sem[b]:.3f}  (n={n[b]})")
    print(f"  P1 crowding penalty (hi−mid): {p1:+.3f}")
    print(f"  P2 squeeze fuel     (lo−mid): {p2:+.3f}")
    print(f"  P3 stress amplification     : {p3:+.3f} (stress {pen_s*100:+.3f} vs calm {pen_c*100:+.3f})")
    return p1, p2, p3


tr = stats(P.train, "TRAIN 23-01..25-06")
structure = (tr[0] < 0 and abs(tr[0]) > 0.05) or (tr[1] > 0.05)
print(f"\ntrain structure worth judging? {structure}", flush=True)

if structure:
    ho = stats(P.hold, "SEALED HOLDOUT 25-07..26-08  (single readout)")
    hits = int(np.sign(ho[0]) == np.sign(tr[0]) and ho[0] < 0) \
         + int(np.sign(ho[1]) == np.sign(tr[1]) and ho[1] > 0) \
         + int(np.sign(ho[2]) == np.sign(tr[2]) and ho[2] < 0)
    verdict = "PASS" if hits >= 2 else "FAIL"
    print(f"\npredictions held on holdout: {hits}/3  ->  {verdict}")
    LED.update("H-018", status="SHIPPED-CANDIDATE" if verdict == "PASS" else "REJECTED",
               result={"verdict": verdict, "hits": f"{hits}/3",
                       "train": {"P1": round(tr[0], 3), "P2": round(tr[1], 3), "P3": round(tr[2], 3)},
                       "holdout": {"P1": round(ho[0], 3), "P2": round(ho[1], 3), "P3": round(ho[2], 3)},
                       "panel_obs": int(len(P)), "symbols": int(P.sym.nunique())},
               windows_used=[f"{TRAIN[0]}..{TRAIN[1]} (train)", f"{HOLD[0]}..{HOLD[1]} (judged)"])
    WIN.burn(HOLD[0], HOLD[1], "positioning.funding", "H-018")
else:
    print("\nno train structure -> concept dead on arrival; holdout stays sealed for a better variant")
    LED.update("H-018", status="REJECTED",
               result={"verdict": "FAIL-TRAIN", "train": {"P1": round(tr[0], 3),
                       "P2": round(tr[1], 3), "P3": round(tr[2], 3)},
                       "note": "no exploitable structure in train; holdout NOT consumed"})
