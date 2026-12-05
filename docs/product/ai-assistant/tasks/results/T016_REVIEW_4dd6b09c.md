<!-- CLASSIFICATION: ACTIVE -->
# T016 — إعادة مراجعة Codex على 4dd6b09c

```text
Task / Slice: T016 / A04
Reviewed execution base: ccec4ec4573e6b6883b1c71a29d28bf2d394a95c
Reviewed execution head: 4dd6b09c9ac09389de7146013fea01675f0f46f8
Planning delivery head: b48fe3a655c21ec530685fb42b41b7ef650c3192
Outcome: CHANGES_REQUIRED
Review status: DONE; task status: PARTIAL
Findings: 1 HIGH remaining
```

## إغلاق الملاحظة السابقة

**CLOSED — تجاوز ميزانية JSON يفشل مغلقًا.** أعادت التجربة المستقلة مثال النتيجة الفعلية المغلفة أربع مرات عبر RAG؛ أعادت الخدمة context_sanitization_depth_exceeded دون أي استدعاء نقل، وكان أحدث AIReservation في RELEASED وظلت consumed/reserved/uncertain counters مساوية للقيم قبل الطلب. prepare_ai_messages المستقلة ترفض المصدر نفسه بـAIEgressDenied. الاختبار الجديد في مجموعة التسليم يغطي المسموح على الحد وتحته والفوقي عبر user/history/RAG/tool strings مع البيانات السريرية؛ assertions القديمة بقيت قائمة.

الأمثلة السابقة نجحت أيضًا في التجربة المستقلة: A→B، اسم صريح غير موجود بلا dispatch، النفي العربي والإنجليزي، patient_id=46 مقابل السن46/التكلفة460/القياس4، ونتيجة الـadapter المعتادة داخل history وRAG مع إخفاء patient.id وحفظ معرف العلاج87 وتكلفته460.

## الملاحظة المتبقية

**HIGH — سياق المريض يضيع عند فك سلسلة JSON داخل حاوية patient، فيبقى id محلي مكشوفًا ضمن الحد المسموح.**

- **الموضع:** `backend/ai/privacy/context_resolver.py:591-599` ومسار فك النص ثم استدعاء sanitize_tool_output على parsed payload دون entity_context في sanitize_source_text؛ و`backend/services/ai_egress_policy.py:129-130,172` حيث يُفك النص دون تمرير in_patient إلى الكائن المعاد فكه.
- **إعادة الإنتاج:** أخذت patient object من ناتج PatientToolAdapter.get_patient_file الحقيقي لمريض مصطنع مسموح ID=46، ثم أعددت مصدر RAG:
  ```python
  source = json.dumps({
      "patient": json.dumps(adapter_result["patient"], ensure_ascii=False, default=str)
  }, ensure_ascii=False)
  ```
  هذا JSON صحيح يحتاج طبقتي فك فقط، ولا يتجاوز حد الثلاث. شغلت process_query بسؤال عام من المستخدم المصرح. وصل الطلب إلى fake provider transport. التقطت JSON الخارجي من system message الفعلية ثم فككت قيمة patient؛ بقي `json.loads(outer["patient"])["id"] == 46`. هذه ليست قيمة السن46 أو treatment.id؛ المسار المحدد هو patient.id المحلي. لا ادعاء إرسال حي أو مرضى حقيقيين.
- **السبب:** عند رؤية مفتاح patient تُضبط entity_context="patient"/in_patient=True، لكن عبور الحد str→JSON يعيد الفحص بسياق افتراضي. لذلك يتعامل التنقيح مع id كحقل غير حساس في الجذر الجديد. حد العمق يعمل هنا كما صُمم ولا ينبغي رفعه؛ الخلل في حفظ سياق نوع الكيان داخل العمق المسموح. دفاع egress يعيد نفس فقد السياق، فلا يغلق المرور.
- **الأثر:** يسمح المصدر غير الموثوق بتمرير هوية محلية رغم D05 ومتطلب فحص كل مصادر السياق. إذا اعتُبرت قيمة patient النصية خارج عقد المصدر المدعوم، ينبغي رفضها قبل dispatch بدل قبولها وإخفاء name فقط وترك id؛ لا يلزم دعم تنسيق إضافي كي يُغلق المسار.
- **المطلوب:** إما حفظ سياق الكيان عند كل فك/إعادة دخول، في resolver وفي egress معًا، أو التحقق من نوع الحاوية ورفض القيمة غير المدعومة بخطأ typed قبل الإرسال. لا تطمس كل id عالميًا. أضف regressions ضمن الحد لحاويتي patient وpatients ذواتي قيم JSON نصية، عبر المصادر الفعلية وحدود النقل؛ يجب إخفاء الهوية أو منع dispatch مع تحرير الحجز. أثبت بقاء recent_treatments.id والمبالغ والقياسات والنفي، وبقاء حالات فك payload العادية على الحد وتحته وتجاوز الحد السابقة صحيحة. لا تُعد فتح الملاحظة السابقة أو تحل هذا بتغيير عدد العمق.

