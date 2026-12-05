<!-- CLASSIFICATION: ACTIVE -->
# T017 — قبول Codex على cbc01945

```text
Task / Slice: T017 / A04
Reviewed base: 3fc6b29e7af65a1a983c87677d1c8ce84d587e37
Reviewed head: cbc01945de38bac9facc62236ca2c2bb442620b0
Cumulative T017 base: 0a0f799e9283188d872257cf547312bdc30820fe
Planning delivery head: 3dcd7bc165b08349f2bbe4ecdbba89c2e2476486
Outcome: ACCEPTED
Review / task status: DONE — local card acceptance only
Findings: 0 blocking findings
```

## إغلاق الملاحظات

**CLOSED — cached connection مع عميل sync مشترك.** `_CallBoundSyncStream` يربط socket الحالي بالـContextVar الخاص بالطلب عند read/write/start_tls ويحد كل I/O بالوقت المتبقي. lease تغلف streams المحفوظة الموجودة والـstreams الجديدة وتبقي wrappers حتى انتهاء آخر طلب. abort الطلب B يغلق مقبسه المسجل مع بقاء العميل المشترك والطلب C، وتنظيف guard بعد إنهاء timer يزيل مراجع المقابس القديمة.

أُعيدت تجربة المراجع المستقلة التي كشفت العيب في WIP، بنفس Groq/HTTPX الحقيقيين وخادم HTTP/1.1 loopback مع اتصال keep-alive: warm-up ناجح، ثم B يعيد استخدام الاتصال ويستقبل headers مقطرة كل0.02 ثانية، وC يحتفظ بطلب آخر على نفس SDK client. بمهلة B=0.15 ثانية عاد MAYBE_DISPATCHED/provider_timeout بعد نحو **0.151 ثانية**، وكان SDK worker الخاص بـB منتهيًا قبل الرجوع والخادم لم يُحرر يدويًا بعد. ثم نجح C، وانضمت كل خيوط SDK أثناء التنظيف. لا اتصال بمزود خارجي أو DNS خارجي. اختبار المستودع الإضافي يغطي السيناريو نفسه عبر execute_sync وScribe/invoke_sync مع CONSUMED=0/UNCERTAIN=1 واستعادة transport/mount/backend والاتصال المحفوظ الحقيقي، دون إضعاف الاختبارات القائمة.

**CLOSED — shared-client wire guard race.** leases بعدّاد مراجع تمنع استعادة transport أو mounts أثناء وجود طلب آخر، وContextVar يختار verifier الخاص بكل استدعاء بدل استبداله على transport بطلب جديد. اختبارات barrier/event الحتمية على Groq/AsyncGroq تغطي auth وURL المخالفين والضابط النظيف واستعادة الأصول في sync/async. لم يعد اكتمال A يزيل حارس B المنتظر داخل request hook.

**CLOSED — DNS/typed timeout.** `_CancellableSyncNetworkBackend` يفصل انتظار resolver عن SDK worker باستخدام Condition مرتبطة بمهلة الطلب وabort؛ نتيجة resolver المتأخرة لا تنشئ اتصالًا أو إرسالًا. اختبارات execute_sync/Scribe تثبت انتهاء SDK worker وtimer، والنتيجة typed والحصة UNCERTAIN وعدم late TCP بعد تحرير resolver. getaddrinfo الخاص بالنظام قد يستمر داخل daemon helper حتى يعود نداء النظام؛ تقرير Flash يصرح بهذا الحد ولا يدعي قتل syscall نفسه. هذا helper لا يرسل طلب LLM أو TCP.

**CLOSED، محفوظة من المراجعات السابقة:** ربط العنوان وAuthorization الفعليين بعد auth/hooks وقبل transport، تغطية mounts وSDK المحقون، حظر env overrides والعملاء غير المدعومين/SDK retries، منع test seam في production، finish_reason=stop الصريح مع usage وtyped failure عند البتر/الفلترة/السبب المفقود، وفحص EOF.

## تغطية بطاقة T017

فُحص diff التسليم الحقيقي للـ5 ملفات مقارنة بـ3fc6b29e، وطوبق مع snapshot WIP المحفوظ سابقًا لعزل التصحيح الأخير. التغييرات runtime محصورة في gateway واختباراتها مع تقرير/LEDGER/state؛ لا schema/migrations/frontend أو تغيير غير متعلق بالمهمة. لم يُثبت المراجع كودًا بدل Flash؛ الفرق السابق أصبح الآن ضمن implementation commit الفعلي.

التغطية التراكمية للبطاقة تشمل:

- profile/hash/expiry/allowlist/Free/ZDR/scope/key fingerprint وegress قبل dispatch؛ رفض profile غائب/مختلف أو مفتاح متغير دون نقل، وعدم ترقيـة شهادة T004 إلى scope تشغيلي.
- توحيد chat وdirect_analysis وScribe خلف ProviderGateway، وعدم وجود import Groq SDK مباشر خارجها وفق حارس AST؛ لا domain writes أو تعديل quota counters داخل gateway.
- النتائج typed وحفظ usage/finish_reason، تصنيف أخطاء SDK بالنوع/status، عدم استنتاج نجاح من نص استثناء، max_retries=0، وغياب fallback مدفوع.
- pre-dispatch denial يحرر حجز العيادة عبر callers، بينما الفشل بعد النقل يبقى ضمن سلوك المحاسبة القائم؛ مصفوفة التسوية الجديدة في T019 لم تُنفذ هنا.
- حراس T016 للهوية والخصوصية/JSON/depth/clinical semantics وidempotency، واختبارات commercial/accounting/RBAC/session isolation المرتبطة بقيت ناجحة.

