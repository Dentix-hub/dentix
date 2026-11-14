<!-- CLASSIFICATION: ACTIVE -->
# T013 — مراجعة request runs وصلاحيات سعة المزوّد الإجمالية

```text
Task / Slice: T013 / A03
Reviewer / Date: Codex / 2026-11-14
Reviewed execution base: 4d9a27b18daed7239981791e5abe4796923243c5
Reviewed execution head: f0818f08c99292e5561cddfd72a01d9cb99661f7
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a03 / feat/ai-assistant-a03-state
Reviewed planning head: 966d4411404a778bf97aee86cd20992d1f2dac07
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — system table runtime privileges / unknown reservation actor
```

## تغطية القبول

النموذجان والترحيل الإضافي الخطي موجودان، وهوية نافذة المزود فريدة حسب profile/limit-group/kind/start. الجدول الإجمالي لا يحتوي tenant/user أو نصوص محادثات، وrequest_runs يملك tenant/owner وقيود حالات وعدّادات ومراجع وحياة تشخيصية معدة للانتهاء. تغييرات bootstrap/health تسجل سياسات RLS وtriggers، ولا تعديل في AIQuotaService أو جداول الحصص التاريخية أو APIs أو provider calls. فحوص قاعدة فارغة وقائمة وdrift/lineage، والعزل بين العيادات والمالكين للأدوار المجهزة في الاختبار، تمر.

لكن رفض الدور الاختباري المصطنع لجدول النظام لا يثبت رفض دور التطبيق الذي يمر عبر تجهيز الصلاحيات الفعلي. كذلك شرط ربط الحجز يعامل المالك المجهول كأنه يطابق أي مالك؛ لذلك لم يستوفِ التسليم حصر الجدول النظامي وربط الفاعل المطلوبين.

## الملاحظات المطلوبة

1. **HIGH — REVOKE من PUBLIC لا يعزل جدول النظام بعد مزامنة صلاحيات التشغيل الفعلية.** المواقع: `backend/alembic/versions/6e7f8a9b0c1d_add_assistant_request_runs_and_provider_windows.py:225`، و`backend/scripts/preflight_migrations.py:843`–`:845` مع مسار `_sync_postgresql_runtime_privileges` في `:1664`–`:1669`. هذا المسار القائم يمنح DATABASE_URL وSYSTEM_DATABASE_URL صلاحيات على ALL TABLES، ومنها الجدول الجديد الذي لا يملك RLS. سحب PUBLIC لا يسحب المنح الصريح للدور، ولا يفرض حدًا على مالك الجدول. الخلل ناتج من تفاعل الجدول النظامي الجديد مع آلية التجهيز القائمة؛ لا نطلب إعادة هيكلة صلاحيات كل الجداول القديمة.

   أثبتت تجربة PostgreSQL14 مستقلة ذلك بعد `run_alembic_upgrade()` الفعلي: migration/system URL لمالك المجموعة المؤقتة، وDATABASE_URL لدور LOGIN مختلف غير مالك وNOSUPERUSER/NOBYPASSRLS. قرأ دور التطبيق، مع tenant=1/user=101، actual_requests=123 من نافذة السعة المشتركة. لم يمنح المراجع الجدول لذلك الدور يدويًا؛ المنح جاء من مسار preflight نفسه. الاختبار في `test_assistant_request_runs_and_provider_windows_schema.py:297`–`:316` يستبعد منح provider_windows عمدًا لدور اختبار جديد لا يمر بمزامنة runtime، فلا يغطي الخلل. لا ندعي وجود route HTTP تكشف البيانات حاليًا؛ العيب في حد صلاحيات التخزين النظامي المطلوب قبل بناء خدماته.

   **التصحيح:** احصر قراءة/تعديل الجدول في مسار النظام المصرح له، مع ضمان استمرار المنع بعد bootstrap/upgrade ومزامنة runtime المتكررة. اختر سياسة/ملكية/منحًا متوافقًا مع أدوار المشروع، دون bypass تطبيقي قائم على GUC أو منح شامل للمستخدمين. اختبر DATABASE_URL وSYSTEM_DATABASE_URL الفعليين بدل دور لم يُمنح الجدول أصلًا، مع حالة نجاح لدور النظام ورفض لدور التطبيق العادي وحالات الملكية التي يدعمها bootstrap. أضف تحقق health/privilege مناسبًا كي لا تعود الإتاحة من GRANT ALL TABLES.

