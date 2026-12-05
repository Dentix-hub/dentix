<!-- CLASSIFICATION: ACTIVE -->
# T008 — قبول حراس التنفيذ والتأكيد بعد التصحيح

```text
Task / Slice: T008 / A02
Reviewer / Date: Codex / 2026-11-12
Reviewed correction base: 5088632b3b746e6ee82b94c0278712463ecfc9d7
Original slice base: b3d82d61ae933770ba2fde83ddcc49d581f94ef0
Reviewed execution head: a1b67e62446a797e72d82219d287321dce3c15e3
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a02 / feat/ai-assistant-a02-contracts
Reviewed planning head: d1c2fcbc50c6afc8eeccd15f22d9a1a72690cf7d
Outcome: ACCEPTED — T008 server gates / catalog policy scope
Review / task status: DONE
```

## تغطية القبول وإغلاق الملاحظات

الملاحظتان المتبقيتان في [إعادة المراجعة السابقة](T008_REVIEW_8e896145.md) مغلقتان على head المحدد. متطلب التأكيد في executor يعتمد على confirmed is True فقط؛ لا يقرأ أي راية من معاملات الأداة. محاولات _confirmed والقيم truthy غير المنطقية ترفض على الأدوات الأصلية والـalias، والإشارة الخادمية الصحيحة لا تتجاوز حراس الصلاحية والخطة والإطلاق والرؤية.

غياب initdb الإلزامي أصبح يفشل السكربت بدل تخطي PostgreSQL وإعلان نجاحه. أضيفت assertions للمريض التابع لعيادة أخرى بالمعرف، وبالاسم عبر record_medical_note وalias add_treatment، وفحص عدم إنشاء Treatment له أو إضافة النص التجريبي إلى notes. الحالات الإيجابية للأداة والـalias تستدعي handlers الفعلية على PostgreSQL وتنجح للمريض المصرح به. إسناد اختبار الـskip صُحح إلى موضعه الفعلي.

وبضم ذلك إلى التصحيحات المثبتة في المراجعات السابقة، استوفى نطاق T008 اشتقاق سياسة الأدوات من catalog، ومصفوفة RBAC والأسماء القديمة، ورفض الأدوار المشوهة دون ترقيتها، واستعمال flags canonical، ورفض أخطاء الفحص المطلوبة، وفحص رؤية الطبيب، وتطبيق سياسة التأكيد في حدود التنفيذ القائمة. لا ملاحظات مانعة متبقية لقبول T008؛ لا يعني ذلك اكتمال الشريحة A02 أو اعتماد الإطلاق.

## تحقق المراجع المنفذ فعليًا

- في A02: `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/pytest backend/tests/test_ai_tool_rbac.py backend/ai/tests/test_tool_executor.py backend/ai/tests/test_confirmation.py backend/ai/tests/test_governance.py backend/ai/tests/test_governance_regression.py -p no:ddtrace -o addopts='' -q --disable-warnings` — exit 0؛ **49 passed, 15 warnings**. تشمل الحالات رفض payload flags والقيم غير المنطقية، وحراس الصلاحية/read-only/الرؤية مع confirmed=True، واختبارات مسار pending.
- في A02: `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/pytest backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_provider_integration_pr08.py backend/tests/ai/test_all_ai_services.py -p no:ddtrace -o addopts='' -q --disable-warnings` — exit 0؛ **20 passed, 1 skipped, 20 warnings**. الـskip في test_ai_provider_integration_pr08.py:685 لاشتراط TEST_DATABASE_URL لاختبار تزامن الحصة؛ لا نعده دليل تزامن ناجحًا.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/python docs/product/ai-assistant/tasks/scripts/verify_t008.py` — exit 0؛ المجموعات السبع والفحوص السلبية الثمانية، مع تنفيذ اختبارات PostgreSQL14 الوظيفية الـ11 فعلًا داخل مجموعة مؤقتة بمقبس Unix. نجحت حالات flags والرؤية بالاسم والمعرف والمنفذ والـalias والحالات الإيجابية؛ أوقفت المجموعة وحذف مجلدها بعد التشغيل.
- اختبار Python مستقل — exit 0: جرب رايات _confirmed بخمس قيم وقيم confirmed غير المنطقية على create_payment وadd_treatment_voice وadd_treatment؛ لم يصل شيء إلى handlers مع confirmed=False أو قيمة غير True. confirmed=True لم يتجاوز رفض الخطة. رُبط AIService._detect_confirmation الفعلي بـToolExecutor الفعلي وحد كتابة مصطنع: pending خادمي صحيح استدعى handler مرة واحدة، ثم مُسح pending ولم يكرره تأكيد ثانٍ. هذه تجربة حدود تحكم، بلا دفعة حقيقية أو مزود خارجي.
- تجربة subprocess مستقلة تشغل main الفعلي للـverifier مع إخفاء وجود initdb فقط — انتهى subprocess بـ**exit 1** وسبب MANDATORY AUDIT FAILED، دون رسالة اجتياز شاملة. اختبار المراجع الحاضن أكد هذه النتيجة بـexit 0؛ لم تُعدل ملفات التسليم أو assertions.
- Ruff على executor.py وtest_ai_tool_rbac.py وverify_t008.py — exit 0. `git diff --check 5088632b HEAD` — exit 0. فُحص diff التصحيح الفعلي؛ runtime اقتصر على تغيير شرط التأكيد، وبقية التغييرات اختبارات وسكربت ووثائق. لا migration أو CI change.
- `git bundle verify /home/ubuntu/dentix-t008-a02-rbac-policy.bundle` و`git bundle list-heads ...` — exit 0؛ الحزمة سليمة وتتضمن a1b67e62 للتنفيذ وd1c2fcbc للتخطيط. فحص فرع التخطيط مقابل 04cfaf0c في backend/ai وbackend/schemas وbackend/services وfrontend أعاد مخرجًا فارغًا؛ الفصل محفوظ.

## حدود القبول والخطوة التالية

اختبارات PostgreSQL المذكورة تثبت سلوك query/handler والعزل الوظيفي في الحالات المصطنعة المقاسة؛ إنشاء metadata وتشغيل الاختبارات بمالك الجداول لا يثبت سياسات RLS أو صلاحيات دور قاعدة الإنتاج. لا نرفع الـskip الخاص بالتزامن إلى PASS، ولا نحول نجاح الفحوص المستهدفة إلى full CI أو قبول أمني للإصدار الكامل.

الإشارة confirmed=True داخلية لمسار التأكيد القائم؛ التخزين الدائم للمسودات وربط التنفيذ بنسخة وتحدٍ وانتهاء وإيصال ذري وإعادة إرسال تبقى في A05 وفق بطاقاتها. كذلك paid_amount الخفي في مسار العلاج القديم له المعالجة المحددة في T027؛ لا يعطي قبول T008 إذن تشغيل تلك الآثار أو ادعاء اكتمالها. بوابات Free/privacy وASR والاحتفاظ التشغيلية لم تتغير، ولم يجر provider/ASR أو اتصال ببيانات مرضى حقيقية أو DB مستضاف.

Next eligible task IDs: T009, T010, T011 حسب تبعياتها؛ المقترح التالي T009 لاستكمال A02 قبل الانتقال للشرائح التالية. تابع نفس فرع التنفيذ وسجل base الفعلي، مع بقاء فرع التخطيط للوثائق. لا تبدأ تلقائيًا، ولا push/PR/merge/deploy.
