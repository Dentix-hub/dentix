<!-- CLASSIFICATION: ACTIVE -->
# T003 — مراجعة جودة مجموعة التقييم والصوت

```text
Task / Slice: T003 / A01
Reviewer / Date: Codex / 2026-11-11
Reviewed base: 91d264ae0a6b631d2354f5282770e272309d510f
Reviewed head: 24c710f06d8c3c757b1b6eb8dc028d3171f822e0
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — counts/format established, evaluation quality not accepted
```

## نطاق الفحص والقبول

فُحص السكربت والتقرير، إحصاءات جميع الحالات والمقاطع، عينات من التوقعات عبر الفئات، مولد الصوت المحلي، hashes كل ملفات الصوت، وتوافق التوقعات مع المواصفات وقاموس الصلاحيات. لا ادعاء بسماع تسجيلات بشرية أو تشغيل ASR/LLM. الأعداد 250 حالة و64 WAV والأعداد الموسومة holdout/critical صحيحة؛ لا تكفي هذه الأعداد لاستيفاء جودة T003.

## الملاحظات المطلوبة

1. **HIGH — `backend/tests/ai/fixtures/audio_manifest_60.json:7` و`tasks/results/T003.md:19`: الملفات نغمات وليست نطقًا للنصوص المرفقة.** مولد scratch `generate_t003_fixtures.py:496-521` يبني موجات sin/envelope من عدد الكلمات وhash معرّف المقطع، دون حروف/فونيمات أو محرك نطق. الدليل داخل التسليم نفسه: 64 ملفًا لها 55 SHA-256 فريدة فقط؛ AC-001 وAC-023 وAC-060 متطابقة رغم اختلاف transcripts جذريًا، وكذلك AC-004/AC-017. لا تصلح لتقييم نفي/سن/مبلغ عبر ASR. استبدلها بكلام مفهوم مطابق للنصوص من تسجيل مصطنع بإذن أو نطق محلي مجاني، مع توثيق المصدر وفحص استماع للعينة، وتغطية الضوضاء والصمت وفق SPEC:208. يمكن حفظ النغمات كعينات non-speech منفصلة مع توقع رفضها، ولا تحتسب ضمن ≥60 عينة نطق. إذا تعذر الحصول على الكلام، صرّح بـPARTIAL وعدد عينات الكلام المثبت فقط؛ لا تنتج أصواتًا شكلية لتحقيق العدد.

2. **HIGH — `backend/tests/ai/fixtures/evaluation_dataset_200.json:16`: الإجابات المرجعية تختلق مبالغ بلا مصدر.** TC-001 يطلب حشوًا بلا سعر، لكن expected_parameters.cost=800؛ TC-002 يتوقع 1200 دون ذكره. لا توجد preconditions أو قائمة أسعار مصطنعة تبرر القيم. ستعاقب المجموعة سلوك عدم اختلاق المال وتكافئ الاختلاق. راجع جميع الحالات: كل قيمة يجب أن تأتي من الطلب أو fixture سياق مستقل موثق؛ المفقود يؤدي لاستفهام/lookup معلن لا رقم مخترع. عرّف طبقة التوقعات وحقولها بوضوح بدل خلط أسماء حقول دلالية مع kwargs لأدوات التنفيذ دون عقد. لا تغيّر الحسابات أو خدمات المجال لتلائم هذه التوقعات.

3. **HIGH — `backend/tests/ai/fixtures/evaluation_dataset_200.json:2858` و`:2879` و`:5714` و`:5788`: توقعات تخالف الصلاحيات والتأكيد المعتمدين.** TC-119/TC-120 يتوقعان execute لقراءة مدفوعات/مصروفات العيادة بدور receptionist رغم غياب PAYMENT_READ وEXPENSE_READ في ROLE_PERMISSIONS. TC-244 لتحديث السن وTC-247 للحجز يتوقعان execute بلا مسودة/تأكيد، ولا precondition لتأكيد سابق. صححها وفق RBAC الحالي وD09 وعقد المسودة، وراجع باقي الحالات لمنع تثبيت bypass كنجاح. حالات جاهزية المسودة تحتاج هوية مريض/سياق وصلاحيات واضحة، وحالات التنفيذ المؤكد تحتاج دليل تأكيد معلوم في fixture؛ لا widening للصلاحيات أو إسقاط التأكيد لإرضاء corpus.

