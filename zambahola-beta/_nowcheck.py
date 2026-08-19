"""Right-now check: bans + expiries, flex state, fresh scan eyes."""
import sys

sys.stdout.reconfigure(encoding="utf-8")

import json
import time

import requests

requests.post("http://127.0.0.1:8799/api/check", json={}, timeout=180)
s = requests.get("http://127.0.0.1:8799/api/state", timeout=30).json()
now = time.time()
print("== الحظورات:")
for sym, until in (s.get("sell_ban_until") or {}).items():
    left = (until - now) / 3600
    if left > 0:
        print(f"  {sym:12s} يفك بعد {left:.1f} ساعة")
print("شمعة التدوير:", s.get("last_rebalance_candle"),
      "| شمعة الإشارة الحالية:", (s.get("signal") or {}).get("candle") or s.get("candle"))
print("نقد%:", round((s.get("cash_weight") or 0) * 100), "| نظام:", s.get("regime"))
print("== أهلية الآن (ranked):")
for x in (s.get("ranked") or [])[:8]:
    print(f"  {x.get('symbol','?'):13s} score={x.get('score',0):5.2f} action={x.get('action')} "
          f"وزن={round((x.get('target_weight') or 0)*100)}%")
print("== لماذا لا (أول 8):")
for x in (s.get("rejections") or [])[:8]:
    print(f"  {x['symbol']:13s} {x['score']:5.2f}  {x['why']}")
