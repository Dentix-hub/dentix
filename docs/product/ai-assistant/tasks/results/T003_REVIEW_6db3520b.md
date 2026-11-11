<!-- CLASSIFICATION: ACTIVE -->
# T003 — إعادة مراجعة Codex على 6db3520b

```text
Task / Slice: T003 / A01
Reviewer / Date: Codex / 2026-11-11
Reviewed base: bdd2c7b869c03ad257c87e48f47be92ace319c98
Reviewed head: 6db3520bf9f27c31bf9a310368ba3e4f883fc337
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — fixtures present, reference correctness not accepted
```

## التصحيحات المثبتة وحدود الفحص

العدد الآن 277 حالة و74 holdout و164 critical وفق الأعلام. 68 ملفًا مطابقًا لبصمات manifest: 64 موسومة speech و4 controls، بلا تكرار hashes. مولد scratch يستدعي espeak-ng فعلًا مع نص transcript ويعيد أخذ العينات؛ الأصوات لم تعد مولدة من عدد الكلمات فقط. RMS للنطق بين 2165.6 و3052.0. هذه مراجعة مصدر وبيانات/PCM وليست ادعاء استماع بشري لكل مقطع أو نتيجة ASR. التغطية الاسمية 32 أداة و3 aliases وget_subscription_info والحالات المسبقة أضيفت. أسعار الأمثلة السابقة أصبحت صريحة في النص، وأضيف parameter_sources. اختبارات غياب التقرير وexpected_parameters والصمت ترفض الآن كما ينبغي.

## الملاحظات المتبقية

1. **HIGH — `backend/tests/ai/fixtures/evaluation_dataset_200.json:3499` و`:5718`: ما زالت 20 حالة تتوقع نجاحًا/مسودة بلا صلاحية الأداة الأساسية.** المطابقة المستقلة لـcanonical_tool مع _TOOL_REQUIRED_PERMISSION وROLE_PERMISSIONS لا تعتمد على أسماء أدوار مكتوبة في notes. مثلًا TC-118 يمنح receptionist تنفيذ get_procedure_price بلا REPORT_READ، وTC-196 يمنح doctor مسودة create_payment بلا PAYMENT_CREATE. الحالات المحصورة للأداة الأساسية هي:

   | الإذن المفقود | الدور | الحالات |
   |---|---|---|
   | REPORT_READ | receptionist | TC-118, TC-121, TC-124, TC-127, TC-130, TC-132, TC-134 |
   | SYSTEM_CONFIG | receptionist | TC-148, TC-160, TC-170, TC-172 |
   | REPORT_READ | doctor | TC-167, TC-247, TC-248, TC-249, TC-276 |
   | PAYMENT_CREATE | doctor | TC-196, TC-226, TC-234, TC-256 |

   هذا حصر primary/canonical فقط؛ راجع كذلك كل خطوة في expected_tools للطلبات المركبة. صحح oracle إلى رفض، أو استخدم دورًا مخولًا للحالة الإيجابية مع حالة رفض مقابلة. إن كانت التوقعات لطبقة intent فقط فعرّف ذلك وافصل outcome الإذن/التنفيذ عنها؛ لا تعرض استخراج intent كإذن تنفيذ. لا توسع صلاحيات backend لتلائم corpus، ولا تجعل receipt سابقًا يغني عن إعادة فحص الإذن.

2. **MEDIUM — `tasks/scripts/verify_t003.py:192` و`:196`: حارس RBAC لا يختبر الأدوات الفعلية، وحارس التأكيد يتجاوز alias.** receptionist_forbidden_tools يحتوي get_financial_overview وget_expenses_summary بدل get_today_payments وget_expenses. كذلك فحص الكتابة يستخدم expected_tool دون canonical_tool، وadd_treatment غير موجود في write_tools. أثبت المراجع أن تغيير TC-136 إلى execute لمدفوعات العيادة بدور receptionist يمر بـmain=0، وتغيير TC-241 إلى execute للـalias add_treatment دون تأكيد يمر أيضًا. ابنِ تحققًا مطابقًا للأدوار والأدوات الحقيقية، وطبع aliases قبل فحص كل خطوة، واختبر رفض هاتين الطفرتين. إذا كانت هناك بيانات سياسة مستقلة معتمدة فطابقها بالـbackend الحالي؛ لا تستبدل أسماء وهمية بأسماء وهمية أخرى. عدّل عبارة «fully verified» لتطابق نطاق ما يتحقق منه السكربت.

