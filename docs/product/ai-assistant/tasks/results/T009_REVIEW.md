<!-- CLASSIFICATION: ACTIVE -->
# T009 — مراجعة صدق نتائج واتساب والتوثيق

```text
Task / Slice: T009 / A02
Reviewer / Date: Codex / 2026-11-13
Reviewed execution base: d5c63c668a0164a0e65309de293a04e5645ae303
Reviewed execution head: f9455f3e5d298c4b6bf193b54cedbe7614827d1b
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a02 / feat/ai-assistant-a02-contracts
Reviewed planning head: 64f304918985a4aa3635f5424f3b80299523912a
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — clinical identity scope / public draft outcome propagation
```

## تغطية القبول

مسارا واتساب أصبحا يعيدان عدم الإتاحة مع success=False وsent=False دون ادعاء sent/queued، والمنفذ يحتفظ بالنتيجة المهيكلة بدل إسقاط حالتها. مسار التأكيد يعيد الفشل الحقيقي للعمليات غير المتاحة، والـformatter يعرض الردود المختبرة كتحذير. حُذفت عبارة تسجيل الملاحظة من اعتراض scribe وكذلك _note_recorded، والملاحظة غير المرتبطة صارت مسودة غير محفوظة، بينما الحفظ الفعلي عبر ClinicalService يحتفظ بعلامة نجاح.

هناك اختبار تراجع لكل من نتائج واتساب والملاحظات، والتقرير يسجل فشل 9 اختبارات backend و5 من 6 frontend قبل الإصلاح. فحوص النسخة الحالية تمر كما هو موضح أدناه؛ لا تكفي وحدها لإغلاق الملاحظتين المتعلقتين بنطاق الحفظ والمسار العام.

## الملاحظات المطلوبة

1. **HIGH — إضافة مسار حفظ بالمعرف خارج العقد تغير المريض المستهدف عند تعارض الاسم والمعرف.** الموقع: `backend/ai/handlers/clinical.py:61`–`:90`، واختبار PostgreSQL في `tasks/scripts/verify_t009.py:337`–`:351`. أضيف فرع SQL مباشر يجعل patient_id يسبق patient_name، بينما عقد RecordMedicalNoteInput المعتمد ما زال بالاسم والمسار السابق يمر عبر _find_single_patient. بطاقة T009 تمنع إضافة مسار حفظ جانبي؛ المطلوب تصحيح وصف النتيجة لا تغيير قواعد حل هوية المريض. في تجربة PostgreSQL مصطنعة بمريضين مرئيين للطبيب وفي العيادة نفسها، مرر المراجع patient_name للمريض A وpatient_id للمريض B؛ أعاد المنفذ saved=True وحُفظ النص فعلًا في notes للمريض B، ولم يحفظ في A. هذا ليس تسربًا بين العيادات أو ادعاء أن HTTP يقبل ذلك الحقل مباشرة؛ إنه تغيير سريري غير مطلوب في حد التنفيذ القائم. **التصحيح:** أزل مسار الحفظ الجديد بالمعرف من T009 وحافظ على مسار الاسم/الرؤية وخدمة المجال المعتمدة، مع تصحيح حقول النتيجة فقط. اجعل اختبار الحفظ الحقيقي يستعمل العقد الموجود بالاسم؛ المراجع أثبت على PostgreSQL أن ذلك يعمل دون الفرع الجديد. أضف حالة تعارض هوية تثبت عدم الكتابة لمريض آخر؛ لا توسع هذه البطاقة إلى إعادة تصميم ContextResolver أو إضافة عقد ID جديد، ولا تعتبر إزالة الفرع الجديد حذفًا لقدرة سابقة.

2. **MEDIUM — حالة مسودة scribe لا تصل عبر API إلى الواجهة بالحالة المعلنة.** الموقع: `backend/ai/agent/core.py:299`–`:310`، والمسار المستهلك في `backend/services/ai_service.py:413`–`:420`، و`frontend/src/utils/aiResponseFormatter.js:465`–`:470`. اعتراض scribe ينتج tool='response' وstatus='unsaved_draft' وsaved=False، لكن process_query يبني لهذه الأداة success=True وrisk_level='SAFE' ورسالة فقط، ويسقط action/status/saved من data. اختبار مستقل عبر process_query الفعلي ثم formatter أكد أن الرد النهائي data=None ونوع الرسالة info، لا warning؛ الاختبارات الجديدة تختبر اعتراض agent بمفرده ومسودة record_medical_note، ولا تختبر هذا المسار المركب. النص الآن يقول «غير محفوظة» ولا يظهر الأخضر في التجربة؛ العيب المتبقي هو فقد الحالة الآلية والتحذير المعلن في التسليم. **التصحيح:** مرر حالة المسودة المولدة خادميًا عبر غلاف API المتوافق، واجعل formatter يعالجها كمسودة غير محفوظة صراحة حتى مع tool='response'. احفظ دلالة نجاح المعالجة الحوارية عند الحاجة، مع عدم تحويلها إلى ادعاء حفظ، ولا تعتبر حقولًا حرة من النموذج دليلًا على حدوث كتابة. أضف regression للمسار process_query → response → formatter يثبت saved=False/status=unsaved_draft وwarning وعدم استدعاء handler للحفظ، بجانب الرد الحواري العادي والحفظ الحقيقي.

