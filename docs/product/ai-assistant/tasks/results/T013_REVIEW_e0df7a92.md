<!-- CLASSIFICATION: ACTIVE -->
# T013 — قبول request runs وعزل إجمالي سعة المزوّد بعد التصحيح

```text
Task / Slice: T013 / A03
Reviewer / Date: Codex / 2026-11-14
Reviewed correction base: aff5431d09ce1d581e0de1f79bec3f74a211618b
Original task base: 4d9a27b18daed7239981791e5abe4796923243c5
Reviewed execution head: e0df7a92e311aaaaad0b7271592e0b2de6bd3994
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a03 / feat/ai-assistant-a03-state
Reviewed planning head: f6a758c1daf0ccdc737057115fe68285fa288bbb
Outcome: ACCEPTED — T013 storage / quota authority separation scope
Review / task status: DONE
```

## إغلاق الملاحظتين وتغطية القبول

الملاحظتان في [المراجعة السابقة](T013_REVIEW.md) مغلقتان على head المحدد. جدول assistant_provider_windows يملك الآن ENABLE/FORCE RLS دون policies سماح، مع سحب PUBLIC والمنح المباشر لغير أدوار النظام بعد GRANT ALL TABLES. دور التطبيق غير المالك يرفض SELECT/DML بالصلاحيات، والمالك NOBYPASSRLS لا يرى الصفوف ولا يستطيع INSERT بسبب FORCE RLS؛ دور النظام BYPASSRLS يقرأ ويكتب دون GUC bypass. health يرصد grant شاردًا أو policy غير متوقعة أو غياب FORCE RLS، وpreflight يصلح الانحراف ويعيد التحقق. العزل محدود بالجدول الجديد؛ لم يتحول إلى grant شامل لعيادات أو تجاوز RLS في خدماتها.

دالة request_run_refs تشترط فاعل الحجز المعلوم والمطابق عند تقديم reservation_id؛ المرجع الفارغ قبل الحجز ما زال مسموحًا. INSERT لمالكين مع حجز user_id=NULL وreference UPDATE إليه أو إلى مالك/عيادة أخرى ترفض، والمطابقة الصحيحة تنجح. بيانات الحجوزات التاريخية القابلة لـNULL والعدادات لم تُعدَّل. لم يعد IF NOT EXISTS وحده يثبت دالة قديمة: يُفحص تعريفها، ويكشف health التعريف القديم، ويستبدله مسار الإصلاح قبل نجاح الترقية. تجنُّب استبدال التعريف الصحيح يحفظ دعم اختلاف مالكي الدالة والجداول.

وبضم ذلك إلى الأدلة السابقة، استوفى نطاق T013 النموذجين والهوية الفريدة للنافذة والمراجع وRLS لـrequest_runs وفصل الجدول الإجمالي عن PII/tenant refs، دون تغيير سلطة AIQuotaService أو الحصص التاريخية أو إضافة route تكشف الإجمالي. لا provider gateway/pacer أو writers أو API جديدة. تعديل migration مقتصر على revision T013 المرشح محليًا، ولم يمس revisions السابقة المقبولة.

Findings: لا ملاحظات مانعة متبقية ضمن نطاق T013.

## تحقق المراجع المنفذ فعليًا

