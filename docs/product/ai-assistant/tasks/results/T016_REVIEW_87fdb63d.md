<!-- CLASSIFICATION: ACTIVE -->
# T016 — قبول Codex على 87fdb63d

```text
Task / Slice: T016 / A04
Reviewed base: 4ae414ca7139fdee86a491cd02bcbd72c136394c
Reviewed head: 87fdb63d3c0780e91c63eafa4a4fae23fede8654
Planning delivery head: ca5678f5439eb3f4ee682a53584833db812faf4a
Outcome: ACCEPTED
Review / task status: DONE — local card acceptance only
Findings: 0 blocking findings
```

## إغلاق الملاحظة الأخيرة

**CLOSED — بصمة idempotency تحتفظ باختلاف الهوية قبل aliases.** في `backend/services/ai_service.py:306-318` أزيل scrub_input الذي كان يُستخدم فقط لبصمة الحجز؛ أصبح payload المحلي `{"text": text, "context": context}`. تتبع `_reserve_quota` ثم `AIQuotaService.async_reserve_quota` و`reserve_quota` و`compute_request_fingerprint` يثبت أن المقارنة والتخزين يستعملان SHA-256 hex digest فقط، دون حفظ payload الأصلي في سجل الحجز. لم يتغير مسار النقل الذي يمر عبر ContextResolver وAIAgent وprepare_ai_messages، ولم تصبح aliases مشتركة أو حاملة للمعرف الخام.

في تجربة مستقلة عبر PostgreSQL وAIService/commercial/quota/agent/egress الحقيقيين، مع نقل مزيف ومصدر RAG اختباري ومرضى مصطنعين مصرح لهم:

- الطلب45 بمفتاح ثابت نجح، وربط السياق45؛ consumed=1 وreserved=uncertain=0.
- الطلب46 بالمفتاح نفسه أعاد success=False وerror=idempotency_conflict، دون استدعاء نقل أو تغيير السياق أو عدادات الحصة.
- تكرار الطلب45 المطابق أعاد replay دون نقل أو استهلاك جديد. طابقت البصمة المخزنة SHA-256 محسوبًا مستقلاً عبر hashlib للطلب الأصلي والسياقNone.
- الطلب46 بمفتاح جديد نجح وربط السياق46؛ consumed=2 وreserved=uncertain=0، وبقي الاسم والهاتف ومرجع patient_id الخام محجوبين في حمولة النقل.
- ثبات النص مع تغيير مرجع المريض داخل history والمفتاح نفسه أعاد typed conflict دون نقل/استهلاك جديد؛ يظل context جزءًا من البصمة.

## تغطية بطاقة T016

فُحص diff التصحيح الحقيقي بالكامل: 5 ملفات، منها تعديل runtime محدود في AIService واختبار خدمة/PG إضافي ووثائق فقط. لم تُضعف assertions القائمة، ولم يتغير schema أو migrations أو تشفير/تخزين A03 أو واجهات المحادثات أو frontend. تعديل import في اختبار العمق لا يغير assertions الحماية.

المجموعة النهائية تتضمن اختبارات T016 التسعة عشر: استخراج هاتف عربي/إنجليزي محليًا قبل الإخفاء، aliases محدودة بالطلب دون تسرب بين المستخدمين/العيادات، حل IDs المصرح بها والغموض دون اختيار أول نتيجة، أولوية المرجع الصريح وتوضيح غير المحسوم، user/history/RAG/tool outputs ورفض roles/تعليمات غير موثوقة، نتائج adapter الحقيقية وJSON النصي/المتداخل، ميزانية العمق والفشل المغلق مع RELEASED، الحفاظ على النفي وأرقام الأسنان والتكلفة والقياس، وعينة corpus T003 دون مزود حي. الاختبارات القائمة لإزالة الهوية وegress والمحاسبة وعزل الجلسات وعقد الكتالوج وRBAC وصدق المخرجات بقيت ناجحة. قبول T016 محلي ولا يدعي إثبات إخفاء كل نص حر محتمل أو جودة نموذج حي.

