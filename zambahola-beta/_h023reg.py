"""Register H-023: EARLY intraday scout on late +10% crossings — EVIDENCE ship.

Chain of studies (1h bars, 30 liquid coins, ~200 days, no look-ahead):
  1) Delay variants LOST to shipped H-022: green-candle tranche fill +0.27pp
     (vs +0.33pp limit touch), full-delay-to-green +/-0.00pp -> rejected.
  2) Naive early entry at ANY intraday +10% crossing: confirmed days +5.44%
     (vs -1.17% waiting for the close!) but 44% of crossings FADE by the close
     at -7.2% each -> net -0.14%/trade, not shippable.
  3) Filters: higher thresholds/persistence made it WORSE (enter higher, fades
     cost more). The real edge is the CROSSING HOUR: after 12:00 UTC there is
     little time left to fade — confirm 62-70%, EV +1.43%/trade on 76 cases,
     POSITIVE IN BOTH SAMPLE HALVES (+0.82 / +2.02).
Shipped: scout half a slot on closed-1h crossings >= +10% after 12:00 UTC on a
non-negative 6d base; the close confirms (rotation completes, H-022 stages the
rest) or the rotation sells the fade at ~the close — exactly as priced.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")

from pathlib import Path

from zambahola_beta.hypotheses import Hypothesis, Ledger

led = Ledger(Path("research/hypotheses.jsonl"))
h = Hypothesis(
    id="H-023",
    name_ar="الكشّاف المبكر: دخول عند العبور المتأخر داخل اليوم",
    mechanism_class="entry.execution.intraday_scout",
    causal_claim=(
        "عملة تعبر +10% فوق إقفال أمس بعد الساعة 12:00 UTC (بقاعدة 6 أيام غير "
        "سالبة) لا يتبقى لها وقت كافٍ لتتلاشى قبل الإقفال، فالدخول المبكر يلتقط "
        "بقية اليوم الصاعد بدل شراء قمة الإقفال؛ التلاشيات يبيعها التدوير عند "
        "الإقفال بخسارة محدودة يغطيها فائض المؤكّدات."),
    regime_scope="كل الأنظمة — القياس على 6 أشهر متصلة (شباط-آب 2026)",
    decision_data="إقفال أمس من الماسح + آخر شمعة ساعية مغلقة + السعر الحي",
    falsify_when=(
        "بعد >=15 كشّافاً حياً: إذا كان متوسط عائد الكشّاف (مؤكّدات محتفظاً بها "
        "حتى تدوير اليوم التالي + تلاشيات مبيعة عند الإقفال) سالباً، يُعطَّل "
        "ويُعاد الدخول عند الإقفال فقط."),
    params={"scout_cross": 0.10, "scout_hour_min": 12, "scout_frac": 0.5,
            "scout_max": 2},
    criteria={"n_late_crossings": 76, "confirm_rate": 0.62, "ev_per_trade": 0.0143,
              "first_half_ev": 0.0082, "second_half_ev": 0.0202},
    status="SHIPPED",
    result={"studies": ["_entrytiming2.py (سياسات التأخير خسرت أمام H-022)",
                         "_entrytiming3.py (مسح العتبة/الثبات + أثر ساعة العبور)",
                         "_entrytiming4.py (ثبات النصفين: +0.82% / +2.02%)"],
            "note": "اقتراح المشغّل: راقب الساعية وقدّم/أخّر الدخول — القياس أيّد التقديم المتأخر ورفض التأخير"},
)
r = led.register(h)
print(r)