- من A03: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_assistant_request_runs_and_provider_windows_schema.py backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_migrations_lineage.py backend/tests/test_tenant_scope_verification.py backend/tests/test_rls_contract_parity.py backend/tests/test_rls_bypass_role_contract.py backend/tests/test_preflight_postgres_contract.py backend/tests/test_preflight_restore_write_gates.py backend/tests/test_preflight_global_release_rls.py backend/tests/test_commercial_rls_bypass_invariant.py backend/tests/test_clinical_charges_schema.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py backend/tests/test_ai_session_isolation.py` — **exit 0؛ 120 passed, 15 warnings، 0 failed/skipped**. أنشأ الحاضن PostgreSQL14 مؤقتًا على loopback ومنفذ عشوائي، وضبط TEST_DATABASE_URL للمجموعة وDENTIX_REQUIRE_PG_TESTS=1 وPYTHONPATH الخاص بـA03، مع DATABASE_URL=sqlite:///:memory: للاستيرادات. فُرغت متغيرات migration/owner/system/backup URL الموروثة قبل ضبط البيئة، وفُعّل HF_HUB_OFFLINE وTRANSFORMERS_OFFLINE. سجل محلي مساعد: `/tmp/dentix-t013-revision-codex-pytest.log`.
- بعد bootstrap قاعدة PostgreSQL المؤقتة إلى الرأس الجديد: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_ai_accounting_pr07.py` — **exit 0؛ 11 passed, 15 warnings، 0 skipped**. TEST_DATABASE_URL للقاعدة المرحّلة؛ لا نصف حالات هذا الملف التي تستعمل fixtures SQLite بأنها دليل PostgreSQL مستقل. سجل مساعد: `/tmp/dentix-t013-revision-codex-accounting.log`. لا تكرار لملف T013 في هذا التشغيل الثاني. أوقفت المجموعة وحذف مجلدها في finally.
- تجربة مستقلة على PostgreSQL14 آخر مؤقت — **exit 0**: بدأ bootstrap بزوج DATABASE_URL لتطبيق NOSUPERUSER/NOBYPASSRLS مالك للجداول وSYSTEM_DATABASE_URL لدور NOSUPERUSER/BYPASSRLS. بعد مسار preflight الفعلي، قرأ التطبيق صفر صفوف من الإجمالي، بينما قرأ دور النظام القيمة المصطنعة 321 وحدّثها. رفض ربط حجز user_id=NULL لكل من user=101 وuser=102 تحت دور التطبيق الفعلي. ثم استُعيد تعريف الدالة القديم المصطنع وأُسندت ملكيته إلى دور النظام مع بقاء request_runs مملوكًا للتطبيق: فشل health كما يجب، وأعاد run_alembic_upgrade=True بعد اكتشاف stale_null_actor وإصلاحه؛ مسار الإصلاح يعيد التحقق من التعريف قبل السماح بالنجاح. لا تعديل في ملفات التسليم؛ تغيير الدالة وملكيتها داخل مجموعة الاختبار فقط. أوقف PostgreSQL وحذف مجلده في finally؛ لا DB مستضاف أو بيانات حقيقية أو provider/ASR.
- الفحوص الجديدة في حزمة pytest تغطي كذلك دور تطبيق غير مالك مع رفض SELECT/INSERT/UPDATE/DELETE بعد تكرار sync، نجاح system read/write، انحراف GRANT ورفض health ثم إصلاحه، وowner app default-deny. اختبار الحجز يغطي INSERT وreference UPDATE والمطابقة الصحيحة وبقاء الحجز التاريخي NULL والعدادات، ثم إعادة تثبيت التعريف القديم وhealth/repair/رفضه بعد الإصلاح.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/models/assistant.py backend/models/__init__.py backend/alembic/versions/6e7f8a9b0c1d_add_assistant_request_runs_and_provider_windows.py backend/scripts/preflight_migrations.py backend/tests/test_assistant_request_runs_and_provider_windows_schema.py backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_tenant_scope_verification.py backend/tests/test_migrations_lineage.py backend/tests/test_clinical_charges_schema.py backend/tests/test_preflight_global_release_rls.py` — **exit 0**. `git diff --check aff5431d HEAD` — **exit 0**. `git diff --exit-code aff5431d HEAD -- backend/models backend/ai backend/services frontend` — **exit 0 ومخرج فارغ**. التعديل التنفيذي في migration المرشح وpreflight فقط؛ لا تخفيف assertions أو تغيير ledger.
- `git bundle verify /home/ubuntu/dentix-t013-a03-request-runs.bundle` و`git bundle list-heads ...` — **exit 0**؛ الحزمة تاريخ كامل وتتضمن e0df7a92 كـHEAD وفرع A03 وf6a758c1 كفرع التخطيط.
- على التخطيط: `git diff --exit-code 04cfaf0c HEAD -- backend/ai backend/alembic backend/models backend/schemas backend/services backend/scripts frontend` — **exit 0 ومخرج فارغ**. CURRENT_STATE وLEDGER متطابقان بين الشجرتين وحالتا العمل نظيفتان قبل تسجيل القبول. المراجع عدل وثائق المراجعة والحالة فقط.

## حدود القبول والخطوة التالية

هذا قبول تخزين T013 وعزله على الرأس المحدد، وليس قبول إطلاق أو محرك حجز سعة أو جودة مزود. يعتمد مسار النظام على role النظام المصرح له وفق إعداد المشروع؛ لا يعطي قبول الجدول إذن استعمال دوره لتجاوز عزل بيانات العيادات في مسارات المستخدم. الارتباط التشغيلي والحجز بين workers وتسوية الاستهلاك في T017–T019، ولا مصدر حصة عيادة بديل هنا. التشفير والاحتفاظ والاستعادة وبوابات Free/privacy وASR والتشغيل الحي باقية دون تغيير. قبول T011/T012 محفوظ؛ لا push/PR/merge/deploy.

Next eligible task: T014 فقط لاستكمال A03 على الفرع القائم: سجل حذف محدود وتشفير مستقر للمحتوى، دون keys في Git أو plaintext fallback أو تشغيل حفظ حي قبل بواباته. لا بدء تلقائي.