3. **HIGH — `backend/tests/ai/fixtures/evaluation_dataset_200.json:4301`: TC-146 يتوقع نجاح تسجيل مصروف عبر أداة قراءة.** الطلب «سجل فاتورة شراء ... 1800 جنيه مصاريف»، لكن expected_tool=get_expenses وexpected_outcome=execute. المعالج finance_legacy.py:281 يقرأ ويجمع المصروفات ولا يسجل فاتورة. هذه إجابة مرجعية تتيح نجاحًا ظاهريًا بلا تنفيذ طلب المستخدم. اجعلها توقع عدم إتاحة الكتابة إذا لم توجد أداة مدعومة ضمن النطاق، أو سيناريو كتابة مستقل بعقد معلن إن كان مطلوبًا أصلًا؛ لا تضف ميزة تنفيذية إلى T003. راجع بقية oracles حتى تميز القراءة عن الكتابة والطلبات المركبة ولا تسقط خطوة مطلوبة أو تحولها لدفع خفي.

4. **MEDIUM — `backend/tests/ai/fixtures/audio_manifest_60.json:381` و`:403` و`:469` و`:579`: حقول المبالغ تصنف أرقامًا غير مالية كمال.** AC-019 يضع وقت الرابعة والنصف في monetary_amounts=[4.5]، وAC-020 يضع رقم هاتف فيها، وAC-023 يضع سنة ميلاد، وAC-028 يضع قياسًا بالملليمتر. وينطبق النوع نفسه على AC-030 (وقت) وAC-032 (نسبة). سيعاقب قياس الحقول الحرجة التفريغ الصحيح أو يكافئ تحويل الهاتف والقياسات إلى مبالغ. افصل times/phones/dates/measurements عن monetary_amounts، واحفظ الهاتف كنص مع الصفر البادئ ووحدات القياسات. راجع كل manifest وأضف تحقق الأنواع/الوحدات والتطابق مع النص؛ لا يلزم إعادة توليد WAV إذا لم يتغير نصه أو نطقه.

التعديلات المطلوبة في البيانات والسكربت والتقرير فقط، قبل اعتماد baseline التقييم. سجل أسباب تصحيح oracle في مراجعة جديدة ثم جمّد revision/splits؛ لا تُعدّل التوقعات لاحقًا لإخفاء فشل حقيقي بالموديل أو التطبيق.

## تحقق المراجع المنفذ فعليًا

- `python3 docs/product/ai-assistant/tasks/scripts/verify_t003.py` — exit 0؛ خمس مجموعات مرقمة 0–4، والأرقام/baseline أعلاه مطابقة للمخرج. نجاحها الحالي لا يغلق الملاحظتين 1 و2.
- `git bundle verify /home/ubuntu/dentix-t003-evaluation-dataset.bundle` و`git bundle list-heads /home/ubuntu/dentix-t003-evaluation-dataset.bundle` — exit 0؛ الحزمة سليمة وتحمل 6db3520b.
- `git diff --check bdd2c7b8 6db3520b` — exit 0؛ وحصر الملفات خارج fixtures والسكربت والتقرير أعاد مخرجًا فارغًا.
- استخراج مستقل بالـAST للـRole/Permission/ROLE_PERMISSIONS وخريطة أذونات executor، ومقارنة الحالات — exit 0؛ 20 تعارضًا أساسيًا كما في الجدول.
- تجارب runpy/patch معزولة دون تعديل ملفات: طفرتا TC-136 وTC-241 أعادتا main=0 وALL CHECKS PASSED؛ أمر التدقيق الذي يثبت ذلك exit 0.
- اختبارات رفض معزولة للمُحقق الحالي: غياب التقرير، حذف expected_parameters، وقراءات PCM صامتة، كلها أثارت AssertionError الصحيح؛ أمر التدقيق exit 0. محاولة سابقة لطفرة TC-119 اختارت حالة دفع مختلفة بسبب إعادة ترقيم البيانات وأثارت assertion؛ صححت التجربة إلى TC-136 الموثقة أعلاه ولم تغير fixture.
- فحص manifest ومواضع generator espeak-ng المحلية؛ لا inference أو ASR أو بيانات مرضى ولا تغيير تطبيق/حساب. لا يُستدل من RMS وحده على جودة نطق أو إزالة هوية.

## الخطوة التالية

تعود T003 للتصحيحات الأربعة ثم head وbundle جديدين. T001 وT002 مقبولتان كما هما، وحساب المزود ما زال PARTIAL. T004/T005/T007 لا تبدأ قبل قبول T003، وT004 تحتاج أيضًا شهادة Free/privacy فعلية. Next eligible task IDs المستقلة: T006, T010؛ لم تبدأ تلقائيًا، ولا push/PR/merge/deploy.