## تحقق المراجع المنفذ فعليًا

- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/pytest backend/tests/test_ai_tool_rbac.py backend/ai/tests/test_tool_executor.py backend/ai/tests/test_confirmation.py backend/ai/tests/test_governance.py backend/ai/tests/test_governance_regression.py backend/tests/test_ai_truthful_outcomes.py -p no:ddtrace -o addopts='' -q --disable-warnings` — exit 0؛ **58 passed, 16 warnings**.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/pytest backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_provider_integration_pr08.py backend/tests/ai/test_all_ai_services.py -p no:ddtrace -o addopts='' -q --disable-warnings` — exit 0؛ **20 passed, 1 skipped, 20 warnings**. الـskip هو اختبار تزامن الحصة المشروط بـTEST_DATABASE_URL؛ لا يعد ناجحًا.
- `npm test -- src/utils/aiResponseFormatter.test.js` من frontend — exit 0؛ **6 passed**.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/python docs/product/ai-assistant/tasks/scripts/verify_t009.py` — exit 0؛ سبع مجموعات وخمسة فحوص سلبية، وثلاثة فحوص وظيفية على PostgreSQL14 مؤقت، وتشغيل Vitest. الـPG أثبت الكتابة الحالية عبر ID وعدم كتابة المسودة وعدم إتاحة واتساب؛ لا يثبت صحة تغيير العقد الجديد. ظهر RuntimeWarning عن AsyncMock غير منتظر في تهيئة مسار تجريبي، ولم يُحسب كنجاح وظيفي إضافي.
- تجربة مستقلة على process_query الفعلي — exit 0 للتجربة الكاشفة: مصدر نتيجة agent هو اعتراض scribe الحقيقي، مع stub لحد المزود والحصة/التسجيل فقط، ودون استدعاء executor. النتيجة success=True/tool=response/risk=SAFE/data=None. مررت الاستجابة نفسها إلى formatter الحالي بواسطة Node مع استبدال import logger فقط بحد صامت؛ الناتج type=info، وعلامات المسودة مفقودة. لا ادعاء باستدعاء مزود أو اختبار متصفح من هذه التجربة.
- امتداد تجريبي في الذاكرة لfixture PostgreSQL الخاص بـverify_t009، دون تعديل ملفات المستودع — exit 0: أضيف المريض B المرئي للطبيب، ومررت اسم A ومعرف B عبر ToolExecutor المؤكد؛ ثبتت الكتابة في B وغياب النص في A. ثم أثبتت تجربة مستقلة في المجموعة نفسها أن العقد الأصلي patient_name وحده يحفظ فعلًا في A. استعملت مجموعة مؤقتة ومقبس Unix فقط، وأوقفت العمليات التابعة بعد التجربة؛ لا DB مستضاف أو بيانات مرضى حقيقية أو تعديل runtime بواسطة المراجع.
- Ruff على الملفات التنفيذية والاختبارات والسكربت المعلنة — exit 0. `git diff --check d5c63c66 HEAD` — exit 0. فُحص diff الفعلي للـ13 ملفًا؛ تعديل finally في test_governance يمنع تلوث البيئة ولا يضعف assertion. لا migration أو CI change.
- `./node_modules/.bin/eslint src/utils/aiResponseFormatter.js src/utils/aiResponseFormatter.test.js` من frontend — exit 0، دون تنزيل dependencies أو اتصال خارجي.
- `git bundle verify /home/ubuntu/dentix-t009-a02-truthful-outcomes.bundle` و`git bundle list-heads ...` — exit 0؛ الحزمة سليمة وتتضمن f9455f3e للتنفيذ و64f30491 للتخطيط. فحص backend/ai وbackend/schemas وbackend/services وfrontend على التخطيط مقابل 04cfaf0c أعاد مخرجًا فارغًا؛ الفصل محفوظ.

## إعادة التسليم والبوابات

صحح T009 فقط على نفس فرع A02: أعد نطاق حل هوية المريض السابق، وأكمل نقل حالة المسودة حتى عرض الواجهة، مع تحديث الاختبارات والتقرير ثم head جديد وحزمة متحقق منها. حافظ على عدم إتاحة واتساب والحفظ الحقيقي وحراس T008، ولا تضف إرسالًا أو طريق حفظ جديدًا. المراجع لم يعدل كود التطبيق أو assertions لمعالجة الملاحظات.

T008 تحتفظ بقبولها على a1b67e62. T010 وT011 مؤهلتان وفق تبعياتهما، لكن الأولوية تصحيح T009 دون بدء تلقائي. بوابات Free/privacy وASR والاحتفاظ التشغيلية دون تغيير؛ لا paid/provider/ASR calls أو push/PR/merge/deploy.
