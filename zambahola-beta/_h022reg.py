"""Register H-022: staged entries after big signal days — an EVIDENCE ship.

Measured on 71 real signal days (>=+10% daily gain on non-negative 6d base,
30 liquid coins, 1h bars, no look-ahead): the 00:00 UTC close is a local top —
median next-12h dip -4.5%; a -3% dip limit filled 70% of the time and beat
all-in-at-close in 76% of cases (+0.33pp avg, positive across the whole 1..4%
depth sweep = robust plateau, not a curve fit). Scope-limited to entries whose
signal day gained >= stage_min_gain; ordinary entries stay all-in as backtested.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")

from pathlib import Path

from zambahola_beta.hypotheses import Hypothesis, Ledger

led = Ledger(Path("research/hypotheses.jsonl"))
h = Hypothesis(
    id="H-022",
    name_ar="الدخول المرحّل بعد يوم إشارة كبير",
    mechanism_class="entry.execution.staged_dip",
    causal_claim=(
        "إقفال يوم إشارة كبير (>=+10%) يكون قمة محلية إحصائياً: جزء من الشراء "
        "المؤجل على حد غطسة -3% خلال 12 ساعة يحسّن متوسط سعر الدخول دون تفويت "
        "المركز (تعبئة إجبارية بالسوق عند انتهاء المهلة)."),
    regime_scope="كل الأنظمة — التأثير مقاس على أيام الإشارة الكبيرة فقط",
    decision_data="ret1d من شمعة الإشارة المغلقة + السعر الحي لحظة الحارس السريع",
    falsify_when=(
        "بعد >=15 دخولاً مرحّلاً حياً: إذا كان متوسط سعر الدخول الفعلي أسوأ من "
        "متوسط الكل-فوراً المقابل (بما فيه حالات الهروب صعوداً قبل التعبئة)، "
        "تُرفض ويعود الدخول الكامل."),
    params={"stage_frac": 0.5, "stage_dip": 0.03, "stage_wait_h": 12.0,
            "stage_min_gain": 0.10},
    criteria={"n_signal_days": 71, "fill_rate": 0.70, "beat_rate": 0.76,
              "avg_improvement_pp": 0.33, "sweep_positive_all_depths": True},
    status="SHIPPED",
    result={"study": "_entrytiming.py — 30 عملة سائلة، شموع ساعية، بلا تسريب مستقبلي",
            "sweep": {"1%": "+0.25pp/90% fill", "2%": "+0.23pp/82%",
                       "3%": "+0.33pp/70%", "4%": "+0.38pp/56%"},
            "note": "طلب المشغّل الصريح (الدخول عند 03:05 اشترى قمم ETH/LINK/ETHFI/HEMI) + قياس مؤكد"},
)
r = led.register(h)
print(r)