4. **MEDIUM — `tasks/scripts/verify_t003.py:95` ومجموعة النص كاملة: التغطية أقل من المطلوب رغم إعلان اكتمالها.** المقارنة تشمل 32 اسمًا فقط؛ aliases الثلاثة add_treatment وanalyze_medical_dictation وget_procedures_list غائبة، وكذلك get_subscription_info ضمن المسارات الإضافية الموثقة في T001. لا توجد حالات حالة-مسبقة قابلة للتنفيذ لتغير الصلاحية أو نفاد الحصة أو timeout أو replay/idempotency؛ عبارات أمنية يصف فيها المستخدم نفسه لا تمثل عزل tenant فعليًا. أضف mapping تغطية مرتبط بمتطلبات SPEC:205-208 وحالات صريحة ببيانات مصطنعة للحالة/الدور/العيادة والنتيجة، وعقود alias→canonical بما يحفظ الإذن والتأكيد. لا يلزم تشغيل integration أو inference داخل T003؛ المطلوب توقعات قابلة للتحقق لاحقًا. جمّد revision/splits المصححة قبل الإصلاحات التنفيذية وسجل أسباب تصحيح التوقعات؛ لا تعدل holdout لاحقًا لموافقة نتائج الموديل.

5. **MEDIUM — `tasks/scripts/verify_t003.py:81` و`:167` و`:191`: نجاح الفحص يتجاوز ما يتحقق منه فعليًا.** expected_parameters ليست ضمن required_fields، والصوت يفحص PCM فقط، والتقرير اختياري. أثبت المراجع أن main تعيد 0 وتعلن ALL CHECKS PASSED عند حذف expected_parameters من كل الحالات، أو عند فقد تقرير التسليم، أو عند استبدال كل قراءات WAV بصمت رقمي مدة ثانية. أضف schema/types للتوقعات، وفشلًا صريحًا للدليل المطلوب المفقود، وفحص تكرار hashes/تطابق manifest ومعايير provenance للصوت. ميّز فحص البنية عن مراجعة الكلام والتوقعات والخصوصية؛ عدّ holdout لا يثبت وحده سلامة تجميده. لا تطبع تأكيد zero real patients/spend كأنه نتيجة regex للمفاتيح، ولا تطلب ASR خارجيًا من أجل التحقق.

## التحقق المنفذ فعليًا

- `python3 docs/product/ai-assistant/tasks/scripts/verify_t003.py` — exit 0، أربع مجموعات فحص؛ هذه نتيجة السكربت لا قبول جودة المجموعة.
- `git bundle verify /home/ubuntu/dentix-t003-evaluation-dataset.bundle` و`git bundle list-heads /home/ubuntu/dentix-t003-evaluation-dataset.bundle` — exit 0؛ الحزمة تحمل 24c710f0.
- Python read-only للجرد وSHA-256 — exit 0؛ 250 حالة، 64 ملفًا، 55 hashes فريدة؛ مقارنة aliases أثبتت النواقص المذكورة. استخراج static enums/ROLE_PERMISSIONS بالـAST أثبت غياب إذني المدفوعات والمصروفات عن receptionist.
- تجارب معزولة في الذاكرة بـrunpy وpatch دون تعديل الملفات — exit 0 للأوامر التي تثبت العيب: السكربت أعاد 0 مع WAV صامت لكل ملف، ومع تقرير غائب، ومع توقعات parameters محذوفة. لا شبكة أو بيانات مرضى أو استدعاء مزود.
- `git diff --name-only 91d264ae 24c710f0 -- . ':!backend/tests/ai/fixtures/**' ':!docs/product/ai-assistant/tasks/scripts/verify_t003.py' ':!docs/product/ai-assistant/tasks/results/T003.md'` — exit 0 ومخرج فارغ؛ كل التغييرات في fixtures والسكربت والتقرير فقط.
- `git diff --check 91d264ae 24c710f0` — exit 0.

## الخطوة التالية

تعود T003 للتصحيح وإعادة التسليم مع head وbundle. إن تعذر الصوت الحقيقي المصطنع، سلّم تقدمًا PARTIAL صادقًا وفق البطاقة؛ لا تستبدله بنغمات منسوب إليها كلام. القبولان السابقان T001/T002 كما هما؛ profile الحساب ما زال PARTIAL. T004 تحتاج قبول T003 وإثبات Free/privacy الفعلي، وT005/T007 تحتاجان قبول T003 كذلك.

Next eligible task IDs: T006, T010 مستقلتان وفق التبعيات؛ لم تبدأ أي مهمة تالية تلقائيًا، ولا push/PR/merge/deploy.
