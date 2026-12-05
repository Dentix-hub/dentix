<!-- CLASSIFICATION: ACTIVE -->
# T003 — إعادة مراجعة Codex على f0bdfc3c

```text
Task / Slice: T003 / A01
Reviewer / Date: Codex / 2026-11-11
Reviewed base: fbd37d89b1525ca9d6c08d853b35212e460e0c4d
Reviewed head: f0bdfc3cd8abad9a0edb883c99d9cece319615ca
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — one verifier regression-test defect remains
```

## التصحيحات المثبتة

ملاحظات الجولة السابقة الأربع عولجت في البيانات والحارس: مطابقة مستقلة لمصفوفة ROLE_PERMISSIONS وخريطة executor بالـAST وجدت صفر مخالفة عبر الحالات الـ277 وكل expected_tools، مع تطبيع aliases. TC-146 أصبحت قراءة فعلية للمصروفات، والوسوم الصوتية الستة تفصل الوقت والهاتف والتاريخ والقياس عن المال. ملفات WAV لم تتغير في هذه الجولة؛ manifest يطابقها، و64 مقطع TTS و4 controls سليمة بنيويًا وببصمات فريدة وفق التحقق. لا ادعاء نتيجة ASR أو استماع بشري جديد.

## الملاحظة الوحيدة المانعة

**MEDIUM — `tasks/scripts/verify_t003.py:416` و`:426`: الاختباران السلبيان يلتقطان فشلهما ويعلنان نجاحًا كاذبًا.** في كل كتلة try، يستدعى validate_rbac_and_writes، ثم assert False عند عدم الرفض. إلا أن except AssertionError يلتقط أيضًا هذا assert False نفسه ويطبع PASSED. لذلك ينجح اختبار الطفرة سواء اكتشف الحارس المخالفة أم لم يكتشفها.

إثبات معزول: عوّض المراجع validate_rbac_and_writes بدالة no-op داخل globals للدالة main في الذاكرة فقط؛ main أعادت 0 واستمرت إلى ALL CHECKS PASSED، وطبعت مرتين سطورًا تبدأ PASSED وتتضمن الرسالة FAILED: Verifier did not reject. الحارس الفعلي يعمل للحالتين حاليًا، لكن اختبار الرجوع لا يستطيع كشف تعطله لاحقًا.

التصحيح محدود بالاختبارين، دون تغيير fixtures أو إضعاف assertions. افصل مسار عدم وقوع الاستثناء باستخدام try/except/else؛ يجب أن يرتفع الفشل خارج except الذي يلتقط استثناء الحارس:

```python
try:
    validate_rbac_and_writes(mutated_cases)
except AssertionError as exc:
    print(f"PASSED: rejected mutation: {exc}")
else:
    raise AssertionError("FAILED: mutation was accepted")
```

تحقق من الاتجاهين: الحارس الحقيقي يرفض كل طفرة فتنجح الفحوص، وعند تعطيله عمدًا داخل اختبار معزول يجب أن يفشل الاختبار/الأمر بكود غير صفري وألا يطبع نجاحًا. هذا لا يستلزم تشغيل موديل أو إعادة توليد صوت أو تعديل التطبيق.

## تحقق المراجع الفعلي

- `python3 docs/product/ai-assistant/tasks/scripts/verify_t003.py` — exit 0؛ الأقسام الستة 0–5 نجحت بالمنطق الحالي، مع العيب الموثق أعلاه.
- فحص Python مستقل read-only، باستخراج Role/Permission/ROLE_PERMISSIONS و_TOOL_REQUIRED_PERMISSION من المصدر بالـAST ثم فحص كل أداة في كل حالة — exit 0؛ صفر مخالفات.
- تجربة runpy/patch.dict داخل عملية Python فقط: تعطيل الحارس في الذاكرة مع التقاط stdout؛ ثبت main=0 ونجاح الاختبارين رغم تعطيله. أمر إثبات العيب نفسه exit 0 لأن assertions المراجع أكدت السلوك الخاطئ المتوقع.
- `git bundle verify /home/ubuntu/dentix-t003-evaluation-dataset.bundle` و`git bundle list-heads /home/ubuntu/dentix-t003-evaluation-dataset.bundle` — exit 0؛ الحزمة سليمة وتحمل f0bdfc3c.
- `git diff --check fbd37d89 f0bdfc3c` — exit 0؛ حصر الملفات خارج fixtures والسكربت والتقرير أعاد مخرجًا فارغًا. لا تعديل تنفيذي أو inference/ASR أو إرسال بيانات مرضى.

## الخطوة التالية

تصحيح العيب الواحد وإعادة التسليم بـhead وbundle جديدين. T001/T002 كما هما؛ profile الحساب PARTIAL. T004/T005/T007 ما زالت تنتظر قبول T003، وT004 تحتاج أيضًا إثبات Free/privacy الفعلي. Next eligible task IDs المستقلة: T006, T010؛ لم تبدأ تلقائيًا، ولا push/PR/merge/deploy.
