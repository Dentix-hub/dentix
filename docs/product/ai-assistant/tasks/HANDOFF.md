<!-- CLASSIFICATION: ACTIVE -->
# عقد تسليم مهمة Flash

## قبل المهمة

- سجل task ID وcommit الخطة وcheckout التنفيذ وbase SHA. اقرأ AGENTS.md من checkout الفعلي ومدخلات البطاقة ذات الصلة.
- تابع نفس الشريحة/الفرع والعمل القائم؛ reconcile الفروع والسجل وPRs قبل implementation جديد. لا reset/clean ولا إسقاط تغييرات المستخدم.
- بطاقة مرتبطة بمهمة سابقة لا تبدأ قبل قبول Codex للدليل على head المعروف. سجل القبول ولا تفترضه من نجاح test أو كلام Flash.
- إذا اختلف اسم ملف أو مكانه فحدد البديل الحقيقي داخل النطاق ووثقه؛ تعارض قواعد المنتج أو schema/عقود حساسة أو نفاد متطلب مجاني يحتاج تقريرًا قبل تغييره، لا تخمينًا.
- حمل المهارة المتخصصة عند trigger: الأمان وعزل العيادات، migrations، verification، code review. لا تطلب صلاحيات جديدة لتجاوز نقص في اختبار أو حصة.

## داخل المهمة

- نفذ النتيجة المكتوبة فقط. أضف الملف الجديد المقترح عند الحاجة الفعلية؛ البطاقات لا تفرض scaffold فارغًا أو أسماء حزم إن كان existing module يفي بالغرض.
- اختبار regression يسبق إصلاح العيب بعد إعادة إنتاجه؛ التوقع مستقل عن implementation. لا تغيير assertions لتغطية عيب، ولا skip لإظهار pass.
- PostgreSQL فعلي للعزل والتزامن والمال وRLS. doubles للنقل الخارجي فقط في الاختبارات المناسبة، ولا تدل على جودة مزوّد أو صوت فعلي.
- تحقق مستهدف للمهمة؛ تستعمل ملفات الاختبار الموجودة بعد التثبت من وجودها. أي اسم اختبار جديد تذكره البطاقة مقترح للإضافة وليس test موجودًا أو منفذًا.
- full backend/frontend/build/design المحلي مرة واحدة في T040 بعد آخر تغيير runtime في A08؛ CI يظل مرجع أوامره. لا full suite في كل بطاقة ولا تشغيل live probes قبل إثبات Free/privacy.
- D25 ثابت: **صفر مصروفات إضافية**؛ لا خدمة مدفوعة أو trial مع التزام دفع أو رفع موارد، ولا حسابات متعددة للتحايل. لا إرسال مرضى أو صوت خام لمزوّد ASR خارجي.
- تحفظ clinical/finance writes قواعدها في خدمات المجال؛ preview/version/expiry/revalidation/idempotency لا تستبدلها UI hiding أو «نعم» نصية.

## عند التسليم

راجع diff فعليًا، وافصل unrelated changes، ثم احفظ checkpoint commit للمهمة أو حدد diff غير الملتبس إذا تعذر. local work بلا remote يحتاج bundle متحقق منه؛ لا push/PR دون تفويض.
حدّث نتيجة المهمة إلى READY_FOR_REVIEW فقط إن استوفت معاييرها وأوامر التحقق انتهت فعلًا. خلاف ذلك PARTIAL/BLOCKED مع المتطلب الناقص، ولا تحوّل نتيجة placeholder إلى DONE.
اكتب الدليل المنقح في `docs/product/ai-assistant/tasks/results/Txxx.md` في checkout الذي يملك التغيير، أو مسار artifact ثابت مرتبط به إذا كان التقرير لا يخص الكود بعد. المرجع يشمل head؛ لا تُنشأ نتائج قبل التنفيذ.

```text
Task / Slice:
Plan commit / Target checkout:
Base SHA / Head SHA:
Status: READY_FOR_REVIEW | PARTIAL | BLOCKED
Changed files and reason:
Acceptance criteria: each item + evidence
Verification: exact command, real exit code, pass/fail/skip counts and reasons
Synthetic repro / manual path:
Preserved behavior and remaining risks:
Bundle path + verify result, or authorized remote ref:
Reviewer: pending Codex review
Next task: do not execute automatically
```

اقتبس logs منقحة فقط؛ لا secrets أو قيم `.env` أو محتوى مرضى. أوامر لم تنفذ توسم NOT_RUN وسببها.
توقف بعد التسليم. تصحيح ملاحظات Codex يبقى تحت نفس المهمة وبـhead جديد، ثم تسليم جديد؛ لا تعدّل سجل المراجع لإعطاء نفسك قبولًا.

## حدود المراجع والمالك

Codex يراجع task diff ويدقق evidence، والمالك يحتفظ بقرار staging والدمج/التفعيل. عند تفويض فتح PR ينتهي التنفيذ فور إبلاغ الرابط؛ لا polling CI ولا merge ذاتي.
خطأ سببه baseline يوثق منفصلًا، ويصلح داخل البطاقة فقط إن كان ضمن هدفها؛ لا scope expansion صامت.