لا توجد ملاحظة مانعة متبقية ضمن نطاق البطاقة على الرأس المحدد. القبول لا يدعي برهانًا لكل hook مخصص محتمل أو لكل إصدار مكتبات؛ التنفيذ يعتمد على تفاصيل HTTPX/httpcore الخاصة، وأي ترقية لهذه التبعيات تحتاج إعادة اختبارات wire/lifecycle/cancellation. دليل المراجعة يخص البيئة المثبتة Groq1.6.0 وHTTPX0.28.1.

## التحقق الفعلي للمراجع

- `/home/ubuntu/dentix/.venv/bin/python /tmp/t017_cbc_review_gate.py` — **exit0: 218 passed, 31 warnings in 83.72s؛ 0 failed/skipped**. مجموعة الـ18 ملفًا نفسها المسردة في [المراجعة الأولى](T017_REVIEW_d56b4aee.md)، وتشمل اختبارات T017 الستة عشر. PostgreSQL14 محلي جديد بمنفذ عشوائي، TEST_DATABASE_URL وDENTIX_REQUIRE_PG_TESTS=1، إزالة متغيرات DB/provider البديلة الموروثة، HF/Transformers offline وpytest network guard يمنع الشبكة غير المحلية. public schema عبر Base.metadata.create_all؛ ليس اختبار Alembic upgrade أو RLS جديد. المجموعة مختلطة unit/mocks/SQLite/PG حسب fixtures، وليست كل218 HTTP/PG. توقف عنقود المراجع ونُظفت ملفاته. سجل: `/tmp/dentix-t017-revision-cbc01945-pytest.log`.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 /home/ubuntu/dentix/.venv/bin/python /tmp/t017_cbc_cached_cancel_probe.py` — **exit0** لإغلاق cached cancellation مع نجاح C، وفق التجربة المستقلة أعلاه. سجل: `/tmp/dentix-t017-revision-cbc01945-probes.log`. المصدر مشتق من reproducer السابق مع تغيير التوقع إلى انتهاء B ونجاح C؛ لا تعديل runtime أو اختبارات المستودع.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/ai/provider_gateway.py backend/core/config.py backend/ai/agent/core.py backend/services/ai_service.py backend/services/scribe_service.py backend/tests/provider_profile_test_helper.py backend/tests/test_ai_provider_gateway_t017.py backend/tests/test_ai_egress_accounting.py backend/tests/test_ai_t016_privacy_context.py backend/tests/test_commercial_completion.py backend/tests/test_ai_provider_integration_pr08.py backend/tests/test_groq_model_compatibility.py` — **exit0: All checks passed**.
- `git diff --check 0a0f799e HEAD` في A04 و`git diff --check b38151c5 HEAD` في التخطيط — **exit0**.
- `git bundle verify /home/ubuntu/dentix-t017-a04-provider-gateway.bundle` وlist-heads — **exit0**، HEAD=cbc01945 وprerequisite=0a0f799e؛ حزمة Flash تنفيذ فقط. حزمة المراجع تحفظ مرجعي التنفيذ والتخطيط بعد وثائق القبول.
- التخطيط بلا runtime diff مقابل04cfaf0c في backend/ai/core/models/routers/services/schemas/alembic/scripts وfrontend. الشجرتان نظيفتان قبل وثائق المراجع، ولا runtime diff من المراجع.

## حدود القبول والخطوة المؤهلة

**ACCEPTED / DONE للبطاقة محليًا.** لا تشغيل سريري أو حفظ حي أو اعتماد ASR/purge أو إذن دفع أو نشر من هذا القبول. شهادة T002/T004 التاريخية محدودة النطاق والصلاحية، ولا يجدد قبول الكود شهادة منتهية ولا يمنح VERIFIED_ACTIVE للحساب. جودة T004 مقابل SPEC≥95% تبقى NOT_MET. بوابات CI/المالك والمراجعة التراكمية النهائية باقية؛ A04 لم تكتمل، ولا full product suite مطلوبة في هذه البطاقة.

**Next eligible: T018 فقط على فرع A04 القائم، عند توجيه التنفيذ.** اقرأ بطاقة T018 وSPEC§6 وD08/D14/D25/D26. نفذ حجز/تسوية السعة العامة بين workers على PostgreSQL، بترتيب أقفال ثابت وحساب estimates/headers/reset/concurrency وعدالة، وفصل provider_capacity_unavailable عن limit_exceeded وتحرير حجز العيادة عند فشل السعة قبل dispatch. اختبارات multi-connection/rollback/reset و429/retry-after بنقل بديل وprofiles مصطنعة فقط؛ لا live inference أو إعادة/توسيع شهادة T004 أو بدء T019 تلقائيًا. T018 لم تبدأ أثناء المراجعة.