2. **MEDIUM — قبول reservation.user_id=NULL يسمح بنسب الحجز نفسه إلى مالكين مختلفين.** المواقع: trigger في migration `:324`–`:329` ونسخته في `backend/scripts/preflight_migrations.py:762`–`:767`. الشرط `(r.user_id IS NULL OR r.user_id = NEW.owner_user_id)` يعامل غياب دليل الفاعل كإذن لأي مالك داخل العيادة. AIReservation.user_id قابل لـNULL في النموذج القائم ويستعمل ON DELETE SET NULL؛ هذا لا يثبت أن المستخدم الحالي هو صاحب الحجز.

   في المجموعة المصطنعة نفسها، أضفت حجزًا تاريخيًا صالحًا user_id=NULL دون تغيير عدادات الحصة، ثم أدخلت طلبًا تحت سياق user=101 وآخر تحت user=102 يشيران إلى ذلك الحجز؛ نجح commit لكليهما، وأكد اتصال مستقل المالكين [101,102]. الاختبارات الحالية ترفض مالكًا معلومًا مخالفًا، لكنها لا تغطي الفاعل المجهول. لا أدعي أن counters تغيرت بالفعل؛ العيب هو فقدان صحة نسبة telemetry/dispatch إلى actor التي تتطلبها بطاقة الربط.

   **التصحيح:** عند تقديم ai_reservation_id غير فارغ، ارفض المرجع إذا لم يثبت تطابق فاعله مع owner_user_id. اترك AIReservation التاريخي القابل لـNULL كما هو ولا تنسبه لمستخدم أو تعدّل ledger لإرضاء الربط. يمكن بقاء مرجع request_run فارغًا قبل وجود حجز موثوق وفق دورة الحياة. أضف INSERT وreference-UPDATE negatives للفاعل NULL، وحالات known matching/known wrong/cross-tenant، مع إثبات سلامة السجلات القديمة. وحّد التصحيح في migration/مسار الترقية وbootstrap؛ لا تترك IF NOT EXISTS يحافظ على تعريف trigger function القديم في قاعدة سبق ترقيتها محليًا.

## تحقق المراجع المنفذ فعليًا

