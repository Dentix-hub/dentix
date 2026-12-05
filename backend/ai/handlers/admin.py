from typing import Dict
from ... import models
from ...core.permissions import Permission, has_permission
from ..read_provenance import build_provenance, money_envelope, text_envelope
from .base import BaseHandler

# Import Services
from ...services.analytics_service import AnalyticsService
from ...services.subscription_service import SubscriptionService
from ...services.knowledge_service import KnowledgeService


class AdminHandler(BaseHandler):
    """
    Handles admin statistics, clinic info, and reports.
    Refactored to delegate logic to Core Services.
    """

    def __init__(self, db, user: models.User):
        super().__init__(db, user)
        # Initialize Services
        self.analytics = AnalyticsService(db, self.tenant_id)
        self.subscription = SubscriptionService()  # Static methods mostly
        self.knowledge = KnowledgeService(self.tenant_id)

    async def get_dashboard_stats(self, params: Dict) -> Dict:
        """Get dashboard statistics."""
        period = params.get("period", "today")
        user_role = getattr(self.user, "role", "guest") if self.user else "guest"
        can_view_revenue = (
            has_permission(user_role, Permission.AI_CHAT)
            and has_permission(user_role, Permission.REPORT_READ)
        )
        data = await self.analytics.get_dashboard_summary(period, include_revenue=can_view_revenue)

        result = {"message": f"📊 إحصائيات ({period})", **data}
        # Dashboard revenue comes from the analytics service's own Payment
        # aggregate, NOT FinanceSummaryService.  Claim only the analytics source
        # and definition; never stamp a canonical finance-summary version on it.
        result["provenance"] = build_provenance(
            "get_dashboard_stats",
            source="analytics_service:dashboard",
            period={"scope": "clinic_local", "period": period},
            policy="REPORT_READ" if can_view_revenue else "APPOINTMENT_READ",
            definition_version="analytics-read-v1",
        )
        # Revenue is gate-kept by REPORT_READ in the analytics service; keep a
        # typed projection so the formatter never treats a missing value as zero.
        result["display"] = {
            "period_revenue": (
                money_envelope(data.get("period_revenue"))
                if can_view_revenue
                else {"state": "permission_redacted", "value": None}
            )
        }
        return result

    async def get_subscription_info(self, params: Dict) -> Dict:
        """Get subscription information for the tenant."""
        data = await self.subscription.get_subscription_details(self.db, self.tenant_id)

        if not data:
            return {"error": "العيادة غير موجودة"}

        return {"message": "معلومات الاشتراك", "subscription": data}

    async def get_clinic_info(self, params: Dict) -> Dict:
        """Get clinic information."""
        data = await self.analytics.get_clinic_summary()

        if not data:
            return {"error": "العيادة غير موجودة"}

        return {"message": "معلومات العيادة", "clinic": data}

    async def get_users_list(self, params: Dict) -> Dict:
        """Get list of users/doctors/staff."""
        from sqlalchemy import select
        stmt = select(models.User).where(models.User.tenant_id == self.tenant_id)
        res = await self.db.execute(stmt)
        users = res.scalars().all()

        # No fabricated names/activity and no email disclosure: only fields the
        # tenant user registry actually stores and the server policy allows.
        return {
            "message": f"قائمة المستخدمين: {len(users)} مستخدم",
            "users": [
                {
                    "id": u.id,
                    "username": u.username,
                    "full_name": text_envelope(u.full_name, authorized=True)["value"] or u.username,
                    "role": u.role,
                    "is_active": bool(getattr(u, "is_active", True)),
                }
                for u in users
            ],
            "provenance": build_provenance("get_users_list"),
        }

    async def get_doctor_ranking(self, params: Dict) -> Dict:
        """Get doctor ranking by revenue or patients."""
        period = params.get("period", "month")
        metric = params.get("metric", "revenue")

        data = await self.analytics.get_doctor_ranking(period, metric)
        rankings = data.get("ranking", [])

        # Format message
        if rankings:
            metric_label = {"revenue": "إيرادات", "patients": "مرضى"}.get(
                metric, metric
            )
            unit = " جنيه" if metric == "revenue" else ""
            message = f"🏆 ترتيب الدكاترة ({metric_label} - {period}):\n"
            for i, r in enumerate(rankings[:5], 1):
                message += f"{i}. {r['name']}: {r['value']:,.0f}{unit}\n"
        else:
            message = "لا يوجد بيانات كافية للترتيب."

        return {
            "message": message,
            **data,
            "provenance": build_provenance(
                "get_doctor_ranking",
                source="analytics_service:doctor_ranking",
                period={"scope": "period", "period": period, "metric": metric},
            ),
        }

    async def compare_periods(self, params: Dict) -> Dict:
        """Compare two periods (revenue, patients, appointments)."""
        metric = params.get("metric", "revenue")
        period1 = params.get("period1", "this_month")
        period2 = params.get("period2", "last_month")

        data = await self.analytics.compare_periods(period1, period2, metric)

        # Format message
        p1_val = data["period1"]["value"]
        p2_val = data["period2"]["value"]
        change = data["change_percent"]

        direction = "📈" if change > 0 else "📉" if change < 0 else "➡️"
        metric_label = {
            "revenue": "الإيرادات",
            "patients": "المرضى الجدد",
            "appointments": "المواعيد",
        }.get(metric, metric)
        unit = " جنيه" if metric == "revenue" else ""

        message = f"{direction} **مقارنة {metric_label}**\n\n"
        message += f"• {period1}: {p1_val:,.0f}{unit}\n"
        message += f"• {period2}: {p2_val:,.0f}{unit}\n"
        message += f"• التغير: {change:+.1f}%"

        return {
            "message": message,
            **data,
            "provenance": build_provenance(
                "compare_periods",
                source="analytics_service:period_comparison",
                period={"scope": "two_periods", "period1": period1, "period2": period2, "metric": metric},
            ),
        }

    async def get_ai_stats(self, params: Dict) -> Dict:
        """Get AI usage statistics."""
        period = params.get("period", "today")
        data = await self.analytics.get_ai_stats(period)

        tool_text = "\n".join(
            [f"• {t['name']}: {t['count']} مرة" for t in data["top_tools"]]
        )

        avg_latency = data.get("avg_latency")
        latency_str = f"{avg_latency:.0f}ms" if avg_latency is not None else "غير متاح"
        message = (
            f"📊 **إحصائيات المساعد ({period})**\n\n"
            f"🔢 العدد الكلي: {data['total']}\n"
            f"✅ ناجحة: {data['success']}\n"
            f"⚡ متوسط السرعة: {latency_str}\n\n"
            f"**أكثر الأدوات استخداماً:**\n{tool_text}"
        )

        return {"message": message, "stats": data}

    async def learn_clinic_info(self, params: Dict) -> Dict:
        """Refuse direct unconfirmed knowledge writes; confirmed action draft review is mandatory."""
        return {
            "error": "confirmation_required",
            "confirmation_required": True,
            "message": "حفظ معلومة العيادة يتطلب مراجعة مسودة الإجراء وتأكيدها صراحةً قبل التنفيذ.",
        }

    async def list_my_knowledge(self, params: Dict) -> Dict:
        """List all RAG knowledge for tenant."""
        results = self.knowledge.list_knowledge()

        if not results:
            return {"message": "الذاكرة فارغة حالياً."}

        output = "📝 **المعلومات المحفوظة:**\n"
        for i, res in enumerate(results, 1):
            text_preview = (
                (res["text"][:100] + "...") if len(res["text"]) > 100 else res["text"]
            )
            output += f"{i}. [{res['id'][:8]}] {text_preview}\n"

        return {"message": output, "knowledge": results}

    async def forget_info(self, params: Dict) -> Dict:
        """Refuse direct unconfirmed knowledge deletes; confirmed action draft review is mandatory."""
        return {
            "error": "confirmation_required",
            "confirmation_required": True,
            "message": "حذف معلومة العيادة يتطلب مراجعة مسودة الإجراء وتأكيدها صراحةً قبل التنفيذ.",
        }

    async def get_top_procedures(self, params: Dict) -> Dict:
        """Get top procedures by usage or revenue."""
        period = params.get("period", "month")
        limit = int(params.get("limit", 5))

        data = await self.analytics.get_top_procedures(period, limit)
        top_list = data.get("top_procedures", [])

        message = f"🏆 **أكثر الإجراءات طلباً ({period})**\n"
        for i, item in enumerate(top_list, 1):
            message += f"{i}. {item['name']}: {item['count']} مرة ({item['revenue']:,.0f} ج.م)\n"

        return {
            "message": message,
            **data,
            "provenance": build_provenance(
                "get_top_procedures",
                source="analytics_service:procedure_ranking",
                period={"scope": "period", "period": period, "limit": limit},
            ),
        }

    async def get_revenue_trend(self, params: Dict) -> Dict:
        """Get revenue trend over time."""
        period = params.get("period", "year")
        data = await self.analytics.get_revenue_trend(period)

        trend = data.get("trend", [])

        message = f"📈 **تطور الإيرادات ({period})**\n"
        for item in trend[-5:]:  # Show last 5
            message += f"• {item['date']}: {item['revenue']:,.0f} ج.م\n"

        return {
            "message": message,
            **data,
            "provenance": build_provenance(
                "get_revenue_trend",
                source="analytics_service:collections_trend",
                period={"scope": "period", "period": period},
            ),
        }

    async def send_appointment_reminders(self, params: Dict) -> Dict:
        """Return truthful unavailability status for WhatsApp reminders (T009)."""
        return {
            "success": False,
            "error": "unavailable_external_integration",
            "error_code": "unavailable_external_integration",
            "message": "خدمة إرسال تذكيرات المواعيد عبر واتساب غير متاحة حالياً لعدم توفر تكامل خارجي معتمد. لم يتم إرسال أو جدولة أي رسائل.",
            "status": "unavailable",
            "action": "unavailable",
            "integration_status": "not_configured",
            "sent": False,
            "requires_whatsapp_api": True,
        }

    async def send_whatsapp_message(self, params: Dict) -> Dict:
        """Return truthful unavailability status for WhatsApp single message (T009)."""
        patient_name = params.get("patient_name")

        if not patient_name:
            return {
                "success": False,
                "error": "missing_name",
                "error_code": "missing_name",
                "message": "اسم المريض مطلوب",
                "status": "failed",
                "action": "failed",
                "sent": False,
            }

        return {
            "success": False,
            "error": "unavailable_external_integration",
            "error_code": "unavailable_external_integration",
            "message": f"خدمة إرسال رسائل واتساب غير متاحة حالياً لعدم توفر تكامل خارجي معتمد. لم يتم إرسال الرسالة إلى {patient_name}.",
            "status": "unavailable",
            "action": "unavailable",
            "integration_status": "not_configured",
            "sent": False,
            "requires_whatsapp_api": True,
        }
