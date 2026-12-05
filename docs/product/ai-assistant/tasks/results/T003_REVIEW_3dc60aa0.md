<!-- CLASSIFICATION: ACTIVE -->
# T003 — قبول Codex لمجموعة التقييم

```text
Task / Slice: T003 / A01
Reviewer / Date: Codex / 2026-11-11
Original task plan: bc17c16450e556ab519426d5a2819708f50066f9
Reviewed correction base: 37e3c160ba6331111b069f56a630526399e21a49
Reviewed head / frozen corpus revision: 3dc60aa0df9c4e3e0f344fd354342b7d94ee0744
Outcome: ACCEPTED
Review / task status: DONE
```

## تغطية القبول

قُبلت المخرجات ضمن نطاق تجهيز التقييم: 277 حالة نصية، 74 holdout و164 critical؛ تغطية الأدوات الـ32 والـaliases والمسار الإضافي والحالات المسبقة؛ و64 مقطع TTS محلي مصطنع و4 ضوابط صوتية مع manifest وبصمات وحقول رقمية منفصلة. قبول corpus لا يمثل نتيجة جودة موديل أو ASR أو اجتياز عتبة الإطلاق؛ هذه قياسات مهام لاحقة.

الملاحظات السابقة مغلقة على النسخة المحددة. المطابقة المستقلة لكل expected_tools مع الصلاحيات الحالية ثبتت في مراجعة f0bdfc3c ولم تتغير fixtures أو مصفوفة التحقق منذ ذلك الفحص. هذه الجولة عدلت try/except/else للاختبارين السلبيين فقط مع مراجع الوثيقة والـbase. فشل عدم اكتشاف الطفرة أصبح خارج except، فلا يتحول إلى نجاح زائف.

لا ملاحظات مانعة للقبول ضمن نطاق T003. تبقى ملفات المراجعات السابقة سجلًا تاريخيًا؛ هذا هو قرار القبول الحالي. رأس التقرير الذي يقول commit to be created وstdout السابق لا يحددان النسخة المقبولة؛ Git وتسليم المنفذ وإعادة التشغيل المستقلة يثبتان SHA أعلاه.

## التحقق الفعلي في هذه الجولة

- `python3 docs/product/ai-assistant/tasks/scripts/verify_t003.py` — exit 0؛ ست مجموعات 0–5، بما فيها رفض الطفرتين بالحارس الحقيقي.
- اختبار Python مستقل بعمليتي subprocess دون تعديل ملفات: تعطيل validate_rbac_and_writes داخل globals أعطى exit 1 عند طفرة TC-136، وتعطيل الرفض فقط عند طفرة TC-241 أعطى exit 1 عند الاختبار الثاني بعد اجتياز الأول. ثبت ظهور AssertionError المقصود وغياب ALL CHECKS PASSED في الحالتين. أمر اختبار الاتجاهين نفسه exit 0 بعد تأكيد النتائج الفعلية.
- `git bundle verify /home/ubuntu/dentix-t003-evaluation-dataset.bundle` و`git bundle list-heads /home/ubuntu/dentix-t003-evaluation-dataset.bundle` — exit 0؛ الحزمة سليمة وتتضمن 3dc60aa0.
- `git diff --check 37e3c160 3dc60aa0` — exit 0.
- `git diff --exit-code 37e3c160 3dc60aa0 -- backend frontend` — exit 0؛ لا تغيير fixtures أو تطبيق منذ المراجعة السابقة. فُحص diff السكربت والتقرير كاملًا.

## التجميد والبوابات المتبقية

مرجع corpus المقبول هو head أعلاه، مع حفظ splits وoracles وعدم تعديل holdout لموافقة إخفاق التطبيق أو الموديل. أي تصحيح بيانات لاحق يحتاج سببًا ودليلًا ومراجعة revision جديدة؛ نتيجة runtime فاشلة ليست سببًا لتغيير المتوقع الصحيح.

لم يتغير runtime ولم يشغل المراجع ASR/LLM أو يرسل بيانات مرضى. جودة النطق والتعرف والمعنى تقاس في T005 وما بعدها، ولا يستدل عليها من RMS وحده. حساب المزود ما زال PARTIAL وفق قبول تقرير T002؛ T004 لا تبدأ حتى إثبات Free/privacy الفعلي رغم استيفاء تبعياتها الاسمية الآن.

Next eligible task IDs: T005, T006, T007, T010. المقترح التالي T005 لاختبار جدوى ASR محلي على الموارد الموجودة وفق بطاقتها، دون ASR خارجي أو شراء موارد. لم تبدأ تلقائيًا، ولا push/PR/merge/deploy.
