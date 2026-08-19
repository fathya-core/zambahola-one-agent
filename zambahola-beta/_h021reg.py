"""Register H-021: hard profit floor — an OPERATOR-PREFERENCE ship.

Honest ledger entry: the exit.banking family was REJECTED on the 2022-2026
backtest (H-007: early banking costs total return by cutting future runners).
The operator, after three live round-trips (PUMP +5%->0, GPS +13.6%->-12%,
ACE +6.9%->-4%), explicitly chose banked certainty in the 6..15% zone over
maximum expectancy. This ships on that mandate; it will be judged FORWARD on
live fills only (no burned window is consumed).
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")

from pathlib import Path

from zambahola_beta.hypotheses import Hypothesis, Ledger

led = Ledger(Path("research/hypotheses.jsonl"))
h = Hypothesis(
    id="H-021",
    name_ar="أرضية الربح الصلبة (تفويض المشغّل)",
    mechanism_class="exit.banking.profit_floor",
    causal_claim=(
        "مراكز هذه السلة (عملات مضاربية عالية التقلب) التي تبلغ قمة +6% فأكثر "
        "تعود كثيراً لتقفل حمراء؛ قفلها عند +1% يحول جزءاً من الدورات الكاملة "
        "إلى أرباح صغيرة محققة مقابل التضحية ببعض الرابحين الكبار."),
    regime_scope="التداول الحي فقط — سوق متقطع/هابط حيث القمم قصيرة العمر",
    decision_data="قمة المركز المسجلة (peak) وسعره الحالي لحظة قرار الحارس",
    falsify_when=(
        "بعد >=10 عمليات إغلاق بالأرضية حياً: إذا كان مجموع (الأرباح المحفوظة "
        "من الدورات الكاملة) < مجموع (الأرباح الضائعة من رابحين واصلوا الصعود "
        "بعد البيع +5% إضافية)، تُرفض وتُعطّل."),
    params={"profit_floor_arm": 0.06, "profit_floor_lock": 0.01},
    criteria={"forward_live_only": True, "min_floor_exits": 10},
    status="SHIPPED",
    result={"note": ("شُحنت بتفويض صريح من المشغّل ضد نتيجة العائلة في الاختبار "
                     "الرجعي (H-007 مرفوضة). لم تُحرق أي نافذة أدلة. "
                     "الحكم عليها أمامي فقط من صفقات حية."),
            "live_incidents": ["PUMP +5.0%→0", "GPS +13.6%→-12% stop", "ACE +6.9%→-3.6%"]},
)
r = led.register(h, force=True)  # force: same family as H-007 by design — documented override
print(r)
