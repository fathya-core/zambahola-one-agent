"""Scientific hypothesis ledger + sealed-window judge.

This is the first brick of the research architecture:

    memory -> causal hypothesis -> critics/simulation -> freeze+hash -> PASS/FAIL judge

Design rules (the whole point — they bind the RESEARCHER, not just the code):

1. A hypothesis is CAUSAL, not a parameter tweak: it must state a mechanism,
   the regime it should work in, the data available at decision time, and the
   condition that FALSIFIES it — all BEFORE any evidence window is opened.
2. The ledger refuses duplicates by MECHANISM and by BEHAVIOR (fingerprint =
   return-path correlation vs the baseline), so the same idea cannot come back
   wearing different parameters or a new name.
3. Evidence windows are single-use per mechanism family: once a window judged
   a family, it is BURNED for that family — the next judgment needs genuinely
   new future data. Full window analysis is allowed only AFTER retirement.
4. The judge sees pre-registered criteria only, and answers PASS/FAIL.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

# mechanism taxonomy: family = first two levels ("exposure.regime", "entry.filter"...)
_FAMILY_LEVELS = 2
_FINGERPRINT_DUP_CORR = 0.97


def _family(mechanism_class: str) -> str:
    return ".".join(mechanism_class.split(".")[:_FAMILY_LEVELS])


def params_hash(params: dict) -> str:
    return hashlib.sha1(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()[:12]


@dataclass
class Hypothesis:
    id: str
    name_ar: str
    mechanism_class: str          # e.g. "exposure.regime.trendiness_er"
    causal_claim: str             # WHY should it work
    regime_scope: str             # WHERE should it work / bind
    decision_data: str            # what is knowable at decision time
    falsify_when: str             # pre-registered kill condition
    params: dict = field(default_factory=dict)
    criteria: dict = field(default_factory=dict)   # pre-registered PASS bar
    status: str = "REGISTERED"    # REGISTERED | SHIPPED | REJECTED | KNOWLEDGE
    result: dict = field(default_factory=dict)
    fingerprint: dict = field(default_factory=dict)
    windows_used: list = field(default_factory=list)
    t: str = ""

    def to_json(self) -> dict:
        d = dict(self.__dict__)
        d["params_hash"] = params_hash(self.params)
        return d


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.entries: list[dict] = []
        if self.path.exists():
            for line in self.path.read_text("utf-8").splitlines():
                if line.strip():
                    self.entries.append(json.loads(line))

    # ---------- memory / dedup ----------
    def find_duplicate(self, hyp: Hypothesis) -> dict | None:
        """Same mechanism family + (same params hash OR near-identical behavior)
        -> this is the SAME idea coming back with new clothes."""
        fam = _family(hyp.mechanism_class)
        ph = params_hash(hyp.params)
        for e in self.entries:
            if _family(e.get("mechanism_class", "")) != fam:
                continue
            if e.get("params_hash") == ph:
                return e
            c_new = hyp.fingerprint.get("ret_corr_vs_base")
            c_old = (e.get("fingerprint") or {}).get("ret_corr_vs_base")
            if (c_new is not None and c_old is not None
                    and c_new >= _FINGERPRINT_DUP_CORR and c_old >= _FINGERPRINT_DUP_CORR):
                return e
        return None

    def register(self, hyp: Hypothesis, *, force: bool = False) -> dict:
        """Refuses causal-claim-free and duplicate hypotheses (unless force)."""
        for fld in ("causal_claim", "falsify_when", "regime_scope", "decision_data"):
            if not getattr(hyp, fld, "").strip():
                return {"ok": False, "error": f"hypothesis rejected: empty {fld} "
                                              "(a tweak without a mechanism is not a hypothesis)"}
        dup = self.find_duplicate(hyp)
        if dup and not force:
            return {"ok": False, "error": "duplicate of prior hypothesis", "prior": dup["id"],
                    "prior_status": dup.get("status"), "prior_result": dup.get("result")}
        hyp.t = hyp.t or time.strftime("%Y-%m-%d %H:%M:%S")
        row = hyp.to_json()
        self.entries.append(row)
        self._append(row)
        return {"ok": True, "id": hyp.id}

    def _append(self, row: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def update(self, hyp_id: str, **fields) -> None:
        for e in self.entries:
            if e["id"] == hyp_id:
                e.update(fields)
        self.path.write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in self.entries) + "\n", "utf-8")


class Windows:
    """Evidence-window registry: a window judges a mechanism family AT MOST once."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: dict = {"windows": []}
        if self.path.exists():
            self.data = json.loads(self.path.read_text("utf-8"))

    def burn(self, start: str, end: str, family: str, hyp_id: str) -> None:
        self.data["windows"].append({"start": start, "end": end, "family": family,
                                     "hyp": hyp_id, "t": time.strftime("%Y-%m-%d %H:%M:%S")})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")

    def is_burned(self, start: str, end: str, family: str) -> bool:
        """Overlapping window already used to judge this family -> burned."""
        s1, e1 = pd.Timestamp(start), pd.Timestamp(end)
        for w in self.data["windows"]:
            if w["family"] != family:
                continue
            s0, e0 = pd.Timestamp(w["start"]), pd.Timestamp(w["end"])
            overlap = (min(e0, e1) - max(s0, s1)).days
            span = max((e1 - s1).days, 1)
            if overlap > 0.25 * span:  # >25% overlap with a judged window = not new evidence
                return True
        return False


