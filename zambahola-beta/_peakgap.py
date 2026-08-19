"""Sampling-gap evidence: true kline high since entry vs recorded ledger peak."""
import sys

sys.stdout.reconfigure(encoding="utf-8")

import json
import time

import requests

# entry 2026-08-19 11:27 local (+3) = 08:27 UTC
start_ms = int(time.mktime(time.strptime("2026-08-19 11:27", "%Y-%m-%d %H:%M")) - 3 * 0) * 1000
kl = requests.get("https://api.binance.com/api/v3/klines",
                  params={"symbol": "PUMPUSDT", "interval": "1m", "limit": 500}, timeout=15).json()
his = [(int(k[0]), float(k[2])) for k in kl]
mx_t, mx = max(((t, h) for t, h in his), key=lambda x: x[1])
print(f"أعلى سعر آخر ~8 ساعات (1م): {mx:.6f} عند {time.strftime('%H:%M', time.localtime(mx_t / 1000))} UTC+3? "
      f"({(mx / 0.003001 - 1) * 100:+.2f}% من الدخول)")
d = json.load(open("data/ledger.json", encoding="utf-8"))
pk = d["positions"]["PUMPUSDT"]["peak"]
print(f"القمة المسجلة في الدفتر: {pk:.6f} ({(pk / 0.003001 - 1) * 100:+.2f}%)")
print(f"الفجوة الضائعة: {(mx - pk) / 0.003001 * 100:+.2f} نقطة مئوية")
