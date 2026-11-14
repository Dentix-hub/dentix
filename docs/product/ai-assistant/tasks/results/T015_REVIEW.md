<!-- CLASSIFICATION: ACTIVE -->
# T015 — مراجعة Codex على b6683478

```text
Task / Slice: T015 / A03
Reviewed base: 0b50a9b2d1375ef50124a565e2aa9893424a557b
Reviewed execution head: b6683478e3a4f4d9d06a68cd6f6862b98734cdb0
Planning delivery head: 29b99fe8ab6e8acf28c8d627a7bf901b3a657331
Outcome: CHANGES_REQUIRED
Review status: DONE; task status: PARTIAL pending the two fixes below
```

## الملاحظات المطلوبة

1. **HIGH — مدخل source_refs العام يسمح بحفظ محتوى سريري غير مشفر.**
   الموضع: `backend/schemas/assistant_conversations.py:34` و`backend/services/assistant_conversations_service.py:352-360`.
   يقبل العقد dict/list متداخلين بقيم Any ثم يمررهما كما هما إلى `store_assistant_message`، الذي يشفر content فقط ويحفظ source_refs في JSON مكشوف. عبر POST HTTP بحساب مصطنع ودور PostgreSQL مقيد، أرسلت content عاديًا مع `source_refs={"note":"SYNTHETIC_PRIVATE_CLINICAL_TEXT_T015","nested":{"patient_name":"Synthetic Patient Gamma"}}`. أعاد المسار 200؛ وأثبت SELECT من اتصال مستقل وجود النص والاسم كاملين في source_refs خارج ciphertext. الاختبار الحالي يفحص encrypted_content وحده، فيفوت هذا المسار. هذه ليست دعوى تسرب بين العيادات؛ إنها ثغرة في حماية المحتوى المخزن عند تحويل metadata داخلية إلى مدخل API حر، خلاف عقد المحتوى المشفر في SPEC §5 وحدود الخصوصية.
   المطلوب: حدد عقدًا مغلقًا ومحدود الحجم لمراجع آمنة فعلية (أنواع/معرفات معتمدة فقط، والتحقق من نطاقها إن كانت تشير لكيانات العيادة)، وارفض الحقول والنصوص الحرة والمتداخلة غير المعتمدة. إن كانت هناك حاجة فعلية لمحتوى وصفي، فليدخل الجزء المشفر بدل JSON المكشوف. لا تستخدم قائمة كلمات PII أو regex كبديل لعقد المراجع. أثبت عبر HTTP وقراءة DB مستقلة رفض/حماية الأمثلة المتداخلة، مع بقاء المراجع المشروعة وإعادة الطلب والملكية سليمة؛ لا تعيد أسرارًا أو ciphertext في الاستجابة.

2. **MEDIUM — زيادة version أثناء إلغاء المسودات قد تفشل الحذف وتبقي المحتوى ظاهرًا.**
   الموضع: `backend/services/assistant_conversations_service.py:459-475`، خصوصًا السطر 464.
   هوية نسخة المسودة محمية بـ`uq_assistant_action_drafts_identity_version` على `(tenant_id, owner_user_id, action_id, version)`. زرعت صفين تقبلهما قاعدة البيانات لنفس المالك والمحادثة وaction_id، بنسختي 1 و2 وحالة ready، ومعرفين مرتبين بحيث تحدث النسخة 1 أولًا. DELETE يحاول UPDATE النسخة 1 إلى 2 قبل إخلاء النسخة 2، فيرفع IntegrityError/UniqueViolation غير معالج. اتصال جديد أثبت rollback كاملًا: deleted_at ما زال NULL، المسودتان ready، وعدد الشواهد صفر؛ GET ما زال 200. هذا مثال طرفي لبيانات متعددة النسخ تسمح بها طبقة التخزين الحالية، وليس ادعاء بأن مسار PATCH مستقبلي مكتمل ينتج نسختين ready؛ لا توجد اليوم قاعدة تمنع هذه الحالة من إبطال حق المالك في الحذف.
   المطلوب: إلغاء المسودات وإبطال تأكيدها دون إعادة كتابة هوية نسخة إلى قيمة مشغولة. حافظ على uniqueness وإيصالات التنفيذ ولا تخفف القيود، ولا تكتفِ بإرجاع خطأ لطيف مع إبقاء المحادثة ظاهرة. أضف regression على PostgreSQL للحالة متعددة النسخ يثبت نجاح الحذف/الإخفاء وشاهدًا واحدًا وإبطال غير المنفذ، وبقاء executing والحالات النهائية والإيصالات والبيانات الطبية والمالية دون تغيير.

