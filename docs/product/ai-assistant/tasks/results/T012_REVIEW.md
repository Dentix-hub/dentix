<!-- CLASSIFICATION: ACTIVE -->
# T012 — قبول مخزن المسودات وإيصالات التنفيذ

```text
Task / Slice: T012 / A03
Reviewer / Date: Codex / 2026-11-13
Reviewed execution base: a3b19813f56c14e1a9d573c93321550c25154815
Reviewed execution head: 2de7b92522bc9ef60729909361f03b17175eb99a
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a03 / feat/ai-assistant-a03-state
Reviewed planning head: b4e5aed30cd2d289ce37a616b329bef4a5e45cc0
Outcome: ACCEPTED — T012 schema / execution identity scope
Review / task status: DONE
```

## تغطية القبول

أضيف AssistantActionDraft وAssistantExecution وترحيل 5d6e7f8a9b0c خطي بعد 4c5d6e7f8a9b. المسودة مرتبطة بالمحادثة والعيادة والمالك عبر FK مركب، مع version/state/payload digest/expiry/dependency ومحتوى parameters معد للتشفير. قيود الفحوص والأسماء الفريدة تمنع قيم الهوية الفارغة والإصدارات غير الموجبة وانتهاء ما قبل الإنشاء وتكرار هوية إصدار المسودة. trigger dependency يرفض المرجع الذي لا يطابق العيادة والمالك.

إيصال التنفيذ منفصل عن النص الحواري ومعاملات المسودة، مع حقول محدودة لمرجع الكيان وكود نتيجة/خطأ. هوية التنفيذ (tenant, owner, action, draft_version) ومفتاح idempotency (tenant, owner, digest) مقيدان بـUNIQUE في قاعدة البيانات وليسا فحصًا اختياريًا في التطبيق. سباقا إدخال متزامنان باتصالين منفصلين ينتهيان بنجاح واحد وIntegrityError واحد لكل قيد. الإصدار والمالك المختلفان لا يصطدمان بهذه الهوية. اختبار السباق يثبت قيد DB؛ إثبات RLS يأتي من الاختبار المنفصل بدور مقيد، وليس من افتراض أن ضبط GUC تحت مالك القاعدة يثبت العزل.

مرجعا conversation/draft في الإيصال opaque ولا يفرضان FK يؤدي إلى حذف الإيصال أو تصفير tenant/owner. trigger insert/reference-change يتحقق من وجود المرجع والعيادة والمالك، ويطابق action/version عند وجود draft. بعد محو المصدر، يسمح تحديث state/outcome غير المرجعي باستكمال الإيصال. لا علاقة ORM من المحادثة أو المسودة تحذف AssistantExecution. حذف المحادثات مع الرسائل والمسودات loaded/unloaded يعمل ويحفظ الإيصالات وبيانات المجال.

سياسات tenant + restrictive owner على الجدولين وparent-tenant/ref triggers مسجلة في migration وbootstrap/health. تعديل IF NOT EXISTS لإنشاء دوال refs يمنع محاولة استبدال دالة يملكها دور النظام من دور التطبيق، وقد اجتازت عقود preflight بالأدوار الفعلية. التغييرات في اختبارات الرؤوس تضيف الرأس الجديد وتبقي السلسلة السابقة؛ لم يعدل أي migration سابق أو جدول مرضى/مال. لا writers أو API جديدة ضمن المهمة.

Findings: لا ملاحظات مانعة ضمن نطاق T012.

## تحقق المراجع المنفذ فعليًا

