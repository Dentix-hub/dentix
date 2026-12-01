<!-- CLASSIFICATION: ACTIVE -->
# T011 — مراجعة مخطط المحادثات والرسائل وعزل المالك

```text
Task / Slice: T011 / A03
Reviewer / Date: Codex / 2026-11-13
Reviewed execution base: 4119828fb2abb2526fad6112c4e5ab90816997ac
Reviewed execution head: 9de4cbca09b474dae21acb9ecb2a1a7d6060d8b4
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a03 / feat/ai-assistant-a03-state
Reviewed planning head: 48c354b0c81fb6dda20ba804132ad27c1bf0ad28
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — loaded ORM conversation deletion
```

## تغطية القبول

الكيانان والترحيل الإضافي الخطي موجودان، مع tenant_id إلزامي ومالك للمحادثة، وقيود kind/patient وversion/expiry، وربط الرسالة بالمحادثة والعيادة عبر FK مركب. سياسات PostgreSQL تفرض العيادة مع سياسة مالك restrictive للمحادثة وللرسائل عبر المحادثة الأم. لا API كتابة أو backfill أو تغيير مرضى/ledger أو تعديل ترحيل سابق. مسار bootstrap ومسار ترقية قاعدة قائمة يجتازان health/drift، وحراس parent-tenant للمالك والمريض موجودة.

اختبارات العزل تختبر الدور المقيد فعلًا وليس مالك الجداول، وتثبت القراءة المعزولة بين عيادتين وبين مالكين داخل العيادة، ورفض إدخال محادثة أو رسالة لمالك آخر وفشل الإتاحة عند غياب GUCs. التجربة المستقلة للمراجع أثبتت أيضًا نجاح ORM insert/update والحذف عندما تكون علاقة messages غير محملة، مع حذف الرسالة فعليًا من قاعدة البيانات. يبقى خلل العلاقة عند تحميل الرسائل كما يلي.

## الملاحظة المطلوبة

1. **MEDIUM — حذف المحادثة عبر ORM يفشل إذا سبق تحميل رسائلها.** الموقع: `backend/models/assistant.py:140`–`:148`، وتغطية الحذف الحالية في `backend/tests/test_assistant_conversations_schema.py:706`–`:721`. علاقة messages تعتمد `passive_deletes=True` دون delete cascade في إعداد ORM؛ هذا يترك SQLAlchemy يفصل الأطفال المحملين بتحديث مفاتيحهم إلى NULL بدل الاعتماد على ON DELETE CASCADE. في PostgreSQL14 مصطنع، بدور غير مالك وNOSUPERUSER/NOBYPASSRLS مع tenant=1/user=101، نجح إنشاء المحادثة ورسالتها وتحديثها والحذف مع علاقة غير محملة. أنشأت زوجًا جديدًا ثم نفذت `list(conversation.messages)` و`session.delete(conversation); session.commit()`؛ انتهى بـProgrammingError / InsufficientPrivilege على assistant_messages. الـSQL الصادر كان:

   ```sql
   UPDATE assistant_messages
   SET conversation_id = NULL, tenant_id = NULL, updated_at = ...
   WHERE assistant_messages.id = ...;
   ```

   هذا ليس رفضًا لمالك غير مخول؛ الدور نفسه نجح في الحالات الإيجابية، والصفان يخصانه. السلوك يعتمد على حالة تحميل العلاقة ويمنع محو المحادثة ورسائلها عبر نماذج ORM المضافة. سياسة RLS تعمل بصورة صحيحة حين ترفض تصفير tenant_id؛ لا تُخففها لعلاج الخطأ. اختبار SQL المباشر يترك المسار المعيب دون تغطية، لذلك لا تكفي نتيجة 61 PASS لإغلاق معيار دورة حياة البيانات.

   **التصحيح:** اضبط علاقة ORM لتتوافق مع FK/cascade القائمين، بحيث ينجح حذف المالك لمحادثته سواء كانت الرسائل loaded أو unloaded، دون تحديث مفاتيحها إلى NULL. يمكن استخدام تفويض الحذف كاملًا لقاعدة البيانات (`passive_deletes="all"`) أو إعداد ORM cascade متوافق بعد إثباته. أضف regression على PostgreSQL بالدور المقيد لكلتا الحالتين، وافحص الحذف الفعلي من جلسة مستقلة، وبقاء رسائل مالك آخر وPatient/User/Tenant/AILog دون تغيير. احتفظ بـNOT NULL وFK المركب وRLS وtriggers؛ لا حاجة لمسار API أو تعطيل سياسات أو تغيير بيانات مجال لمعالجة هذه الملاحظة.