## التحقق المنفذ من Codex

- فحص diff ccec4ec4..4dd6b09c الحقيقي في scrubber/resolver/egress والاختبار الحدودي الجديد، وتتبع تمرير _depth مقابل entity_context/in_patient. لا تعديل models/migrations أو crypto/store/واجهات المحادثات المقبولة أو frontend.
- الأمر الفعلي: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_ai_t016_privacy_context.py backend/tests/test_ai_deidentification.py backend/tests/test_ai_egress_policy.py backend/tests/test_ai_egress_accounting.py backend/tests/test_ai_session_isolation.py backend/ai/tests/test_tool_executor.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py` — **exit 0؛ 109 passed, 15 warnings in 45.03s؛ 0 failed/skipped**. حالات PG على PostgreSQL14 مؤقت loopback وTEST_DATABASE_URL/DENTIX_REQUIRE_PG_TESTS=1، مع حذف متغيرات DB البديلة الموروثة وتشغيل HF/Transformers offline. المجموعة مختلطة unit/mocks/SQLite/PG حسب تصميمها، وليست جميعها RLS. سجل مساعد: `/tmp/dentix-t016-revision-4dd6b09c-pytest.log`.
- تجربة مستقلة على PostgreSQL وplan/tenant/quota والـservice/agent/egress/adapter الحقيقية، مع نقل خارجي fake وRAG مصدر اختبار. أكدت نجاح الحراس السابقة وتحرير الحجز عند العمق الممنوع، ثم أعادت إنتاج خروج patient.id عند فك حاوية patient النصية ضمن الحد. **exit 0 للحاضن يعني أن assertions أثبتت الإغلاق السابق والعيب المتبقي، وليس اجتياز الخصوصية عمومًا.** بعد فحص quota أُعيد تحميل tenant الذي انتهت صلاحيته داخل حاضن التجربة بسبب expire_all؛ خطأ MissingGreenlet في المحاولة الأولى كان خطأ إعداد في الحاضن ولم أُسجله كعيب منتج أو رفض خصوصية. لم تتغير ملفات تنفيذ/اختبار في المستودع. كل الحاضنات أوقفت PostgreSQL وحذفت مجلداتها في finally. caller مصرح له بالمريضين؛ لا ادعاء اختبار JWT أو RLS بدور DB مقيد من هذه التجربة. السجل المساعد النهائي: `/tmp/dentix-t016-revision-4dd6b09c-probes.log`.
- Ruff: `/home/ubuntu/dentix/.venv/bin/ruff check backend/ai/privacy/scrubber.py backend/ai/privacy/context_resolver.py backend/services/ai_egress_policy.py backend/tests/test_ai_t016_privacy_context.py` — **exit 0؛ All checks passed**. `git diff --check ccec4ec4 HEAD` — **exit 0**.
- `git bundle verify /home/ubuntu/dentix-t016-a04-privacy-context.bundle` — **exit 0؛ is okay**؛ HEAD=4dd6b09c، prerequisite=ccec4ec4. الحزمة التنفيذية الأصلية لا تتضمن planning head؛ bundle المراجعة يحفظ الفرعين. A03 باقية على a835c339، وطبقات schema/migrations/crypto/preflight/store/واجهات المحادثات/frontend بلا فرق عن قاعدة التصحيح. التخطيط بلا فرق runtime مقابل 04cfaf0c. شجرتا التسليم نظيفتان قبل وثائق المراجع؛ المراجع يضيف وثائق الحالة والنتيجة فقط.

## الحدود والخطوة التالية

T016 ما زالت جزئية لأن مصدرًا داخل الميزانية يستطيع فقد تصنيف الهوية. قبول T007–T015 باقٍ، والملاحظة السابقة الخاصة بالعمق مغلقة. لا provider حي أو مفاتيح/مرضى حقيقيون أو DB مستضاف أو تكلفة إضافية أو push/PR/merge/deploy. Free/privacy وASR وW_infra/M_ops وlive/purge لم تعتمد ولم تتغير.

Next action: تصحيح **T016 فقط** على فرع A04 القائم، ثم READY_FOR_REVIEW. لا تبدأ T017 أو تتجاوز نقص T004/شهادة Free/privacy.
