"""Continuous live watcher: stays INSIDE the bot, prints ALERT|/EVENT| lines
the agent gets notified on. Routine heartbeats print as TICK| (no notify).

Runs until ~just past the next dawn rotation, then exits by itself.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

import io
import json
import time

import requests

ENTRY = 0.003001
LEVELS = [(-0.10, "قرب الوقف الصلب!"), (-0.06, "هبوط -6%"), (-0.03, "هبوط -3%"),
          (0.03, "صعود +3%"), (0.06, "منطقة تسليح الأرضية +6%"), (0.10, "صعود +10%")]
ROUTINE = ("فحص تلقائي", "لا تدوير", "جاهزية:")

fired: set = set()
seen_t = time.strftime("%Y-%m-%d %H:%M:%S")
t_end = time.time() + 45_000  # ~12.5h -> covers tonight + dawn rotation
last_tick = 0.0
pnl0 = None

print(f"TICK|بدء المراقبة الحية {seen_t} — دخول PUMP عند {ENTRY}")
while time.time() < t_end:
    try:
        # 1) new action-log lines (skip routine noise unless it smells like an error)
        rows = [json.loads(line) for line in io.open("data/actions.jsonl", encoding="utf-8")]
        for r in rows:
            t, msg = r.get("t", ""), r.get("msg", "")
            if t <= seen_t:
                continue
            seen_t = max(seen_t, t)
            bad = any(w in msg for w in ("خطأ", "فشل", "✗", "⚠"))
            if any(w in msg for w in ROUTINE) and not bad:
                continue
            kind = "ALERT" if bad else "EVENT"
            print(f"{kind}|{t[11:]} {msg[:160]}")

        # 2) price levels vs entry (direct Binance ticker — light)
        px = float(requests.get("https://api.binance.com/api/v3/ticker/price",
                                params={"symbol": "PUMPUSDT"}, timeout=10).json()["price"])
        g = px / ENTRY - 1.0
        for lvl, label in LEVELS:
            key = f"{lvl:+.2f}"
            hit = g <= lvl if lvl < 0 else g >= lvl
            if hit and key not in fired:
                fired.add(key)
                print(f"ALERT|PUMP {label}: السعر {px:.6f} ({g * 100:+.1f}% من الدخول)")

        # 3) net-PnL slide guard (accounting-level sanity)
        s = requests.get("http://127.0.0.1:8799/api/state", timeout=15).json()
        led = s.get("ledger") or {}
        pnl = led.get("strategy_pnl")
        if pnl is not None:
            if pnl0 is None:
                pnl0 = pnl
            elif pnl - pnl0 <= -15:
                pnl0 = pnl  # re-arm from the new level
                print(f"ALERT|انزلاق صافي الاستراتيجية ${pnl:.2f} (تراجع >$15 منذ آخر تنبيه)")

        # heartbeat every ~15 min so the terminal proves liveness
        if time.time() - last_tick > 900:
            last_tick = time.time()
            print(f"TICK|{time.strftime('%H:%M')} PUMP={px:.6f} ({g * 100:+.1f}%) صافي=${pnl if pnl is not None else '?'}")
    except Exception as exc:  # noqa: BLE001
        print(f"TICK|watch hiccup: {exc}")
    time.sleep(60)
print("TICK|انتهت نافذة المراقبة")