- من A03: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_assistant_request_runs_and_provider_windows_schema.py backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_migrations_lineage.py backend/tests/test_tenant_scope_verification.py backend/tests/test_rls_contract_parity.py backend/tests/test_rls_bypass_role_contract.py backend/tests/test_preflight_postgres_contract.py backend/tests/test_preflight_restore_write_gates.py backend/tests/test_preflight_global_release_rls.py backend/tests/test_commercial_rls_bypass_invariant.py backend/tests/test_clinical_charges_schema.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py backend/tests/test_ai_session_isolation.py` — **exit 0؛ 118 passed, 15 warnings، 0 failed/skipped**. عنقود PostgreSQL14 مؤقت على loopback ومنفذ عشوائي، TEST_DATABASE_URL محلي وDENTIX_REQUIRE_PG_TESTS=1 وPYTHONPATH الخاص بـA03. فُرغت متغيرات migration/system/backup URL الموروثة قبل ضبط بيئة الاختبار؛ DATABASE_URL للاستيراد SQLite، وHF_HUB_OFFLINE/TRANSFORMERS_OFFLINE مفعّلان. سجل مساعد: `/tmp/dentix-t013-codex-pytest.log`.
- بعد bootstrap قاعدة الاختبار إلى الرأس الجديد، تشغيل ثانٍ بـpytest والخيارات نفسها لملفي `test_assistant_request_runs_and_provider_windows_schema.py` و`test_ai_accounting_pr07.py` — **exit 0؛ 16 passed, 15 warnings، 0 skipped**. هذه 11 حالة PR-07 مع 5 حالات T013 تكررت ضمن حاضن التحقق، وليست 16 حالة محاسبة جديدة أو عددًا فريدًا إضافيًا إلى 118. TEST_DATABASE_URL كان للمجموعة المرحّلة؛ لا نصف اختبارات PR-07 التي تستعمل fixtures SQLite بأنها إثبات PostgreSQL مستقل. سجل مساعد: `/tmp/dentix-t013-codex-accounting.log`. أوقفت المجموعة وحذفت مجلدها بعد التشغيل.
- تجربة مستقلة للملاحظتين على PostgreSQL14 آخر مؤقت، بالنماذج والـpreflight الفعليين — **exit 1 مقصود؛ الشرطان المتوقعان للمنع لم يتحققا**. نجح preflight، ثم نجحت القراءة من دور التطبيق العادي، ثم نجح ربط حجز NULL بمالكين، وانتهى حاضن التجربة بـAssertionError يلخص الحالتين. أوقف PostgreSQL في finally وحذف مجلده. لا تغيير في ملفات التطبيق أو assertions أو سياسات RLS بواسطة المراجع، ولا DB مستضاف أو بيانات مرضى حقيقية أو provider/ASR.
- Ruff على assistant.py وmodels/__init__.py وmigration الجديد وpreflight وملف اختبار T013 وبقية ملفات الاختبارات المتأثرة المعلنة — **exit 0**. الأمر الفعلي: `/home/ubuntu/dentix/.venv/bin/ruff check backend/models/assistant.py backend/models/__init__.py backend/alembic/versions/6e7f8a9b0c1d_add_assistant_request_runs_and_provider_windows.py backend/scripts/preflight_migrations.py backend/tests/test_assistant_request_runs_and_provider_windows_schema.py backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_tenant_scope_verification.py backend/tests/test_migrations_lineage.py backend/tests/test_clinical_charges_schema.py backend/tests/test_preflight_global_release_rls.py`. `git diff --check 4d9a27b1 HEAD` — **exit 0**. تغييرات رؤوس الاختبارات تحفظ lineage ولا تخفي فشلًا؛ فُحص diff التنفيذ والاختبارات والترحيل.
- `git bundle verify /home/ubuntu/dentix-t013-a03-request-runs.bundle` و`git bundle list-heads ...` — **exit 0**؛ الحزمة تاريخ كامل بمرجع HEAD التنفيذي f0818f08 فقط. حزمة مراجعة Codex التالية تحفظ مرجعي التنفيذ والتخطيط معًا.
- على التخطيط: `git diff --exit-code 04cfaf0c HEAD -- backend/ai backend/alembic backend/models backend/schemas backend/services backend/scripts frontend` — **exit 0 ومخرج فارغ**. فرع A02 محفوظ عند 4119828f، وحالتا العمل نظيفتان قبل تسجيل المراجعة. لا runtime تعديل من المراجع.

## إعادة التسليم والحدود

صحح T013 فقط على فرع A03 القائم، مع regressions سابقة للإصلاح ثم head وتقرير وحزمة جديدة. قبول T011/T012 والحصص التاريخية محفوظ؛ لا بناء gateway/pacer أو API ضمن التصحيح. T014 مؤهلة وفق تبعياتها لكن لا تبدأ تلقائيًا؛ الأولوية إغلاق T013. بوابات Free/privacy وASR والتشفير/الاحتفاظ والتشغيل الحي لم تتغير. لا push/PR/merge/deploy.
