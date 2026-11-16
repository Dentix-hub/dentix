<!-- CLASSIFICATION: ACTIVE -->
# T018 — مراجعة Codex على bf0c3d10

```text
Task / Slice: T018 / A04
Reviewed base: 960e50f5aa1f91e11831030204ee201127e359bd
Reviewed head: bf0c3d10334eb48aa3f561f0e4f47f689c9364a2
Planning delivery head: 5c7e740a0a00dfc2b58eda16d51ed86b3af1d277
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — not accepted
Findings: 5 HIGH + 2 MEDIUM
```

## HIGH — حد التزامن يُصفّر منطقيًا عند انتقال الدقيقة

**المكان:** `backend/services/provider_capacity_service.py:830-855,904-905`، `_reserve_windows_core_sync`.

يقرأ الحجز `reserved_concurrency` من صف الدقيقة الحالية وحده، ويزيده على ذلك الصف وحده. تبقى leases الدقيقة السابقة نشطة حتى reconcile، لكن صف الدقيقة الجديدة يبدأ بصفر؛ حد in-flight العام لا يصح ربطه بتجدد RPM.

**دليل PostgreSQL مستقل:** مع max_concurrency=1 حُجز A عند12:34:59، ثم B عند12:35:01 دون إنهاء A. نجح الحجزان، وأصبح مجموع reserved_concurrency للصفين2 رغم الحد1. أُجريت التجربة بدور النظام المقيد BYPASSRLS على قاعدة محلية مصطنعة، ثم سويت leases أثناء التنظيف؛ ليست قياسًا لسعة Groq الحية.

**التصحيح:** احسب/اقفل التزامن عبر كل leases النشطة للحساب/limit group، بما يشمل انتقال الدقيقة واليوم، مع إبقاء تجدد عدادات RPM/RPD مستقلًا. أضف اختبارات حتمية لعبور الحدود مع طلب ما زال نشطًا، وإطلاق slot واحد بعد إنهائه، عبر sync/async وconnections مستقلة.

## HIGH — استعمال headers اليومية لرفع عداد الدقيقة

**المكان:** `backend/services/provider_capacity_service.py:1035-1053`، `_apply_header_reconciliation`، ومزج reset candidates عند `:1068-1090`.

