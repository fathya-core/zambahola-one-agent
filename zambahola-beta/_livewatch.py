"""Continuous live watcher: stays INSIDE the bot, prints ALERT|/EVENT| lines
the agent gets notified on. Routine heartbeats print as TICK| (no notify).

Position-agnostic: reads held positions from data/ledger.json every pass, so
rotations (new buys / exits) are followed automatically without editing this
file. Exits by itself after the watch window.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

import io
import json
import time

import requests

LEVELS = [(-0.10, "قرب الوقف الصلب!"), (-0.06, "هبوط -6%"), (-0.03, "هبوط -3%"),
          (0.03, "صعود +3%"), (0.06, "منطقة تسليح الأرضية +6%"), (0.10, "صعود +10%"),
          (0.15, "منطقة الراتشيت +15%")]
ROUTINE = ("فحص تلقائي", "لا تدوير", "جاهزية:")

fired: set = set()
seen_t = time.strftime("%Y-%m-%d %H:%M:%S")
t_end = time.time() + 86_000  # ~24h window
last_tick = 0.0
pnl0 = None

print(f"TICK|بدء المراقبة الحية {seen_t} — متابعة كل مراكز الدفتر ديناميكياً")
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

        # 2) held positions from the ledger -> price levels vs each avg entry
        led_raw = json.loads(io.open("data/ledger.json", encoding="utf-8").read())
        held = {}  # sym -> avg entry (ledger stores qty+cost; avg is derived)
        for s, p in (led_raw.get("positions") or {}).items():
            q, c = float(p.get("qty", 0) or 0), float(p.get("cost", 0) or 0)
            if q > 1e-9 and c > 5.0:  # skip exit dust (e.g. $0.13 ETH leftover)
                held[s] = c / q
        gains = {}
        if held:
            syms = json.dumps(sorted(held.keys()), separators=(",", ":"))
            tick = requests.get("https://api.binance.com/api/v3/ticker/price",
                                params={"symbols": syms}, timeout=10).json()
            px = {row["symbol"]: float(row["price"]) for row in tick}
            for s, avg in held.items():
                if s not in px:
                    continue
                g = px[s] / avg - 1.0
                gains[s] = g
                for lvl, label in LEVELS:
                    key = f"{s}{lvl:+.2f}"
                    hit = g <= lvl if lvl < 0 else g >= lvl
                    if hit and key not in fired:
                        fired.add(key)
                        print(f"ALERT|{s.replace('USDT', '')} {label}: السعر {px[s]:.6f} ({g * 100:+.1f}% من الدخول)")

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
            snap = " ".join(f"{s.replace('USDT', '')}{g * 100:+.1f}%" for s, g in sorted(gains.items()))
            print(f"TICK|{time.strftime('%H:%M')} {snap or 'كاش'} صافي=${pnl if pnl is not None else '?'}")
    except Exception as exc:  # noqa: BLE001
        print(f"TICK|watch hiccup: {exc}")
    time.sleep(60)
print("TICK|انتهت نافذة المراقبة")