## تغطية القبول والأدلة المنفذة

- فُحص diff المهمة الحقيقي، router registration والمخططات والخدمة وتوابع التخزين/الرؤية، وdependencies القائمة للمصادقة وAI_CHAT. جميع المسارات تحمل tenant/owner من الخادم وتعيد الغلاف القائم. `source_refs` والاستثناء أثناء الحذف هما الفجوتان أعلاه؛ لا تعديل على auth العالمي أو domain writers.
- تشغيل مستقل على PostgreSQL 14 مؤقت loopback ومنفذ عشوائي، مع `TEST_DATABASE_URL` و`DENTIX_REQUIRE_PG_TESTS=1`، ومتغيرات DB البديلة الموروثة محذوفة، و`DATABASE_URL=sqlite:///:memory:` للاستيراد، وHF/Transformers offline. الأمر: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_assistant_conversations_api_postgres.py backend/tests/test_assistant_conversations_schema.py backend/tests/test_assistant_drafts_executions_schema.py backend/tests/test_assistant_request_runs_and_provider_windows_schema.py backend/tests/test_assistant_deletion_records_and_encryption.py backend/tests/test_rls_bypass_role_contract.py backend/tests/test_ai_session_isolation.py backend/tests/test_ai_tool_rbac.py backend/tests/test_rbac.py` — **exit 0؛ 70 passed, 15 warnings in 54.53s؛ 0 failed/skipped**. سجل محلي مساعد: `/tmp/dentix-t015-codex-pytest.log`.
- الحالات الإيجابية المختبرة: 401 دون تسجيل دخول، 403 لدور بلا AI_CHAT، رفض حقن system، عزل مالك آخر ولو admin داخل العيادة وعزل عيادة أخرى، رفض مريض مخفي، create/list/get/append والاسترجاع بعد refresh، replay دون تكرار وتعارض المحتوى 409، سحب رؤية المريض يمنع list/get/append دون نص مريض مع بقاء حذف المالك، حفظ executing/succeeded والإيصال وTreatment وPayment، وشاهد واحد NULL/INDEFINITE وإعادة DELETE. مستخدمو HTTP المصرحون يحقنون عند حد dependency فقط؛ التخزين والخدمات وPostgreSQL وRLS حقيقية، وهذا ليس اختبار JWT حيًا.
- ثلاث تجارب إضافية مستقلة على HTTP ودور قاعدة البيانات المقيد، دون تعديل أي ملف تنفيذ/اختبار في المستودع: (1) كشف مصدر plaintext أعلاه مع إثبات تجاهل tenant_id/owner_user_id المزورين في طلب الإنشاء. (2) إعادة إنتاج IntegrityError والتحقق من rollback وبقاء GET متاحًا. التشغيل الأول خرج 1 عند الاستثناء الفعلي؛ التشغيل الذي التقط الاستثناء المتوقع وفحص الصفوف من اتصال جديد خرج **0** بعد تأكيد العيبين. (3) معاملة ثانية تحمل قفل المسودة وتنتقل ready→executing، بينما DELETE ينتظر فعلًا (`pg_stat_activity.wait_event_type='Lock'`)، ثم commit وإكمال الحذف؛ رجعت executing_drafts_count=1 وبقيت حالة المسودة executing — **PASS**. الحاضنان أوقفا PostgreSQL وحذفا مجلداته في finally؛ لا قاعدة مستضافة أو بيانات حقيقية. سجل مساعد: `/tmp/dentix-t015-codex-probes.log`.
- Ruff للملفات الستة الفعلية في التنفيذ: `/home/ubuntu/dentix/.venv/bin/ruff check backend/main.py backend/routers/assistant_conversations.py backend/schemas/assistant_conversations.py backend/services/assistant_conversations_service.py backend/tests/test_assistant_conversations_api_postgres.py backend/tests/test_assistant_conversations_schema.py` — **exit 0؛ All checks passed**. محاولة أولى من checkout التخطيط أخفقت لغياب ملفات التنفيذ؛ أُعيد الأمر من A03 كما هو أعلاه، ولا يُحتسب الأمر الأول نجاحًا.
- `git diff --check 0b50a9b2 HEAD` — **exit 0**. `git bundle verify /home/ubuntu/dentix-t015-a03-conversations-api.bundle` — **exit 0؛ is okay**، وتتضمن مرجعي التنفيذ b6683478 والتخطيط 29b99fe8 وHEAD مع التاريخ الكامل.
- `git diff --exit-code c2fc1de4 b6683478 -- backend/core/security.py backend/models backend/alembic backend/scripts/preflight_migrations.py backend/services/assistant_storage.py backend/ai frontend` — **exit 0 ومخرج فارغ**؛ قبول طبقات T011–T014 السابقة باقٍ، والمخاطرة الجديدة في سطح HTTP وخدمة T015. التخطيط خالٍ من diff runtime مقابل 04cfaf0c في backend/ai/core/models/routers/services/schemas/alembic وfrontend؛ fixtures A01 مقصودة ولا تعامل ككود تشغيل.
- لم أعد تشغيل `test_pr01_f1_ai_patient_visibility.py` أو أعتمد ادعاء خط أساس جديد له. التقرير التنفيذي يفصح عن فشلين في تشغيله؛ executor/visibility لم يتغيرا في T015. نجاح المجموعة المختارة أعلاه لا يعني نجاح المجموعة الكاملة أو CI.

## تغطية A03 التراكمية وحدود النتيجة

راجعت امتداد A03 من 4119828fb2abb2526fad6112c4e5ab90816997ac: مخطط المحادثات/الرسائل وRLS والمالك T011، نسخ المسودات وإيصالات التنفيذ الدائمة T012، request runs وعزل سعة النظام T013، التشفير وشواهد الحذف غير المحددة T014، ثم واجهة المالك T015. آخر مرشح لا يغير تنفيذ البطاقات الأربع المقبولة، والمجموعة الحالية تمر على اختبارات جداولها وعزلها مع HTTP الجديد. تعديل assertion القديم الخاص بغياب endpoints يطابق بدء نطاق T015، مع إبقاء منع raw assistant_messages. لا نغلق A03 قبل تصحيح النقطتين وإعادة مراجعة التكامل؛ التشغيل الكامل للخطة باقٍ لـA08 وفق DEVELOPMENT_WORKFLOW/EXECUTION، وليس واجبًا تكراره هنا.

حذف المحتوى الفعلي خلال 24 ساعة/حاجز الاستعادة T036/T037 لم ينفذا بهذه البطاقة؛ TTL الشواهد NULL/INDEFINITE باقٍ، وW_infra/M_ops وحفظ المحادثات الحي وتشغيل purge تظل PENDING. قبول تقارير T002/T005 لا يعتمد Free/privacy أو الصوت. لا مزود خارجي، ولا تكلفة إضافية، ولا push/PR/merge/deploy أو قبول CI/مالك.

Next action: أصلح T015 فقط على فرع A03 نفسه ثم أعد READY_FOR_REVIEW. T016 وما بعدها NOT_STARTED؛ لا بدء تلقائي.
