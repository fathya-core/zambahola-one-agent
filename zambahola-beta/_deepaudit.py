"""Full-focus deep audit: config flags, ledger internal consistency, equity
history vs reality, port-TP arming state, guard cadence fingerprints."""
import sys

sys.stdout.reconfigure(encoding="utf-8")

import io
import json
import os
import time

import requests

s = requests.get("http://127.0.0.1:8799/api/state", timeout=30).json()

print("== أعلام التشغيل:")
for k in ("live", "margin", "mode", "interval", "top_n", "max_total", "max_weight",
          "max_total_usd", "hard_stop_pct", "profit_floor_arm", "profit_floor_lock",
          "min_hold_hours", "breaker_pct"):
    print(f"  {k} = {s.get(k)}")
print("  pnl_peak_usd =", s.get("pnl_peak_usd"), "| port_tp_arm_eff =", s.get("port_tp_arm_eff"))
print("  halted =", s.get("halted"), "| auto_stale =", s.get("auto_stale"))

led = s.get("ledger") or {}
print("== الدفتر:")
print("  strategy_pnl =", led.get("strategy_pnl"), "| realized =", led.get("realized_pnl"),
      "| wins/losses =", led.get("wins"), "/", led.get("losses"))
acct = s.get("account") or {}
eq = acct.get("equity_usd")
print("== الحقوق الفعلية:", eq)

# equity history sanity: last points vs live equity
hist = json.load(open("data/equity_history.json", encoding="utf-8"))
pts = hist if isinstance(hist, list) else hist.get("points", [])
tail = pts[-5:]
print("== آخر نقاط منحنى الحقوق:")
for p in tail:
    print("  ", p.get("t", "?"), "$", p.get("eq"))
if tail and eq:
    drift = abs(float(tail[-1]["eq"]) - float(eq))
    print(f"  انحراف آخر نقطة عن الحقوق الحية: ${drift:.2f} {'⚠️' if drift > 25 else '✓'}")

# ledger.json internal consistency
d = json.load(open("data/ledger.json", encoding="utf-8"))
print("== تناسق الدفتر الداخلي:")
for sym, p in (d.get("positions") or {}).items():
    q, c, pk = p.get("qty", 0), p.get("cost", 0), p.get("peak", 0)
    if q <= 1e-9:
        continue
    avg = c / q if q else 0
    print(f"  {sym}: qty={q:.2f} cost=${c:.2f} avg={avg:.6f} peak={pk:.6f} "
          f"peak_gain={(pk / avg - 1) * 100 if avg else 0:+.2f}%")

# wallet vs ledger cross-check
bal = acct.get("balances") or {}
for sym, p in (d.get("positions") or {}).items():
    if p.get("qty", 0) > 1e-9:
        base = sym[:-4]
        wq = float(bal.get(base, 0))
        lq = float(p["qty"])
        diff_pct = (lq - wq) / wq * 100 if wq else float("inf")
        print(f"  {sym}: دفتر {lq:.2f} vs محفظة {wq:.2f} (فرق {diff_pct:+.3f}%) "
              f"{'⚠️' if abs(diff_pct) > 1 else '✓'}")

# guard cadence fingerprint: ledger.json mtime should tick every ~5 min
m1 = os.path.getmtime("data/ledger.json")
print(f"== آخر حفظ للدفتر: قبل {time.time() - m1:.0f} ثانية")
print("...أنتظر 400 ثانية لقياس نبض الحارس...", flush=True)
time.sleep(400)
m2 = os.path.getmtime("data/ledger.json")
if m2 > m1:
    print(f"✓ الحارس نبض: الدفتر حُفظ مجدداً قبل {time.time() - m2:.0f} ثانية")
else:
    print("⚠️ لا نبض للحارس خلال 400 ثانية — الجدولة معطلة؟!")

# errors in the last hour
rows = [json.loads(line) for line in io.open("data/actions.jsonl", encoding="utf-8")]
cut = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - 3600))
errs = [r for r in rows if r.get("t", "") >= cut
        and any(w in r.get("msg", "") for w in ("خطأ", "فشل", "✗"))]
print("== أخطاء آخر ساعة:", len(errs), *[r["msg"][:80] for r in errs[-3:]])