- من A03: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_migrations_lineage.py backend/tests/test_tenant_scope_verification.py backend/tests/test_rls_contract_parity.py backend/tests/test_rls_bypass_role_contract.py backend/tests/test_preflight_postgres_contract.py backend/tests/test_preflight_restore_write_gates.py backend/tests/test_preflight_global_release_rls.py backend/tests/test_commercial_rls_bypass_invariant.py backend/tests/test_clinical_charges_schema.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py backend/tests/test_ai_session_isolation.py` — **exit 0؛ 113 passed, 15 warnings، 0 failed/skipped**. شغّل حاضن المراجع PostgreSQL14 مؤقتًا على loopback ومنفذ عشوائي، وعيّن TEST_DATABASE_URL للمجموعة وDENTIX_REQUIRE_PG_TESTS=1 وPYTHONPATH الخاص بـA03، مع DATABASE_URL=sqlite:///:memory: للاستيراد وHF_HUB_OFFLINE/TRANSFORMERS_OFFLINE. أوقفت المجموعة وحذف مجلدها في finally. سجل محلي مساعد: `/tmp/dentix-t012-codex-pytest.log`.
- التشغيل السابق يشمل قاعدة فارغة وقاعدة بها بيانات اصطناعية وcheck_migration_drift؛ RLS لكل جدول بين عيادتين ومالكين داخل العيادة بدور dentix_t012_restricted غير مالك/NOBYPASSRLS؛ رفض مرجع محادثة أو dependency أو draft لا يطابق العيادة/المالك/الهوية؛ سباقي UNIQUE؛ وحذف loaded/unloaded مع بقاء الإيصال، بجانب ارتداد T011 والحراس والـpreflight. لم أكرر بوابات ناجحة على الكود نفسه بعد ذلك.
- تجربة PostgreSQL14 مستقلة بمقبس Unix ودور مقيد — **exit 0**. أنشأت محادثة ومسودة وإيصالًا عبر ORM؛ حذفت المسودة مباشرة، ثم حدّثت الإيصال إلى succeeded، ثم حذفت المحادثة. اتصال جديد أكد الغياب الفعلي للمصدر وبقاء الإيصال ونتيجته. جربت تكرار action/version بمفتاح مختلف ثم تكرار idempotency بمسمى action مختلف بعد المحو؛ رُفضا بـIntegrityError مع اسمي القيدين uq_assistant_executions_identity وuq_assistant_executions_idempotency تحديدًا. محاولة receipt خاص بالمالك 101 يشير إلى محادثة المالك 102 رُفضت بسبب Execution conversation tenant/owner mismatch. استعملت النماذج والـbootstrap الفعلية، دون تعديل runtime أو assertions أو تعطيل RLS، وأوقفت PostgreSQL وحذفت المجموعة في finally. لا DB مستضاف أو بيانات حقيقية أو provider/ASR.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/models/assistant.py backend/models/__init__.py backend/alembic/versions/5d6e7f8a9b0c_add_assistant_action_drafts_and_executions.py backend/scripts/preflight_migrations.py backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_tenant_scope_verification.py backend/tests/test_migrations_lineage.py backend/tests/test_clinical_charges_schema.py backend/tests/test_preflight_global_release_rls.py` — **exit 0**. `git diff --check a3b19813 HEAD` — **exit 0**. جرد diff للترحيلات أعاد ملف 5d6e7f8a9b0c الجديد فقط؛ لا تعديل لترحيل سابق.
- `git bundle verify /home/ubuntu/dentix-t012-a03-drafts-executions.bundle` و`git bundle list-heads ...` — **exit 0**؛ حزمة تاريخ كامل بمرجع HEAD التنفيذي 2de7b925. لا ندعي احتواءها على مرجع التخطيط؛ حزمة مراجعة Codex التالية تحفظ مرجعي التنفيذ والتخطيط معًا.
- على التخطيط: `git diff --exit-code 04cfaf0c HEAD -- backend/ai backend/alembic backend/models backend/schemas backend/services backend/scripts frontend` — **exit 0 ومخرج فارغ**. حالتا العمل نظيفتان قبل تسجيل المراجعة. المراجع عدل وثائق القبول والحالة فقط.

## حدود القبول والخطوة التالية

القبول خاص بتخزين T012 وقيوده على head المحدد. لا يثبت تنفيذ domain write ذري أو challenge/version confirmation أو منع التكرار عبر شبكة المزود؛ الربط التشغيلي في T021/T022 وبطاقات writers. parameters معدة للتشفير فقط، وغياب chat column في الإيصال لا يغني عن تنقيح القيم عند بناء الخدمة. التشفير المستقر والاحتفاظ وبوابات Free/privacy وASR والتشغيل الحي باقية دون تغيير؛ قبول T011 محفوظ. لا push/PR/merge/deploy أو قبول إصدار كامل.

Next eligible task IDs: T013 وT014 وفق تبعياتهما؛ المقترح التالي T013 فقط على فرع A03 القائم: request_runs وجدول سعة مزود إجمالي، دون استبدال AIQuotaService أو تعديل حصص العيادات التاريخية أو استدعاء مزود. لا بدء تلقائي.