## تحقق المراجع المنفذ فعليًا

- تشغيل pytest المستهدف من A03 باستخدام `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_assistant_conversations_schema.py backend/tests/test_migrations_lineage.py backend/tests/test_rls_contract_parity.py backend/tests/test_tenant_scope_verification.py backend/tests/test_commercial_rls_bypass_invariant.py backend/tests/test_rls_bypass_role_contract.py backend/tests/test_preflight_global_release_rls.py backend/tests/test_preflight_postgres_contract.py backend/tests/test_clinical_charges_schema.py` — **exit 0؛ 61 passed, 15 warnings، 0 failed/skipped**. شغّل حاضن المراجع PostgreSQL14 مؤقتًا بمقبس Unix، وضبط TEST_DATABASE_URL إلى المجموعة المؤقتة وDENTIX_REQUIRE_PG_TESTS=1 وPYTHONPATH الخاص بـA03؛ بقي DATABASE_URL للاستيرادات sqlite:///:memory: قبل أن تعين fixtures قواعدها. اختبارات المخطط أنشأت مجموعتها المؤقتة الخاصة أيضًا؛ لا قاعدة مستضافة. استعمل HF_HUB_OFFLINE وTRANSFORMERS_OFFLINE في هذا التشغيل. سجل الخروج المحلي: `/tmp/dentix-t011-codex-pytest.log`، وليس اعتمادًا على بقاء هذا الملف لإثبات القبول.
- تجربة ORM مستقلة باستخدام Session والنماذج الحقيقية وbootstrap الحقيقي وبيانات seed المصطنعة، داخل PostgreSQL14 مؤقت ودور review_assistant_user المقيد — **exit 1، عيب مؤكد**. نجحت الحالات الإيجابية قبل فشل loaded delete بالـSQL المبيّن أعلاه. لم تعدل التجربة نموذجًا أو assertion أو سياسة. المحاولة الأولية للتجربة توقفت أثناء import قبل إنشاء PostgreSQL لنقص SECRET_KEY الاختباري؛ أُعيدت بعد توفير قيمة اختبار مصطنعة، والفشل المذكور هو نتيجة إعادة التشغيل الفعلية. أوقف الحاضن PostgreSQL في finally وحذف مجلده؛ لا بيانات مرضى حقيقية أو مزود/ASR.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/models/assistant.py backend/models/__init__.py backend/alembic/versions/4c5d6e7f8a9b_add_assistant_conversations_and_messages.py backend/scripts/preflight_migrations.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_tenant_scope_verification.py backend/tests/test_migrations_lineage.py backend/tests/test_clinical_charges_schema.py backend/tests/test_preflight_global_release_rls.py` — **exit 0**. `git diff --check 4119828f HEAD` — **exit 0**. تحديث assertions الرأس في الاختبارات القائمة يطابق migration الجديد؛ assertions lineage السابقة ما زالت في اختبارها المخصص.
- `git bundle verify /home/ubuntu/dentix-t011-a03-conversation-storage.bundle` و`git bundle list-heads ...` — **exit 0**؛ التنفيذ 9de4cbca والتخطيط 48c354b0، prerequisite 04cfaf0c. SHA-256 مطابق للتسليم: `29623a041c10ebd406e74d6474adf46964fe18f3689f961a2b4335672f57bf55`.
- على التخطيط: `git diff --exit-code 04cfaf0c HEAD -- backend/ai backend/alembic backend/models backend/schemas backend/services backend/scripts frontend` — **exit 0 ومخرج فارغ**. الوثائق المتزامنة مطابقة وحالتا العمل نظيفتان قبل تسجيل المراجعة. فرع A02 باقٍ عند 4119828f؛ لم يعدل المراجع runtime أو اختبارات التسليم.

## حدود إعادة التسليم

صحح T011 فقط على فرع A03 نفسه، ثم head جديد وتقرير واختبارات وحزمة متحقق منها. قبول T007–T010 باقٍ دون تغيير؛ T012 وT013 لا تبدأان قبل قبول T011. حقول المحتوى جاهزة بنيويًا للتشفير فقط؛ غياب plaintext column ليس دليل تشفير. ربط سياق المستخدم الفعلي وخدمة الوصول/API والتشفير المستقر والاحتفاظ في مهامها اللاحقة، ولا يجيز هذا التسليم تشغيل حفظ محادثات حي. لا push/PR/merge/deploy.
