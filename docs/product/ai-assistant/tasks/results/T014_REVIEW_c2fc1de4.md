<!-- CLASSIFICATION: ACTIVE -->
# T014 — قبول سجل الحذف والتشفير المستقر بعد تصحيح INDEFINITE

```text
Task / Slice: T014 / A03
Reviewer / Date: Codex / 2026-11-14
Reviewed correction base: 4ecaf03b5bf5ca6e8ee28eedb3be98f18b477747
Original task base: 20fb6524b9e4fbae1de8e52253fd3ca0b9382efc
Reviewed execution head: c2fc1de478a085bbbc8e6e236775b538ab89b6c6
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a03 / feat/ai-assistant-a03-state
Reviewed planning head: f7d0ec5d4e913d20ed3996ab58cf2a830b09a841
Outcome: ACCEPTED — T014 encryption / minimal deletion-record storage scope
Review / task status: DONE
```

## إغلاق الملاحظة وتغطية القبول

ملاحظة MEDIUM في [المراجعة السابقة](T014_REVIEW.md) مغلقة. أزيل ثابت 365 ودالة اشتقاق موعد الانتهاء، وأصبح expires_at في النموذج وmigration يقبل NULL دون موعد افتراضي محدود. record_conversation_deletion يحفظ None كما هو، وقيد التاريخ يقبل INDEFINITE ويظل يرفض قيمة محدودة تسبق deleted_at. توقعات الاختبارات صُححت إلى عقد T006 §6 المستقل؛ هذا تصحيح للمتطلب السابق، وليس تخفيفًا للعزل أو إخفاء عيب.

يكشف health المخطط القديم ذي NOT NULL/القيد السابق، ويصلحه preflight بـDDL فقط ثم يعيد التحقق. لا DELETE أو UPDATE للصفوف في الإصلاح، ولا تغيير موعد سابق أو تقصير احتفاظ. اختبار الترقية والتجربة المستقلة يؤكدان بقاء الشواهد القائمة، وإمكانية إدخال NULL بعد الإصلاح. لا تعني القيم المحدودة التاريخية تصريحًا بالتطهير؛ بوابة T006/T036/T037 ما زالت هي الحاكمة.

أضيفت اختبارات subprocess فعلية للمفتاح نفسه والتدوير والمفتاح الخطأ والمفقود، بجانب roundtrip على PostgreSQL ومنع plaintext fallback وفحص عدم تسرب المفاتيح أو النص في مخرجات العمليات. لم يتغير كود التشفير في هذا التصحيح عن النسخة المفحوصة سابقًا. سجل الحذف ما زال محدودًا ومعزولًا بالعيادة والمالك، ويعيش بعد حذف المحادثة، وخاليًا من المحتوى والصوت. لا تعديل لخدمات المجال أو الحصص أو API أو purger.

Findings: لا ملاحظات مانعة متبقية ضمن نطاق T014.

## تحقق المراجع المنفذ فعليًا