## تحقق المراجع الفعلي

- `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_ai_t016_privacy_context.py backend/tests/test_ai_deidentification.py backend/tests/test_ai_egress_policy.py backend/tests/test_ai_egress_accounting.py backend/tests/test_ai_session_isolation.py backend/ai/tests/test_tool_executor.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py` — **exit0: 111 passed, 15 warnings in 47.17s، 0 failed/skipped**. شُغّلت عبر حاضن PostgreSQL14 محلي مؤقت مع TEST_DATABASE_URL وDENTIX_REQUIRE_PG_TESTS=1 وHF/Transformers offline، وحذف متغيرات DB البديلة الموروثة. المجموعة مختلطة unit/mocks/SQLite/PG حسب تصميم الاختبارات؛ ليست جميعها HTTP أو RLS بدور مقيد. سجل مساعد: `/tmp/dentix-t016-revision-87fdb63d-pytest.log`.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/ai/privacy/scrubber.py backend/ai/privacy/context_resolver.py backend/services/ai_egress_policy.py backend/services/ai_service.py backend/tests/test_ai_t016_privacy_context.py` — **exit0، All checks passed**.
- تجربة `/tmp/t016_87_identity_probes.py` عبر حاضن PostgreSQL المعزول — **exit0** لجميع شروط replay/conflict/new-key/context/digest/egress المذكورة. لم يُعدّل أي ملف runtime أو اختبار في المستودع. caller مصرح داخل عيادته؛ ليست التجربة إثبات API/JWT أو RLS لدور مقيد. سجل مساعد: `/tmp/dentix-t016-revision-87fdb63d-probes.log`. تجربة موسعة أولى استنفدت حصة fixture العشرة عند إضافة حالة history لاحقة؛ ظهر limit_exceeded المتوقع لا عيب منتج، ثم تحققت الحالات الإضافية في fixture جديدة مستقلة دون تخفيف القواعد أو assertions المنتج.
- `git diff --check 4ae414ca HEAD` — **exit0**. `git bundle verify /home/ubuntu/dentix-t016-a04-privacy-context.bundle` وlist-heads — **exit0**: HEAD=87fdb63d، prerequisite=4ae414ca؛ الحزمة الأصلية تنفيذ فقط. حزمة المراجع تحفظ مرجعي التنفيذ والتخطيط.
- التخطيط بلا فرق runtime مقابل04cfaf0c في backend/ai/core/models/routers/services/schemas/alembic/scripts وfrontend. شجرتا التنفيذ والتخطيط كانتا نظيفتين قبل وثائق المراجع. لا تعديل للكود المقبول في A02/A03 ضمن هذا التصحيح.

## الحدود والخطوة المؤهلة

كل الملاحظات المانعة في مراجعات T016 السابقة مغلقة على الرأس الحالي. لا يفتح القبول تشغيلًا سريريًا أو حفظًا حيًا أو purge أو ASR أو بوابة Free/privacy، ولا يتجاوز CI/اختبار المالك والمراجعة التراكمية النهائية. لا provider حي أو بيانات مرضى حقيقية أو حساب مستضاف أو تكلفة إضافية أو push/PR/merge/deploy. شريحة A04 لم تكتمل، لذلك لا full-suite للمنتج أو ادعاء قبول الشريحة كلها.

**Next eligible work:** استكمال دليل حساب Free/privacy الناقص في T002 فقط بفحص read-only دون inference أو تغيير حساب؛ قبول تقرير T002 السابق يبقى محفوظًا لكن profile فيه PARTIAL. بعد إثبات profile وقبوله تصبح T004 مؤهلة وفق بطاقتها، ولا تبدأ تلقائيًا. T017 غير مؤهلة الآن لأنها تعتمد على T004 غير المنفذة؛ لا تجاوز للتبعيات ولا بدء T017–T020 من قبول T016.
