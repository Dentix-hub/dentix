<!-- CLASSIFICATION: ACTIVE -->
# بروتوكول مراجعة Codex لمهام Flash

هذا تسليم دور مراجعة طلبه المالك؛ لا يمثل بدء مراجعة كود لم يكتب بعد.

## المدخلات المطلوبة

Task ID، بطاقة المهمة، commit الخطة المعتمدة، base/head SHA، diff خاص بالمهمة، evidence، والتبعيات المقبولة. إذا كان head تغير بعد التقرير، تعاد مطابقة الدليل ولا يورث pass بلا تحقق.

## عملية المراجعة

1. افحص diff الحقيقي وكل المسارات المتغيرة مع enough surrounding code؛ لا تكتفِ بتقرير Flash أو test names.
2. قابل كل acceptance criterion بالسلوك والدليل، ثم tenant/owner/visibility/RBAC، ثم clinical/finance integrity، ثم compatibility، failures/concurrency، ثم الاختبارات والصيانة.
3. راجع عدم تكرار قواعد الحساب أو commits داخل transaction، ودليل PostgreSQL للحالات المطلوبة، وكون provider/ASR evidence فعليًا مجانيًا عند ادعاء نجاحه.
4. شغّل أصغر تحقق يحسم الشك المعقول؛ لا تكرر full suite أو probe مجاني مكلف بالوقت دون حاجة. دون evidence كافٍ لا تصدر قبولًا على افتراض النجاح.
5. HIGH_RISK review تستعمل `dentix-code-review`؛ أبلغ findings بمكان وشدة وأثر وتصحيح محدد. لا تفوض المراجعة أو تعدّل الكود لتغطي ملاحظة دون طلب منفصل.

## النتيجة المكتوبة من Codex

```text
Task:
Reviewed base/head:
Outcome: ACCEPTED | CHANGES_REQUIRED | NEEDS_EVIDENCE
Acceptance coverage:
Findings: CRITICAL/HIGH/MEDIUM/LOW/NOTE + file:line + impact + correction
Checks actually run:
Residual risk / owner or live gates:
Next eligible task IDs:
```

`ACCEPTED` = معايير هذه المهمة فقط مستوفاة على head المحدد، وليس إتاحة الميزة كلها أو إذن دمج/نشر.
`CHANGES_REQUIRED` يعيد المهمة لنفس النطاق؛ `NEEDS_EVIDENCE` يمنع القبول حتى التحقق الناقص. تحديث LEDGER بقبول المهمة من المراجع فقط.

عند نهاية شريحة راجع cumulative diff للشريحة وتغطية كل بطاقاتها والتوافق، ثم ملف PR/مسار المالك عند تفويضه. المهام المقبولة محليًا لا تتجاوز بوابات CI/التشغيل/صاحب المنتج. المراجعة التراكمية الأقوى المطلوبة قبل main ما زالت لازمة.
