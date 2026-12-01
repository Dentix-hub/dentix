<!-- CLASSIFICATION: ACTIVE -->
# T014 — مراجعة سجل الحذف والتشفير المستقر

```text
Task / Slice: T014 / A03
Reviewer / Date: Codex / 2026-11-14
Reviewed execution base: 20fb6524b9e4fbae1de8e52253fd3ca0b9382efc
Reviewed execution head: 9fd005c75e648e393d3cfbb3f0f9d761fe321991
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a03 / feat/ai-assistant-a03-state
Reviewed planning head: 9c8953df0657653b0f204a4c02a6026770a6d33f
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — unapproved finite tombstone retention / INDEFINITE schema support
```

## تغطية القبول

أضيف جدول سجل حذف محدود بلا نص أو صوت، مع tenant/owner RLS وparent-tenant trigger وunique هوية المحادثة داخل المالك والعيادة، ودون FK أو cascade من المحادثة يمحو الشاهد. الترحيل خطي إضافي والـbootstrap/health مسجلان، ولا تعديل للترحيلات السابقة أو ledger أو مرضى. اختبارات الترحيل والعزل والحراس تمر.

AssistantContentEncryption يقرأ المفتاح المستقر من الإعدادات، ويرفض غيابه أو فساد تنسيقه بدل الاعتماد على مفتاح development عابر، ويرفض ciphertext غير صحيح أو مفتاحًا لا يفكه. التدوير يدعم المفاتيح السابقة دون plaintext fallback، ورسائل الأخطاء لا تتضمن مفتاحًا أو محتوى. store_assistant_message وstore_assistant_action_draft يشفران المحتوى قبل staging، وقراءة المسودة تتحقق من digest بعد فك التشفير. بقي EncryptedString وEncryptionManager التراثيان بسلوكهما السابق؛ تغيير استيرادات security.py لا يغير معناهما. لا API حفظ أو purger جديد.

اختبار التسليم المسمى restart يستبدل engine داخل العملية نفسها، فلا يعد وحده إثبات restart لعملية مستقلة. أكمل المراجع الدليل بأربع عمليات Python مستقلة تقرأ الصفوف الفعلية من PostgreSQL: المفتاح نفسه والتدوير ينجحان، والمفتاح الخطأ أو الغائب يفشل كما يجب، كما يرفض ciphertext المحرف ولا يظهر المفتاح أو المحتوى في stdout/stderr. لذلك لا توجد ملاحظة مانعة إضافية على التشفير ضمن النطاق المختبر؛ تبقى ملاحظة الاحتفاظ أدناه.

## الملاحظة المطلوبة

1. **MEDIUM — المخطط والخدمة يفرضان 365 يومًا ويمنعان حالة INDEFINITE المعتمدة في T006.** المواقع: `backend/models/assistant.py:75` و`:95`–`:96` و`:862`–`:865`؛ `backend/services/assistant_storage.py:204`؛ عمود expires_at غير القابل لـNULL في migration `7f8a9b0c1d2e`؛ وتوقعات الاختبار `backend/tests/test_assistant_deletion_records_and_encryption.py:182` و`:190`–`:192`.

   العقد المعتمد صريح في [T006.md](T006.md): §6، السطر 220، يطلب قبول expires_at=NULL (INDEFINITE) طالما لم يثبت فرض W_infra_backup وM_ops. §5 يترك tombstone_purge_allowed=False وTTL=INDEFINITE في الحالة الحالية. لا يوجد في التسليم دليل جديد يحسم نافذة النسخ أو هامش الفرض، أو قرار مالك يعتمد سنة. لكن ثابت DELETION_RECORD_RETENTION_DAYS=365 والمساعد يملآن expires_at بتاريخ محدود، والمخطط NOT NULL يجعل تمثيل الحالة الصحيحة مستحيلًا. الاختبار يثبت رقمًا مشتقًا من التنفيذ بدل العقد المستقل.

   أثبت المراجع على PostgreSQL14 وتحت الدور المقيد: record_conversation_deletion الافتراضي يحفظ تاريخ انتهاء محدودًا، ومحاولة إدخال شاهد expires_at=NULL تنتهي بـNotNullViolation / SQLSTATE 23502 للعمود expires_at. لا أدعي أن purger حاليًا يحذف الشواهد بعد سنة؛ لم يُبنَ بعد. العيب أن عقد التخزين الجديد ينشئ سياسة انتهاء غير معتمدة ولا يستطيع حمل وضع الاحتفاظ المطلوب، مما يمنع اعتماد T014 كما طُلب ويضلل منطق الاستعادة/التطهير اللاحق.

   **التصحيح:** اجعل expires_at يقبل NULL ويكون الافتراضي NULL/INDEFINITE ما دامت السياسة غير مثبتة، واحذف افتراض السنة من النموذج والخدمة ووصف الضمان. احفظ شرط صحة التاريخ عندما توجد قيمة معتمدة، دون اختراع مدة جديدة أو محرك purge ضمن البطاقة. راعِ ترقية قاعدة سبق إضافة جدول T014 لها وحفظ الشواهد القائمة؛ لا حذف أو تقصير احتفاظ أو تعديل migration سابق معتمد. استبدل توقعات 365 بالعقد المعتمد، وأضف regression يثبت التخزين والقراءة غير المحددين بعد حذف المحادثة وتحت RLS وعلى قاعدة فارغة وقائمة. لا تجعل expiry اختيارًا يعامل كإذن تطهير قبل بوابة W_infra/M_ops/Recovery Barrier في T036/T037.

