"""Why are today's top gainers (RED/UTK/EDEN) outside the scan universe?"""
import sys

sys.stdout.reconfigure(encoding="utf-8")

import json
import io

from zambahola_beta.universe import fetch_top_symbols, fetch_frames

cfg = json.load(io.open("data/config.json", encoding="utf-8"))
print("config: universe_size:", cfg.get("universe_size"), "| min_qv:", cfg.get("min_quote_volume_usd"),
      "| adaptive:", cfg.get("adaptive_liquidity"), "| gainers_extra:", cfg.get("gainers_extra"))

syms = fetch_top_symbols(cfg.get("universe_size", 100),
                         min_quote_volume=cfg.get("min_quote_volume_usd", 10_000_000),
                         adaptive=cfg.get("adaptive_liquidity", True),
                         gainers_extra=cfg.get("gainers_extra", 0))
print(f"universe: {len(syms)}")
for t in ("REDUSDT", "UTKUSDT", "EDENUSDT", "ACEUSDT", "TUTUSDT", "GPSUSDT"):
    print(f"  {t:12s} in universe: {t in syms}")

# if inside universe but not ranked: history depth is the usual killer
missing = [t for t in ("REDUSDT", "UTKUSDT", "EDENUSDT") if t in syms]
if missing:
    fr = fetch_frames(missing, interval="1d", total=400)
    for t in missing:
        n = len(fr.get(t, []))
        print(f"  {t}: history {n} days")
