import io
import json
import sys
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

led = json.load(io.open("data/ledger.json", encoding="utf-8"))
pos = led.get("positions") or {}
a = pos.get("ACEUSDT")
print("ACE pos:", a)

s = json.load(urllib.request.urlopen("http://127.0.0.1:8799/api/state", timeout=10))
rk = (s.get("signal") or {}).get("ranked") or []
ace = [r for r in rk if r["symbol"] == "ACEUSDT"]
if ace:
    print("ACE row:", {k: ace[0].get(k) for k in ("ret1d", "base_prior", "action", "score")})

e = pos.get("ETHFIUSDT")
if e and e.get("qty"):
    t = json.load(urllib.request.urlopen(
        "https://api.binance.com/api/v3/ticker/price?symbol=ETHFIUSDT", timeout=10))
    px = float(t["price"])
    avg = e["cost"] / e["qty"]
    peak_pct = (e["peak"] / avg - 1) * 100 if e.get("peak") else 0
    print(f"ETHFI: now {(px / avg - 1) * 100:+.1f}% from entry, peak {peak_pct:+.1f}%, floor exit line +2%")