- من A03: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_assistant_deletion_records_and_encryption.py backend/tests/test_assistant_request_runs_and_provider_windows_schema.py backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_migrations_lineage.py backend/tests/test_tenant_scope_verification.py backend/tests/test_rls_contract_parity.py backend/tests/test_rls_bypass_role_contract.py backend/tests/test_preflight_postgres_contract.py backend/tests/test_preflight_restore_write_gates.py backend/tests/test_preflight_global_release_rls.py backend/tests/test_commercial_rls_bypass_invariant.py backend/tests/test_clinical_charges_schema.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py backend/tests/test_ai_session_isolation.py backend/tests/unit/test_core.py` — **exit 0؛ 139 passed, 15 warnings، 0 failed/skipped**. حاضن PostgreSQL14 مؤقت على loopback ومنفذ عشوائي، TEST_DATABASE_URL للمجموعة وDENTIX_REQUIRE_PG_TESTS=1 وPYTHONPATH الخاص بـA03. DATABASE_URL=sqlite:///:memory: للاستيراد، ومتغيرات DB البديلة الموروثة مفرغة، وHF_HUB_OFFLINE/TRANSFORMERS_OFFLINE مفعّلان. أوقف الحاضن المجموعة وحذف مجلدها في finally. سجل محلي مساعد: `/tmp/dentix-t014-revision-codex-pytest.log`.
- تجربة PostgreSQL14 مستقلة بمقبس Unix — **exit 0**. أنشأت شاهدًا قديمًا مصطنعًا بتاريخ انتهاء في الماضي، والتقطت جميع أعمدته من قاعدة البيانات. أعدت قيد NOT NULL والقيد السابق داخل مجموعة الاختبار فقط، ففشل health، ثم نجح upgrade/health الإصلاحي. مقارنة الصف كاملًا من اتصال جديد قبل الإصلاح وبعده كانت متطابقة، حتى expires_at وtimestamps؛ لا محو أو تقصير. بعد ذلك أنشأ helper تحت دور dentix_t014_restricted شاهدًا افتراضيًا None، وحُذفت المحادثة عبر ORM، وأكد اتصال مستقل بقاء الشاهد NULL وغياب المحادثة فعليًا. محاولة تاريخ محدود غير صحيح ما زالت تُرفض باسم القيد ck_assistant_deletion_records_expiry_after_deleted. أوقف PostgreSQL وحذف مجلده في finally؛ لم تعدل التجربة ملفًا أو assertion أو بيانات حقيقية.
- Ruff عبر قائمة `.py` الفعلية من `git diff --name-only 20fb6524 HEAD` باستخدام `/home/ubuntu/dentix/.venv/bin/ruff check` — **exit 0 لكل الملفات الأربعة عشر**. `git diff --check 4ecaf03b HEAD` — **exit 0**. `git diff --exit-code 4ecaf03b HEAD -- backend/core/security.py backend/ai frontend` — **exit 0 ومخرج فارغ**. التعديل في schema/helper/preflight والاختبارات المطلوبة فقط؛ لم يمس revisions السابقة المقبولة. تعديل revision T014 يخص المرشح المحلي غير المنشور، مع إصلاح صريح للمخطط المحلي الذي سبق تطبيق نسخته السابقة عليه.
- `git bundle verify /home/ubuntu/dentix-t014-a03-deletion-encryption.bundle` و`git bundle list-heads ...` — **exit 0**؛ التاريخ كامل ويتضمن c2fc1de4 كـHEAD وفرع A03 وf7d0ec5d كفرع التخطيط.
- على التخطيط: `git diff --exit-code 04cfaf0c HEAD -- backend/ai backend/alembic backend/models backend/schemas backend/services backend/core/security.py backend/scripts frontend` — **exit 0 ومخرج فارغ**. CURRENT_STATE وLEDGER متطابقان بين الشجرتين وحالتا العمل نظيفتان قبل توثيق القبول. المراجع عدل وثائق المراجعة والحالة فقط؛ لا provider/ASR أو DB مستضاف أو مفاتيح حقيقية أو مرضى حقيقيون.

## حدود القبول والخطوة التالية

هذا قبول T014 على الرأس المحدد؛ لا يعتمد مفتاحًا حيًا أو دورة نسخ/تعافٍ أو حفظ محادثات حيًا. INDEFINITE يحفظ وضع T006 الحالي ولا يفتح بوابة purge. تفعيل حارس الاحتفاظ والاستعادة وتشغيله في T036/T037 ما زال مطلوبًا؛ مفاتيح العمليات الفرعية في الاختبارات مصطنعة وقت التشغيل فقط. صلاحية patient/owner وواجهات create/list/get/append/delete في T015، وليست مثبتة كـHTTP behavior من نجاح طبقة التخزين وحدها. قبول T011–T013 وبوابات Free/privacy وASR باقية؛ لا push/PR/merge/deploy.

Next eligible task: T015 على فرع A03 القائم. ابن API المالك وعزل المريض والحذف الآمن محليًا، دون إزالة بوابات التشغيل أو إضافة purge/writers أو مزود خارجي. لا بدء تلقائي.
