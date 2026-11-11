<!-- CLASSIFICATION: ACTIVE -->
# T007 — قبول توحيد عقود الأدوات بعد التصحيح

```text
Task / Slice: T007 / A02
Reviewer / Date: Codex / 2026-11-11
Reviewed correction base: 9ebde74b5d98d1f2e044de8f06c69fb286118a94
Reviewed execution head: 2a033ec97deaafe4c4384d95e52d4bed4c30c014
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a02 / feat/ai-assistant-a02-contracts
Reviewed reconciled planning head: 3fca998e759108337bd7d81f7b2f9d70996e5598
Runtime baseline: 04cfaf0c3d60cb99a870f6d311c7db50c723b7ca
Outcome: ACCEPTED — T007 catalog/schema contract scope only
Review / task status: DONE
```

## تغطية القبول وإغلاق الملاحظات

الملاحظات الثلاث في [المراجعة السابقة](T007_REVIEW.md) مغلقة على مراجع التسليم أعلاه:

1. أزيلت خرائط ربط أسماء الأدوات بالـschemas اليدوية من ai_tools.py. واجهتا TOOL_SCHEMA_MAP وTOOL_OUTPUT_SCHEMA_MAP للتوافق تشتقان القيم عند الطلب من registry، والـagent يقرأ defn.input_schema مباشرة؛ لم يعد يختار النموذج من خريطة مستقلة. فُحصت ثلاثة ترتيبات استيراد في عمليات Python جديدة دون circular import، واختبار مستقل أثبت أن استبدال compatibility map داخل العملية لا يغير نموذج تحقق agent.
2. to_schema يعتمد على model_json_schema، ويحتفظ بقيود الحقول والـenum والحدود المالية وnull والقيم الافتراضية مع أوصاف الأدوات. الحالات الأربع السابقة أصبحت متطابقة في الرفض/القبول بين المخطط ونموذج Pydantic. amount في create_payment أصبح غير nullable وموجبًا، متوافقًا مع رفض handler للقيمة الفارغة وغير الموجبة؛ تحويل المبالغ النصية الرقمية المعتاد ما زال يعمل. تحديث اختبار cost من نوع بدائي منفرد إلى schema الاتحاد وحالات تحقق القيود تصحيح لاختبار العقد، وليس إخفاء لفشل مالي.
3. فصل التنفيذ إلى فرع A02، وصالح فرع التخطيط بcommit أمامي يحتفظ بتاريخ c7efb4a2 و9ebde74b. المقارنة الفعلية لكل backend/frontend في فرع التخطيط مع 04cfaf0c لا تعيد سوى fixtures المقبولة من المهام السابقة؛ لا runtime changes. فرع A02 يحمل ملفات runtime الستة المعروفة واختبار العقد مع أدلة الخطة، والحزمة الجديدة تحوي مرجعي الفرعين المحددين بدل جميع refs المستودع.

الأعداد الفعلية المعتمدة: **32 أداة أساسية + 3 aliases + أداتان إضافيتان + مخرجان حواريان = 39 عقدًا**، وثلاثة أسماء وهمية غير قابلة للتنفيذ. لم تتغير definitions.py أو executor.py بين المراجعة السابقة والتصحيح؛ تطابق الجرد وحارس الامتداد والأسماء والعقود محفوظ. لا ملاحظات مانعة متبقية في نطاق T007.

## تحقق المراجع المنفذ فعليًا

- في checkout A02: `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/python docs/product/ai-assistant/tasks/scripts/verify_t007.py` — exit 0؛ فحوص الفصل والسلالة ومصدر schemas والعقود الـ39 والأسماء الوهمية والفحوص السلبية الثمانية تمر.
- في checkout A02: `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/pytest backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_provider_integration_pr08.py backend/ai/tests/test_tool_executor.py backend/tests/ai/test_all_ai_services.py -p no:ddtrace -o addopts='' -q --disable-warnings` — exit 0؛ **41 passed, 1 skipped**. الـskip هو اختبار تزامن PostgreSQL الذي يحتاج TEST_DATABASE_URL؛ لا نعده ناجحًا أو دليل تزامن. اختبار العقد يتضمن 14 حالة للـenum والمال وnull.
- اختبار Python مستقل في A02 — exit 0: ثلاثة import orders في subprocesses؛ مطابقة properties للمخططات المنشورة الـ39 مع نماذجها بعد دمج الأوصاف وفحص Draft202012Validator.check_schema؛ تطابق mappings مع التعريفات؛ الحالات الأربع القديمة وحدود الدفعة؛ تحويل amount='250' وcost='250'؛ استقلال تحقق agent عن compatibility map. المقارنة الشاملة لملفات backend/frontend أكدت ستة runtime changes في A02 وfixtures فقط في التخطيط.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/python docs/product/ai-assistant/tasks/scripts/verify_t003.py` من A02 — exit 0. هذا السكربت يقرأ الشجرة التخطيطية صراحة؛ يثبت سلامة corpus المجمد هناك، ولا نخلط نتيجته مع اختبارات كود A02 أعلاه.
- Ruff على ai_tools.py وbase.py وregistry.py وcore.py واختبار العقد وverify_t007.py — exit 0. `git diff --check 9ebde74b HEAD` في A02 — exit 0؛ فُحص diff التصحيح الفعلي ومسار مصالحة التخطيط.
- `git bundle verify /home/ubuntu/dentix-t007-a02-contracts.bundle` و`git bundle list-heads /home/ubuntu/dentix-t007-a02-contracts.bundle` — exit 0؛ الحزمة سليمة، تحتوي 2a033ec9 للتنفيذ و3fca998e للتخطيط، وتسجل تاريخًا كاملًا بمرجعين فقط.

## حدود القبول والخطوة التالية

المطابقة المختبرة للـJSON Schema تخص قيود الأنواع والـenum والحدود وnull في العقد، وليست ادعاء أن JSON Schema ينفذ كل تحويلات Pydantic المخصصة للمدخلات النصية. لا provider smoke أو ASR أو بيانات مرضى حقيقية ضمن هذه المراجعة، ولا migration أو hosted action.

LOW — ورد في نص handoff خارج المستودع «33 أداة و6 aliases»؛ لا تطابق هذه العبارة الكود أو الاختبارات. تعتمد المراجعة الأعداد 32/3/2/2 الموضحة أعلاه، ولا تستنتج منها قدرات إضافية. ليست هذه ملاحظة مانعة على الكود المقبول.

هذا قبول T007 فقط، وليس قبول الشريحة A02 كاملة أو اعتماد سياسة التأكيد الحالية. T008 مسؤولة عن domain permission AND commercial AND visibility AND rollout والسياسة الموحدة؛ T009 مسؤولة عن نتائج واتساب/التوثيق الصادقة. بوابات Free/privacy وASR والاحتفاظ التشغيلية لم تتغير. Next eligible task IDs: T008, T009, T010؛ المقترح التالي T008 على نفس فرع A02 بعد تسجيل base الفعلي. لا تبدأ تلقائيًا، ولا push/PR/merge/deploy.
