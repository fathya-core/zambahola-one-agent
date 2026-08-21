"""Demo: the ledger must refuse a rejected idea coming back with new clothes."""
import sys

sys.stdout.reconfigure(encoding="utf-8")

from pathlib import Path

from zambahola_beta.hypotheses import Hypothesis, Ledger, Windows

led = Ledger(Path("research/hypotheses.jsonl"))
win = Windows(Path("research/windows.json"))

# "adaptive trail ratchet" = progressive trailing (H-006) renamed, same family+params
zombie = Hypothesis("H-018", "وقف لولبي تكيفي", "exit.trailing.adaptive_ratchet",
                    causal_claim="tighten the stop as unrealized gain grows",
                    regime_scope="in profit", decision_data="position peak",
                    falsify_when="returns drop", params={"trail": "progressive"})
r = led.register(zombie)
print("register zombie:", r)

# even with force-different params, its family window is burned -> no cheap re-judgment
print("window burned for exit.trailing on 22-26?",
      win.is_burned("2023-01-01", "2026-06-01", "exit.trailing"))
print("fresh future available?",
      not win.is_burned("2026-08-18", "2026-12-31", "exit.trailing"))
