<!-- CLASSIFICATION: ACTIVE -->
# T007 — مراجعة توحيد عقود الأدوات

```text
Task / Slice: T007 / A02
Reviewer / Date: Codex / 2026-11-11
Reviewed base: 8cb475066d52f7d25c19bcd0772f7d37e2ea8c31
Reviewed head: c7efb4a2887610302e99fa111c009131a57ddb7d
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — schema source/projection and execution-branch reconciliation required
```

## تغطية القبول

أضيف تعريف فعلي بدل ToolDefinition الفارغ، وربط واضح للـhandlers والصلاحيات والقدرات ووضع الكتابة والتأكيد. الأدوات الأساسية الـ32 وأسماء parameters الخاصة بها مطابقة للجرد السابق؛ الأسماء البديلة الثلاثة والأدوات الإضافية والمخرجات الحوارية موجودة. خرائط الصلاحيات والقدرات والتنفيذ مشتقة من catalog، والامتداد غير المعتمد echo_test والأسماء الوهمية مرفوضة في الفحوص الحالية. هذه أجزاء من T007 متحققة على head المذكور.

تبقى ثلاث ملاحظات مطلوبة لإتمام معيار المصدر الواحد والعقد المتوافق وتعليمات فرع التنفيذ. لا يوجد في الاختبارات المنفذة ما يثبت regression إنتاجيًا أو تسربًا بين العيادات، ولا تعني الملاحظات التالية طلب تنفيذ T008 أو T009 داخل هذه البطاقة.

## الملاحظات المطلوبة

1. **MEDIUM — ما زال ربط اسم الأداة بالـschema له أكثر من مصدر مستقل.** الموقع: `backend/schemas/ai_tools.py:353` و`:399`، مقابل تعريفات `backend/ai/tools/definitions.py`، واستخدام `backend/ai/agent/core.py:311`–`:320`. يحتفظ TOOL_SCHEMA_MAP بقائمة يدوية لكل أسماء الأدوات ونماذجها، وأضيف TOOL_OUTPUT_SCHEMA_MAP بقائمة يدوية ثانية، بينما catalog يحدد input_schema وoutput_schema مرة أخرى. وفوق ذلك يختار agent النموذج من الخريطة المستقلة بعد فحص catalog. اختبار مساواة الجداول الحالية يكشف drift بعد حدوثه، لكنه لا يحولها إلى مصدر واحد؛ أي تعديل binding يحتاج تعديل عدة قوائم. هذا يخالف معيار T007 «لا تعريف ثانٍ مستقل»، حتى مع تطابق القيم حاليًا. **التصحيح:** اجعل catalog هو مالك ربط الأسماء والـaliases بنماذجها، واجعل المستهلكين يستعملون تعريفه مباشرة. احتفظ بأسماء الخرائط للتوافق إن لزم، لكن اشتقها من ذلك المصدر بدل literals مستقلة؛ عالج اتجاه الاستيراد دون circular import. اختبر أن الـbindings والـaliases تخرج من المصدر نفسه وتحافظ على العقود الحالية.

2. **MEDIUM — إسقاط Pydantic إلى JSON Schema يسقط قيودًا ويغير قبول القيم.** الموقع: `backend/ai/tools/base.py:91`–`:108` و`:325`–`:350`، والتغطية الناقصة في `backend/tests/test_ai_tool_catalog_contract.py:104`. يبني to_schema الحقول يدويًا من نوع بدائي ووصف وdefault فقط؛ فلا ينقل enum أو minimum أو قابلية null. أثبت اختبار مستقل بـjsonschema مقابل input_schema.model_validate أربع مخالفات: create_patient مع gender='invalid' مقبول في المخطط المنشور ومرفوض في Pydantic، وgender=None بالعكس؛ add_treatment_voice مع cost=-5 مقبول في المخطط ومرفوض فعليًا، وcost=None بالعكس. هذه فجوة في دقة العقد المعلن المطلوب توحيده؛ لا نزعم أن المنفذ يقبل تكلفة سالبة أو أن حماية مالية أُزيلت. **التصحيح:** اشتق المخطط من model_json_schema أو تحويل يحافظ على القيود والأنواع والاتحادات، مع إبقاء صيغة function الحالية ومتطلبات المزود المتوافقة. أضف حالات enum والحد المالي وnull بجانب required/optional، ولا تضعف نماذج التحقق لتوافق الإسقاط الناقص.