## تحقق المراجع المنفذ فعليًا

- من A03: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_assistant_deletion_records_and_encryption.py backend/tests/test_assistant_request_runs_and_provider_windows_schema.py backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_migrations_lineage.py backend/tests/test_tenant_scope_verification.py backend/tests/test_rls_contract_parity.py backend/tests/test_rls_bypass_role_contract.py backend/tests/test_preflight_postgres_contract.py backend/tests/test_preflight_restore_write_gates.py backend/tests/test_preflight_global_release_rls.py backend/tests/test_commercial_rls_bypass_invariant.py backend/tests/test_clinical_charges_schema.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py backend/tests/test_ai_session_isolation.py backend/tests/unit/test_core.py` — **exit 0؛ 138 passed, 15 warnings، 0 failed/skipped**. PostgreSQL14 مؤقت على loopback ومنفذ عشوائي، TEST_DATABASE_URL محلي وDENTIX_REQUIRE_PG_TESTS=1 وPYTHONPATH الخاص بـA03، مع DATABASE_URL=sqlite:///:memory: للاستيراد ومتغيرات DB البديلة الموروثة مفرغة وHF_HUB_OFFLINE/TRANSFORMERS_OFFLINE مفعّلين. أوقف الحاضن المجموعة وحذف مجلدها في finally. سجل محلي مساعد: `/tmp/dentix-t014-codex-pytest-final.log`.
- محاولة pytest الأولى للمراجع انتهت بـ**exit 4 قبل تنفيذ الاختبارات** بسبب افتراض المسار backend/tests/test_core.py. عُثر بالبحث على backend/tests/unit/test_core.py ثم أُعيد التشغيل بالأمر الصحيح أعلاه. هذا خطأ مسار لدى المراجع وليس فشلًا جديدًا في كود التسليم، ولم تُحسب المحاولة نجاحًا.
- تجربة مستقلة على PostgreSQL14 آخر مؤقت بدور dentix_t014_restricted — **exit 1 إجماليًا بسبب ملاحظة INDEFINITE فقط**. نجح تخزين message/draft مشفرين، ثم نجحت أربع عمليات مستقلة: same-key وrotated-key مع المفتاح السابق، ورفض wrong-key وmissing-key لكلا النوعين. حالتا النجاح اختبرتا رفض token محرف أيضًا، ولم يظهر أي مفتاح اختبار أو النص المصطنع في مخرجات العمليات. بعد ذلك ثبت finite default ورفض SQL NULL بـ23502، وانتهى الحاضن بـAssertionError يسجل تعارض T006. المفاتيح ولدت وقت الاختبار ولم تحفظ في Git أو تطبع؛ لا مزود أو ASR أو DB مستضاف أو بيانات مرضى حقيقية. أوقف PostgreSQL وحذف مجلده في finally.
- Ruff عبر قائمة `.py` الفعلية من `git diff --name-only 20fb6524 HEAD` باستخدام `/home/ubuntu/dentix/.venv/bin/ruff check` — **exit 0 لكل الملفات الأربعة عشر**. `git diff --check 20fb6524 HEAD` — **exit 0**. جرد الترحيلات أعاد ملف 7f8a9b0c1d2e الجديد فقط؛ لا تعديل لترحيل سابق. لم يعدل المراجع runtime أو assertions لإخفاء الملاحظة.
- `git bundle verify /home/ubuntu/dentix-t014-a03-deletion-encryption.bundle` و`git bundle list-heads ...` — **exit 0**؛ التنفيذ 9fd005c7 كـHEAD وفرع A03، والتخطيط 9c8953df، بحزمة تاريخ كامل.
- على التخطيط: `git diff --exit-code 04cfaf0c HEAD -- backend/ai backend/alembic backend/models backend/schemas backend/services backend/core/security.py backend/scripts frontend` — **exit 0 ومخرج فارغ**. حالتا العمل نظيفتان قبل توثيق المراجعة؛ الفصل بين التنفيذ والتخطيط محفوظ.

## إعادة التسليم والحدود

صحح T014 فقط على فرع A03 القائم، ثم تقرير وhead وحزمة جديدة. حافظ على التشفير والتدوير والفشل المغلق والعزل وحراس T011–T013؛ لا تضع مفتاحًا حقيقيًا في التسليم. يستحسن تحويل دليل العملية المستقلة إلى regression دائم بدل الاكتفاء باسم restart لاختبار engine جديد، لكن الملاحظة المانعة الحالية هي عقد الاحتفاظ المحدد أعلاه. لا اعتماد لمفتاح تشغيل حي أو حذف شواهد أو إطلاق API من هذه المراجعة. T015 لا تبدأ قبل قبول T014؛ لا push/PR/merge/deploy.