def _slice_frames(frames: dict, start: str, end: str) -> dict:
    out = {}
    s, e = pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC")
    for k, df in frames.items():
        ts = pd.to_datetime(df["open_time"], utc=True)
        sub = df[(ts >= s) & (ts <= e)].reset_index(drop=True)
        if len(sub) >= 50:
            out[k] = sub
    return out


def judge(frames: dict, hyp: Hypothesis, base_params: dict, ledger: Ledger,
          windows: Windows, *, window_start: str, window_end: str,
          backtest_fn=None) -> dict:
    """Sealed-window judgment. Returns ONLY the verdict + pre-registered metrics.

    - refuses a window already burned for this mechanism family
    - runs baseline vs variant on the SAME sliced window
    - evaluates the hypothesis's PRE-REGISTERED criteria; no exploratory readout
    """
    if backtest_fn is None:
        from .scan_backtest import backtest_scan
        backtest_fn = backtest_scan
    fam = _family(hyp.mechanism_class)
    if windows.is_burned(window_start, window_end, fam):
        return {"ok": False, "error": f"window burned for family {fam} — needs new future data"}
    if not hyp.criteria:
        return {"ok": False, "error": "no pre-registered criteria — judgment refused"}

    sliced = _slice_frames(frames, window_start, window_end)
    base = backtest_fn(sliced, **base_params)
    vari = backtest_fn(sliced, **{**base_params, **hyp.params})
    if not (base.get("ok") and vari.get("ok")):
        return {"ok": False, "error": "backtest failed on judgment window"}

    # behavioral fingerprint from the two equity paths (downsampled is fine here)
    eb = np.asarray(base.get("equity_curve", []), dtype=float)
    ev = np.asarray(vari.get("equity_curve", []), dtype=float)
    corr = None
    if len(eb) == len(ev) and len(eb) > 10:
        rb, rv = np.diff(np.log(eb)), np.diff(np.log(ev))
        if rb.std() > 0 and rv.std() > 0:
            corr = float(np.corrcoef(rb, rv)[0, 1])

    checks = {}
    crit = hyp.criteria
    if "min_sharpe_delta" in crit:
        checks["sharpe_delta"] = (round(vari["sharpe"] - base["sharpe"], 3),
                                  vari["sharpe"] - base["sharpe"] >= crit["min_sharpe_delta"])
    if "max_mdd_worsening" in crit:
        worsening = base["max_drawdown"] - vari["max_drawdown"]  # positive = variant worse
        checks["mdd_worsening"] = (round(worsening, 4), worsening <= crit["max_mdd_worsening"])
    if "min_return_delta" in crit:
        checks["return_delta"] = (round(vari["total_return"] - base["total_return"], 4),
                                  vari["total_return"] - base["total_return"] >= crit["min_return_delta"])
    verdict = "PASS" if checks and all(ok for _, ok in checks.values()) else "FAIL"

    windows.burn(window_start, window_end, fam, hyp.id)
    ledger.update(hyp.id,
                  result={"verdict": verdict, "checks": {k: v[0] for k, v in checks.items()},
                          "window": [window_start, window_end]},
                  fingerprint={**hyp.fingerprint, "ret_corr_vs_base": corr},
                  windows_used=hyp.windows_used + [f"{window_start}..{window_end}"],
                  status="SHIPPED-CANDIDATE" if verdict == "PASS" else "REJECTED")
    return {"ok": True, "verdict": verdict, "checks": checks, "ret_corr_vs_base": corr}