headers الطلبات في Groq تخص RPD، وheaders التوكنز تخص TPM؛ ليسا نافذة واحدة. تؤكد ذلك [وثائق Groq الرسمية للـheaders](https://console.groq.com/docs/rate-limits). يحسب الكود limit_requests-remaining_requests ثم يكتبه في min_row.actual_requests، ولا يرفعه على day_row.

**دليل PostgreSQL مستقل:** بعد طلب محلي واحد، مع limit_requests=1000 وremaining_requests=950، صارت minute.actual_requests=50 وday.actual_requests=1. رفض الحجز التالي بـrpm_exhausted رغم أن الاستخدام المحلي لهذه الدقيقة طلب واحد. كما أن اختيار reset واحد عبر max للتوكنز/الطلبات قد يربط cooldown بالنافذة الخاطئة؛ الإشارات يجب أن تحافظ على وحداتها ونوافذها.

**التصحيح:** طابق request usage/reset مع صف اليوم، وtoken usage/reset مع صف الدقيقة، مع floors محافظة دون خلط أو زيادة سعة غير مثبتة. حد RPM يحسب من طلبات الدقيقة، لا من مجموع طلبات اليوم. أضف fixture headers مطابقًا للمزوّد الحقيقي، يتضمن استخدامًا سابقًا في اليوم وطلبات محلية قليلة في الدقيقة؛ fixtures الحالية التي تجعل limit_requests=RPM لا تمثل هذا العقد.

## HIGH — التسوية ليست ذرية ولا قابلة للاستكمال بعد خطأ قاعدة النظام

**المكان:** `backend/services/provider_capacity_service.py:1314-1384,1575-1675`، reconcile_capacity وasync_reconcile_capacity.

يضبط الكود `lease.reconciled=True` قبل أي commit، ويثبت terminal dispatch_state في قاعدة التطبيق قبل تسوية windows على اتصال النظام. إذا فشلت المعاملة الثانية، يصبح الطلب نهائيًا بينما counters ما زالت محجوزة. retry بنفس object يرجع False بسبب العلم المحلي، وإعادة بناء lease في worker آخر ترجع False بسبب terminal run؛ لا يمكن استكمال الجزء الناقص.

**دليل PostgreSQL ثنائي الدور مستقل:** حُجزت lease مرتبطة بـtenant1/user101 وrequest_run. حُقن فشل SQL نظامي واحد بعد تثبيت run كـsucceeded. بقي reserved_concurrency=1 والتقديرات محجوزة؛ retry بنفس lease وبـlease معاد بناؤها كلاهما False، مع بقاء run=succeeded. هذا failure injection عند حد قاعدة البيانات؛ لم تُبدّل قواعد المنتج أو تُخفف assertions.

**التصحيح:** اجعل نشر terminal state وتسوية counters ذريين أو باستئناف durable/idempotent يثبت بالبيانات أي جزء اكتمل، قبل اعتبار التسوية منتهية. لا تضبط العلم المحلي كنجاح قبل commit؛ terminal run وحده ليس دليل تسوية windows. اختبر فشل/rollback الاتصال النظامي بعد تحديث run، وإعادة الاستكمال من instance/connection جديدة، ومنع double reconcile الحقيقي بين workers. لا تغيّر حصص العيادة التاريخية أو مصفوفة T019 ضمن هذا الإصلاح.

## HIGH — profile بلا حدود مثبتة يُسمح له بالنقل بأرقام عامة ثابتة

**المكان:** `backend/services/provider_capacity_service.py:62-65,197-212,244-260`، و`backend/ai/provider_gateway.py:1315-1327`.

عند غياب limits/capacity_limits/limits_per_displayed_model، أو غياب حقل إلزامي منها، يملأ المحلل RPM/RPD/TPM/TPD بقيم30/1000/8000/200000. لا يجعل ختم hash حدودًا غير موجودة دليلًا على سعة الحساب. SPEC§6 ينص صراحة على عدم ترميز أرقام الحساب العامة كحقيقة ثابتة، ومعيار T018 هو السعة المثبتة.

**دليل مستقل:** profile مصطنع VERIFIED_ACTIVE صحيح المفتاح/hash/expiry/ZDR، بلا أي حقول حدود، مع ENVIRONMENT=production. مر إلى Groq الحقيقي فوق MockTransport وأعاد SUCCEEDED باستخدام هذه defaults؛ لم يوجد نقل خارجي. لا تدعي التجربة معرفة حدود الحساب الحقيقي أو تجاوزها فعليًا؛ تثبت أن gate يقبل سعة لم توثق في profile.

**التصحيح:** ارفض الحدود الغائبة/الناقصة/غير الصالحة قبل dispatch، واستمد حدود الحساب من الشهادة المعتمدة دون استنتاج كتالوجي. حافظ على collapse المحافظ للمجموعات غير الموثقة دون جمع سعات الموديلات. عدّل profiles الاختبارية لتحتوي limits مصطنعة صريحة، مع إبقاء assertions النجاح/الرفض؛ لا تُضعف الاختبارات أو توسع شهادة T004.

## HIGH — صلاحية الشهادة لا يعاد التحقق منها بعد انتظار السعة

**المكان:** `backend/ai/provider_gateway.py:2390-2459,2494-2564`، `_execute_async_with_capacity` و`_execute_sync_with_capacity`.

تتحقق البوابة من profile والمفتاح مرة قبل دخول حلقة انتظار السعة، ثم ترسل باستعمال plan القديم. إعادة قراءة now_utc لحجز windows لا تعيد التحقق من valid_until أو تغيّر الشهادة/المفتاح.

**دليل مستقل:** profile مصطنع صحيح وصالح حتىT+2s، ومجموعة max_concurrency=1 مع slot محجوز. أثناء انتظار capacity جرى تحرير slot وتقدم clock الاختباري إلىT+3s. وصل الطلب بعدها إلى SDK/MockTransport وأعاد SUCCEEDED رغم أن profile صار منتهيًا. الساعة المضبوطة لا تغير assertions ولا مدة انتظار حقيقية، ولا تجدد أي شهادة مالك.

**التصحيح:** أعد تحقق authority/profile hash/key binding/expiry مباشرة قبل transport بعد كل انتظار/حجز، وألغِ lease السعة وحجز العيادة عند الرفض المسبق دون dispatch. أضف sync/async expiry/key-rotation/profile-change tests مع انتظار فعلي قصير وناقل بديل. لا يكفي زيادة TTL أو تعطيل فحص المستقبل/الانتهاء.

## MEDIUM — انتظار أقفال PostgreSQL خارج deadline الطلب

**المكان:** `backend/services/provider_capacity_service.py:566-594,502-571` للأقفال، و`backend/ai/provider_gateway.py:2443-2452,2548-2557` لحساب timeout.

الـdeadline يقيد sleeps والنقل، لكنه لا يقيد pg_advisory_xact_lock/SELECT FOR UPDATE أو المعاملة النظامية. وإذا استغرق reserve نفسه وقتًا دون ProviderCapacityUnavailableError، يبقى waited=False وتبدأ مهلة النقل كاملة من جديد. يمكن أن ينتظر الطلب DB lock بلا حد محلي بدل أقصى30 ثانية الشامل.

**دليل PostgreSQL مستقل:** قُفل صف day من connection مستقلة، ثم بدأ طلب gateway بمهلة0.1 ثانية. حُرر القفل بعد0.35 ثانية؛ أكمل الطلب النقل ونجح بعد **0.362 ثانية**. النقل MockTransport فقط. هذا اختبار مصغر لنفس تجاوز الميزانية، لا تجربة انتظار30 ثانية أو اتصال خارجي.

**التصحيح:** مرر ميزانية نهائية واحدة لكل admission/DB lock/connection/reconcile/transport، مع timeouts ملائمة على PostgreSQL والـpool وإلغاء/rollback نظيف. اطرح زمن الحجز دائمًا، لا عند حدوث sleep فقط؛ إذا نفدت الميزانية فلا تبدأ dispatch. اختبر قفلًا محتجزًا على windows وعلى advisory path عبر اتصالات مستقلة، وتحرير clinic reservation عند رفض قبل الإرسال.

## MEDIUM — fixture الساعة تجعل gate PostgreSQL يفشل حسب وقت التشغيل

**المكان:** `backend/tests/test_provider_capacity_t018.py:75-92,882-887`.

ينشئ _write_profile توقيت verified_at من datetime.now، ثم يثبت اختبار PG ساعة Scribe على2026-11-16 11:10:05. أثناء تشغيل المراجع عند نحو19:08 UTC صارت verified_at للشهادة في مستقبل ساعة البوابة، فرفضتها البوابة كما ينبغي قبل Scribe integration.

**النتيجة الفعلية:** مجموعة24 ملفًا أعادت **exit1: 258 passed, 1 failed, 31 warnings in113.96s، 0 skipped**؛ الفشل في test_postgres_dual_role_rls_concurrency_fairness_rollback_and_reset عند سطر895، ProviderGatewayDeniedError: verified_at_utc is in the future. التحقق الإنتاجي صحيح؛ هذا defect جديد في fixture T018 وليس baseline قديمًا. لم تصل هذه الدالة إلى بقية تحقق Scribe/AsyncEngine اللاحق، فلا تُحسب فروعها غير المنفذة نجاحًا.

**التصحيح:** استعمل مصدر clock ثابتًا ومتسقًا للشهادة والبوابة وبيانات النوافذ، مع بقاء اختبارات future/expired profile سلبية مستقلة. لا تتجاوز فحص الصلاحية أو تغير assertion لجعل gate أخضر؛ أعد المجموعة على الرأس النهائي وسجل النتيجة الفعلية.

## التحقق الفعلي والنطاق

- فُحص diff الحقيقي للـ11 ملفًا ومسارات sync/async/chat/direct/Scribe. مسار SystemSessionLocal المنفصل لا يوسع صلاحيات دور التطبيق ولا يستخدم GUC bypass للوصول إلى provider windows. لا schema/migrations/frontend جديدة. تعديل ساعة اختبار T017 بعد429 حافظ على assertions الحالية، ولا يغلق fixture T018 المتعارضة أعلاه.
- `/home/ubuntu/dentix/.venv/bin/python /tmp/t018_review_gate.py` — **exit1: 258 passed, 1 failed, 31 warnings in113.96s**. ملفات T017 الـ18 المسردة في [قبول T017](T017_REVIEW_cbc01945.md)، مضافًا إليها test_provider_capacity_t018.py وtest_assistant_request_runs_and_provider_windows_schema.py وtest_rls_bypass_role_contract.py وtest_commercial_rls_bypass_invariant.py وtest_ai_accounting_pr07.py وtest_preflight_global_release_rls.py. أمر pytest داخل الحاضن: `pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings -p t017_network_guard` مع تلك الملفات الفعلية. سجل: `/tmp/dentix-t017-revision-t018_bf0c3d10-pytest.log`.
- `/home/ubuntu/dentix/.venv/bin/python /tmp/t018_review_gate.py /tmp/t018_capacity_boundary_probes.py` — **exit0** لإعادة إنتاج الفجوات التنفيذية الست أعلاه، لا نجاح المنتج. قاعدة PostgreSQL14 محلية إضافية بدوري app=NOBYPASSRLS وsystem=BYPASSRLS، synthetic clinics/users/profile/key، وضوابط lease cleanup وSDK MockTransport. خطأ reconciliation النظامي محقون لمرة واحدة؛ لا provider حي أو بيانات حقيقية. سجل: `/tmp/dentix-t017-revision-t018_bf0c3d10-probes.log`.
- كلا التشغيلين استعمل عنقودًا مؤقتًا مستقلًا وbootstrap عبر preflight_migrations.run_alembic_upgrade، TEST_DATABASE_URL وDENTIX_REQUIRE_PG_TESTS=1 وDB_SSL_MODE=disable محليًا، HF/Transformers offline. bootstrap من قاعدة جديدة ليس تمرين ترحيل تاريخي كامل. اختبارات المجموعة مختلطة unit/mocks/SQLite/PG؛ لا ادعاء أن كل259 PostgreSQL أو RLS. حارس pytest يمنع الشبكة غير المحلية؛ التجارب استعملت TCP محليًا وMockTransport، وانتهى العنقودان ونُظفت الملفات والأدوار/القواعد المؤقتة.
- Ruff على database.py وprovider_capacity_service.py وprovider_gateway.py وcore.py وai_service.py وscribe_service.py وtest_ai_provider_gateway_t017.py وtest_provider_capacity_t018.py — **exit0: All checks passed**. `git diff --check 960e50f5 HEAD` — **exit0**.
- `git bundle verify /home/ubuntu/dentix-t018-a04-provider-capacity.bundle` وlist-heads — **exit0**، HEAD=bf0c3d10 وprerequisite=960e50f5، تنفيذ فقط. حزمة المراجع تحفظ مرجعي التنفيذ والتخطيط.
- التخطيط بلا runtime diff مقابل04cfaf0c في backend/ai/core/models/routers/services/schemas/alembic/scripts وfrontend. الشجرتان نظيفتان قبل وثائق المراجع؛ لم يُعدَّل runtime أو assertions أثناء المراجعة.

## القرار والخطوة التالية

**CHANGES_REQUIRED / PARTIAL:** أصلح الملاحظات السبع ضمن T018 فقط ثم أعد READY_FOR_REVIEW على رأس جديد مع base/head والأوامر/exit codes وحزمة متحقق منها. قبول T017 على cbc01945 محفوظ؛ أخطاء التكامل الجديدة من T018 ولا تُعالج بتعطيل حراس T017. لا بدء T019 أو تعديل الحصص التاريخية أو توسيع/تجديد شهادة T004 أو provider حي أو push/PR/merge/deploy. بوابات CI/المالك وASR/live/purge والمراجعة النهائية باقية.
