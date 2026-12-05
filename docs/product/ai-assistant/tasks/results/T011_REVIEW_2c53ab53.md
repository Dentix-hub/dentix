<!-- CLASSIFICATION: ACTIVE -->
# T011 — قبول مخطط المحادثات وعزل المالك بعد تصحيح حذف ORM

```text
Task / Slice: T011 / A03
Reviewer / Date: Codex / 2026-11-13
Reviewed correction base: dc2e06a520252a15a16b0492b71d65670674833b
Original task base: 4119828fb2abb2526fad6112c4e5ab90816997ac
Reviewed execution head: 2c53ab53f33e331d87b0b68a6faea57100343ee8
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a03 / feat/ai-assistant-a03-state
Reviewed planning head: 69677908266b4dcf388414ba4aae94d48b37f845
Outcome: ACCEPTED — T011 schema / ownership scope
Review / task status: DONE
```

## إغلاق الملاحظة وتغطية القبول

ملاحظة MEDIUM في [المراجعة السابقة](T011_REVIEW.md) مغلقة. التغيير التنفيذي الوحيد في التصحيح هو إضافة cascade="all, delete-orphan" لعلاقة AssistantConversation.messages مع إبقاء passive_deletes=True وFK المركب وON DELETE CASCADE. يحذف ORM الرسائل المحملة قبل الأب بدل تصفير مفاتيحها، ويفوض حذف الرسائل غير المحملة إلى قاعدة البيانات. لم تتغير RLS أو NOT NULL أو triggers أو migration أو خدمات المجال.

اختبار PostgreSQL الجديد يستعمل Sessions فعلية ودورًا مقيدًا، ويغطي loaded/unloaded والحذف الفعلي في جلسات مستقلة، مع قراءة إضافية بمالك قاعدة الاختبار تؤكد غياب الصفوف فعليًا لا مجرد إخفائها بـRLS. يبقى المالك الآخر ومحادثته ورسالته وسجلات Patient/User/Tenant/AILog موجودين. استخراج تجهيز الدور إلى helper لا يضعف assertions العزل القديمة. التقرير يسجل regression فاشلًا قبل تعديل النموذج؛ أعاد المراجع تجربة الفشل السابقة على التصحيح فنجحت الحالتان.

وبضم أدلة المراجعة السابقة والتشغيل الحالي، يستوفي نطاق T011: النموذجين والقيود وروابط العيادة والمالك والمريض، migration إضافيًا خطيًا، فحوص قاعدة فارغة وقائمة وdrift/lineage، وRLS للعيادة والمالك بدور غير مالك وNOBYPASSRLS، وحذف رسائل المحادثة دون حذف بيانات مجال معتمدة. لا API كتابة أو backfill أو تفعيل حفظ حي أو تغيير سجل مرضى/ledger.

Findings: لا ملاحظات مانعة متبقية ضمن نطاق T011.

## تحقق المراجع المنفذ فعليًا

