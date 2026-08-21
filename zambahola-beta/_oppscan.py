"""Focused opportunity hunt: the bot's own eyes + top gainers cross-check."""
import sys

sys.stdout.reconfigure(encoding="utf-8")

import requests

requests.post("http://127.0.0.1:8799/api/check", json={}, timeout=180)
s = requests.get("http://127.0.0.1:8799/api/state", timeout=30).json()
print("== لماذا لا يشتريها؟ (تقرير حي)")
for x in (s.get("rejections") or [])[:10]:
    print(f"{x['symbol']:14s} {x['score']:6.2f}  {x['why']}")
ranked = s.get("ranked") or []
print(f"== عيون البوت ({s.get('updated')}) regime={s.get('regime')} scanned={s.get('scanned')}")
for x in ranked:
    print(f"{x.get('symbol', '?'):14s} score={x.get('score', 0):6.2f} cons={x.get('consensus', 0):.2f} "
          f"mom30={100 * x.get('mom30', 0):+6.1f}%")
if ranked:
    keys = sorted(ranked[0].keys())
    print("fields:", keys)

tick = requests.get("https://api.binance.com/api/v3/ticker/24hr", timeout=15).json()
rows = []
for t in tick:
    sym = t.get("symbol", "")
    if not sym.endswith("USDT"):
        continue
    try:
        chg = float(t["priceChangePercent"])
        qv = float(t["quoteVolume"])
    except (KeyError, ValueError):
        continue
    if qv >= 5_000_000:
        rows.append((sym, chg, qv))
rows.sort(key=lambda x: x[1], reverse=True)
in_scan = {x.get("symbol") for x in ranked}
print("\n== أعلى 15 رابح 24س (سيولة >= 5M$):")
for sym, chg, qv in rows[:15]:
    mark = "مرشح عند البوت" if sym in in_scan else "خارج قائمته"
    print(f"{sym:16s} {chg:+7.2f}%  vol=${qv / 1e6:7.1f}M  [{mark}]")
