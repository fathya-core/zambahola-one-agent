"""Active fault hunt: guard liveness (peak updates), price truth, cash split, errors."""
import sys

sys.stdout.reconfigure(encoding="utf-8")

import io
import json
import time

import requests

# 1) app state
s = requests.get("http://127.0.0.1:8799/api/state", timeout=30).json()
led = s.get("ledger") or {}
pos = (led.get("open_positions") or {}).get("PUMPUSDT") or {}
print("== المركز في اللوحة:")
print("  PUMP qty/avg/price/value:", pos.get("qty"), pos.get("avg"), pos.get("price"), pos.get("value_usd"))
acct = s.get("account") or {}
print("== الحساب:", json.dumps({k: acct[k] for k in list(acct)[:8]}, ensure_ascii=False, default=str)[:400])
print("  auto_stale:", s.get("auto_stale"), "| updated:", s.get("updated"))

# 2) ledger on disk: is the PEAK moving? (fast-guard liveness fingerprint)
d = json.load(open("data/ledger.json", encoding="utf-8"))
lp = (d.get("positions") or {}).get("PUMPUSDT") or {}
print("== دفتر القرص: qty", lp.get("qty"), "cost", lp.get("cost"), "peak", lp.get("peak"), "t_entry", lp.get("t_entry"))

# 3) Binance truth: live price + 5m highs since entry (11:27 local = 08:27 UTC)
t0 = int(time.mktime(time.strptime("2026-08-19 08:27", "%Y-%m-%d %H:%M"))) * 1000  # naive; local tz offset checked below
tick = requests.get("https://api.binance.com/api/v3/ticker/price", params={"symbol": "PUMPUSDT"}, timeout=15).json()
print("== بينانس الآن:", tick.get("price"), "| اللوحة:", pos.get("price"))
kl = requests.get("https://api.binance.com/api/v3/klines",
                  params={"symbol": "PUMPUSDT", "interval": "5m", "limit": 48}, timeout=15).json()
his = [float(k[2]) for k in kl]
los = [float(k[3]) for k in kl]
print(f"  آخر 4 ساعات (5د): أعلى {max(his):.6f} · أدنى {min(los):.6f} · دخولنا 0.003001")

# 4) USDT split
bal = acct.get("balances") or {}
print("== أرصدة:", json.dumps(bal, ensure_ascii=False)[:300] if isinstance(bal, dict) else str(bal)[:300])

# 5) errors since entry
rows = [json.loads(line) for line in io.open("data/actions.jsonl", encoding="utf-8")]
errs = [r for r in rows if r.get("t", "") >= "2026-08-19 11:27"
        and any(w in r.get("msg", "") for w in ("خطأ", "فشل", "✗", "⚠"))]
print("== أخطاء منذ الدخول:", len(errs))
for r in errs[-5:]:
    print("  ", r.get("t", "")[11:], r.get("msg", "")[:120])