- من A03: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_assistant_conversations_schema.py backend/tests/test_migrations_lineage.py backend/tests/test_rls_contract_parity.py backend/tests/test_tenant_scope_verification.py backend/tests/test_commercial_rls_bypass_invariant.py backend/tests/test_rls_bypass_role_contract.py backend/tests/test_preflight_global_release_rls.py backend/tests/test_preflight_postgres_contract.py backend/tests/test_clinical_charges_schema.py` — **exit 0؛ 62 passed, 15 warnings، 0 failed/skipped**. أنشأ حاضن المراجع PostgreSQL14 مؤقتًا بمقبس Unix، وضبط TEST_DATABASE_URL إلى تلك المجموعة وDENTIX_REQUIRE_PG_TESTS=1، مع DATABASE_URL=sqlite:///:memory: للاستيراد وPYTHONPATH الخاص بـA03. أنشأت fixtures المخطط مجموعتها المؤقتة أيضًا. ضُبط HF_HUB_OFFLINE وTRANSFORMERS_OFFLINE؛ أوقفت المجموعات بعد التشغيل. سجل محلي مساعد: `/tmp/dentix-t011-revision-codex-pytest.log`؛ لا اعتماد على بقائه بدل النتائج المسجلة هنا.
- تجربة مستقلة للنماذج وSession وbootstrap الفعلي على PostgreSQL14 مؤقت — **exit 0**. الدور review_fixed_user غير مالك وNOSUPERUSER/NOBYPASSRLS، مع سياق tenant=1/user=101. أنشأت المحادثات ورسائلها عبر ORM ثم حذفت محادثة بلا تحميل الرسائل وأخرى بعد list(conversation.messages). نجح commit في الحالتين؛ listener مستقل على before_cursor_execute لم ير أي UPDATE للرسائل أثناء الحذف، وقراءة SQL من اتصال جديد أكدت غياب صفوف الأب والطفل فعليًا. بقيت محادثة ورسالة user=102، وعيادتان وثلاثة مستخدمين ومريضان وAILog المصطنعة. لم تتغير ملفات المستودع أو سياسات RLS في التجربة، وأوقف PostgreSQL وحذف مجلده في finally. لا قاعدة مستضافة أو بيانات حقيقية أو provider/ASR.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/models/assistant.py backend/models/__init__.py backend/alembic/versions/4c5d6e7f8a9b_add_assistant_conversations_and_messages.py backend/scripts/preflight_migrations.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_tenant_scope_verification.py backend/tests/test_migrations_lineage.py backend/tests/test_clinical_charges_schema.py backend/tests/test_preflight_global_release_rls.py` — **exit 0**.
- `git diff --check dc2e06a5 HEAD` — **exit 0**. `git diff --exit-code dc2e06a5 HEAD -- backend/alembic backend/scripts/preflight_migrations.py backend/ai backend/services` — **exit 0 ومخرج فارغ**. لا تعديل للترحيل أو الحراس لتجاوز الرفض السابق، ولا assertions قديمة حُذفت لإخفاء فشل. لم أعد تشغيل حزمة T007–T009 المعلنة من Flash؛ كود تلك المسارات لم يتغير في التصحيح، ونتيجتها 38 PASS ليست تشغيلًا جديدًا للمراجع.
- `git bundle verify /home/ubuntu/dentix-t011-a03-conversation-storage.bundle` و`git bundle list-heads ...` — **exit 0**؛ التنفيذ 2c53ab53 والتخطيط 69677908، prerequisite 04cfaf0c. SHA-256 مطابق للتسليم: `c34be7a11eba71ccfab3aeec1b2614bcd10a11131e21d2c7b2619b7e1519b9e2`.
- على التخطيط: `git diff --exit-code 04cfaf0c HEAD -- backend/ai backend/alembic backend/models backend/schemas backend/services backend/scripts frontend` — **exit 0 ومخرج فارغ**. الوثائق المتزامنة مطابقة وحالتا العمل نظيفتان قبل تسجيل المراجعة. المراجع عدل وثائق المراجعة والحالة فقط.

## حدود القبول والخطوة التالية

القبول يخص T011 على head المحدد؛ لا يعني اكتمال A03 أو قبول إصدار أو تشغيل تخزين حي. RLS اختُبرت تحت دور مقيد بإعدادات جلسة مصطنعة صريحة، وليس مسار توثيق HTTP جديدًا. التشفير معد بنيويًا فقط؛ التشفير المستقر وربط API والوصول المرتبط بصلاحية المريض وسياسة الاحتفاظ والاستعادة في مهامها اللاحقة. بوابات Free/privacy وASR والاحتفاظ التشغيلية باقية، وقبول T007–T010 محفوظ. لا push/PR/merge/deploy.

Next eligible task IDs: T012 وT013 وفق تبعياتهما. المقترح التالي T012 فقط على فرع A03 القائم: مخزن المسودات وإيصالات التنفيذ والقيود، دون تشغيل writers. لا بدء تلقائي.