3. **MEDIUM — التنفيذ البرمجي دخل فرع التخطيط خلافًا لتعليمات بدء T007.** الموقع: HEAD c7efb4a2 على `docs/ai-assistant-redesign-plan` داخل `/home/ubuntu/dentix-ai-assistant-plan`؛ التقرير `tasks/results/T007.md:5` لا يبين فرع تنفيذ منفصل أو مصالحة هذا الاختلاف. أضاف diff ستة ملفات runtime واختبارًا على نفس فرع وثائق الخطة، بينما برومبت البدء خصصه للتخطيط وطالب بتحديد checkout/فرع تنفيذ متصالح مع baseline 04cfaf0c. كما بقي CURRENT_STATE والملخص في LEDGER يصفان الكود بأنه لم يتغير. **التصحيح:** صالح التسليم مع فصل التنفيذ البرمجي في فرع/checkout A02 واضح من baseline المتفق عليه، واحفظ أدلة الخطة والـfixtures اللازمة وعمل المستخدم. قدم base/head وdiff برمجيًا محددًا ومكان وثائق الخطة؛ احتفظ بالـcommit والحزمة الحالية ولا تعالج الفصل بـreset/clean أو إسقاط تاريخ العمل. يمكن إنجاز الفصل بعمليات محلية قابلة للمراجعة دون push/PR أو إعادة تنفيذ موازية. حدّث state card مع التسليم التالي؛ تحديث المراجع الحالي يسجل حالة المراجعة فقط.

## تحقق المراجع المنفذ فعليًا

- `DATABASE_URL='sqlite:///:memory:' /home/ubuntu/dentix/.venv/bin/python docs/product/ai-assistant/tasks/scripts/verify_t007.py` — exit 0؛ فحوص العقود الـ39 والأسماء الوهمية الثلاثة والفحوص السلبية الستة والحارس ضد registry مزيف تمر. فحص «No Secondary Dicts» في السكربت يفحص قاموسي executor فقط؛ لذلك لا يحسم الملاحظة الأولى.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/pytest backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_provider_integration_pr08.py backend/ai/tests/test_tool_executor.py backend/tests/ai/test_all_ai_services.py -p no:ddtrace -o addopts='' -q` — exit 0؛ **41 passed, 1 skipped**. الـskip في test_ai_provider_integration_pr08.py:685 لأن اختبار التزامن الحي يحتاج TEST_DATABASE_URL مع PostgreSQL؛ لا نعد هذا الاختبار ناجحًا أو دليل تزامن.
- اختبار Python مستقل يستخدم jsonschema.validate ونموذج Pydantic الفعلي، بمدخلات مصطنعة — exit 0؛ أكد نتائج القبول المتعارضة الأربع في الملاحظة الثانية. فحص AST لتعريفات base 8cb47506 مع catalog الحالي أكد تطابق أسماء الأدوات الأساسية الـ32 وجميع مفاتيح parameters دون حذف أو إضافة.
- `DATABASE_URL='sqlite:///:memory:' /home/ubuntu/dentix/.venv/bin/python docs/product/ai-assistant/tasks/scripts/verify_t003.py` — exit 0؛ corpus 277 حالة و68 WAV وفحوصه تمر. عبارة «Zero diff in runtime code paths» تخص قائمة المسارات القديمة التي يفحصها ذلك السكربت؛ لا نعتمدها دليلًا على خلو T007 من runtime changes، فهي موجودة فعلًا تحت backend/ai وbackend/schemas.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/schemas/ai_tools.py backend/ai/tools/base.py backend/ai/tools/definitions.py backend/ai/tools/registry.py backend/ai/executor.py backend/ai/agent/core.py backend/tests/test_ai_tool_catalog_contract.py docs/product/ai-assistant/tasks/scripts/verify_t007.py` — exit 0، All checks passed.
- `git diff --check 8cb47506 c7efb4a2` — exit 0. فحص diff الفعلي: 10 ملفات، منها ستة runtime واختبار جديد ووثائق/سكربت/ledger؛ لا migration أو تعديل CI.
- `git bundle verify /home/ubuntu/dentix-t007-tool-catalog-unification.bundle` و`git bundle list-heads ...` — exit 0؛ الحزمة كاملة التاريخ وتتضمن c7efb4a2، لكنها تحمل 277 ref وليست حزمة فرع المهمة وحده. هذه ملاحظة نطاق غير مانعة مستقلة؛ استخدم مرجع فرع المهمة المحدد في الحزمة التالية.

## البوابات وإعادة التسليم

التعديل المطلوب يظل T007: توحيد مصادر ربط schemas، وتصحيح توليد المخطط واختبار توافقه، ومصالحة فرع التنفيذ. لا يلزم مزود أو استدعاء نموذج أو ASR أو رسائل حقيقية، ولا تعديل صلاحيات الأدوار أو توسيع grants. تصحيح سياسة التأكيد الشاملة في T008 ونتائج واتساب/التوثيق في T009 يبقى في بطاقتيهما؛ وسم عدم إتاحة واتساب وحده في catalog ليس ادعاء أن المسار القديم أصلح.

T007 غير مقبولة على head المذكور؛ لا تبدأ T008 أو T009 المعتمدتين عليها. T010 مؤهلة بصورة مستقلة، والأولوية المقترحة تصحيح T007. قبول T001/T002/T003/T005/T006 وبوابات Free/privacy وASR والاحتفاظ التشغيلية دون تغيير. لا push/PR/merge/deploy، ولا بدء تلقائي لأي مهمة تالية.
