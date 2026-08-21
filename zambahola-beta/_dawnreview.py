"""Dawn rotation review: log since candle, book, and why-not report."""
import sys

sys.stdout.reconfigure(encoding="utf-8")

import io
import json

import requests

rows = [json.loads(line) for line in io.open("data/actions.jsonl", encoding="utf-8")]
recent = [r for r in rows if r.get("t", "") >= "2026-08-19 03:10"]
for r in recent:
    print(r.get("t", "")[11:], "|", r.get("msg", "")[:140])
print("---")
s = requests.get("http://127.0.0.1:8799/api/state", timeout=15).json()
led = s.get("ledger") or {}
for k, v in (led.get("open_positions") or {}).items():
    print(k, "قيمة", v.get("value_usd"), "دخول", v.get("avg"),
          "حالي", v.get("price"), "ربح", v.get("upnl_pct"), "%")
print("نقد%:", round((s.get("cash_weight") or 0) * 100),
      "| نظام:", s.get("regime"), "| شمعة التدوير:", s.get("last_rebalance_candle"))
print("صافي:", led.get("strategy_pnl"), "$ | محقق:", led.get("realized_pnl"), "$")
print("--- لماذا لا (أول 8):")
for x in (s.get("rejections") or [])[:8]:
    print(f" {x['symbol']:13s} {x['score']:5.2f}  {x['why']}")
