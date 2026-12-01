<!-- CLASSIFICATION: ACTIVE -->
# T017 — إعادة مراجعة Codex على 36ce62b5

```text
Task / Slice: T017 / A04
Reviewed base: cb4599bbbcf7cdb5a4ccf65493d11daccca3a4a8
Reviewed head: 36ce62b55fc63a78532e62526d10c3ba8c0bd77f
Planning delivery head: ffda240a37100310087a5f980a30d8eddf0cabe1
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — not accepted
Remaining blocking findings: 1 HIGH + 1 MEDIUM
```

## ما أُغلق من المراجعة السابقة

- **CLOSED — HIGH finish_reason:** `_validate_and_build_success` يشترط stop الصريح، ويرجع CONFIRMED_FAILURE مع usage وfinish_reason عند length/content_filter/tool_calls/unknown/missing. حالات sync/async وAIService/Scribe ناجحة في الاختبارات. تحديث doubles إلى stop أو SimpleNamespace بدل MagicMock غير المحدد لم يضعف assertions أو يضف استثناءات إنتاجية خاصة بالاختبارات.
- **CLOSED — LOW EOF:** السطر الإضافي في config.py أُزيل؛ `git diff --check 0a0f799e HEAD` أعاد exit0.
- **PARTIALLY CLOSED — HIGH endpoint/auth:** متغيرا GROQ_BASE_URL وGROQ_CUSTOM_HEADERS غير الفارغين أصبحا مرفوضين قبل الإرسال. العملاء الذين تبنيهم البوابة يأخذون base_url صريحًا مع فحص wire request؛ فحوص attrs ترفض spoofed base_url/default headers. لكن مسار SDK المحقون لا يستعمل فحص الطلب النهائي، كما في الملاحظة أدناه.
- **PARTIALLY CLOSED — MEDIUM deadline:** المسار الذي تبنيه البوابة يرفض النجاح المتأخر ويغلق استجابة drip في الاختبار الجديد، وScribe يمرر endpoint/timeout. لكن استمرار خيط نقل SDK المحقون بعد إرجاع timeout ما زال قابلًا لإعادة الإنتاج.

## HIGH — فحص الطلب النهائي لا يغطي عملاء SDK المحقونين

**المكان:** `backend/ai/provider_gateway.py:802-890` و`:1388-1395,1472-1476`؛ وكذلك invoke_async عند اختيار client المحقون. `_verify_wire_request` عند `:1297` يُربط داخل builders فقط.

`_validate_transport_environment_and_client` يفحص api_key/base_url وخرائط headers الظاهرة، لكنه لا يفرض الحارس على HTTPX auth أو request hooks الفعلية. عند توفير transport_client، تُتجاوز builders والحارس النهائي تمامًا؛ لذلك يستطيع عميل Groq صحيح الشكل تغيير الاعتماد أو الوجهة بعد نجاح introspection.

**تجربة مستقلة فعلية للـSDK:** profile مصطنع VERIFIED_ACTIVE مع ENVIRONMENT=production، مفتاح مطابق للبصمة وbase_url الصحيح، وGroq/AsyncGroq حقيقيان فوق HTTPX MockTransport (لا شبكة خارجية):

1. العميل النظيف في sync وasync أعاد SUCCEEDED ووصل بالعنوان والاعتماد الصحيحين، كضابط إيجابي.
2. `httpx.Auth.auth_flow` يضبط Authorization إلى قيمة اختبارية أخرى، بينما api_key/default_headers/auth_headers/_client.headers الظاهرة كلها تمر بالفحص. في **sync وasync** التقط MockTransport الاعتماد المختلف وأعادت البوابة **SUCCEEDED**.
3. HTTPX request hook يغيّر `request.url` إلى `https://unapproved-review.invalid/openai/v1/chat/completions` مع بقاء SDK.base_url الصحيح. في **sync وasync** وصل الطلب إلى الوجهة البديلة داخل MockTransport وأعادت البوابة **SUCCEEDED**.

**الأثر:** ربط الاعتماد والوجهة بالشهادة ما زال غير صحيح لكل مسارات النقل التي تقبلها الواجهة، رغم نجاح اختبارات الترويسات الثابتة. يحتاج السيناريو إعداد عميل محقون على الخادم؛ ليست المراجعة ادعاءً بأن مستخدم HTTP يستطيع تعديل هذا العميل أو أن تسريبًا/استخدام حساب آخر وقع فعليًا. كل البيانات والمفاتيح والـprofiles في التجربة مصطنعة.

**التصحيح:** افحص الطلب النهائي بعد كل مراحل auth/hooks وقبل النقل في جميع المسارات المدعومة، بما فيها SDK المحقون، أو ارفض مسبقًا العملاء الذين لا يمكن إخضاعهم لهذا العقد مع إبقاء seam اختباري صريح وآمن. لا تعتمد على إضافة المزيد من فحوص attrs وحدها، ولا تميز Mock/MagicMock في الإنتاج. أضف اختبارات auth flow وrequest hook على Groq/AsyncGroq الحقيقيين مع MockTransport، وضابط عميل نظيف؛ المخالفة تُرفض typed دون وصول إلى transport handler.

## MEDIUM — إرجاع timeout لا يثبت انتهاء خيط النقل المحقون

**المكان:** `backend/ai/provider_gateway.py:1388-1395,1408-1439`؛ والـkwargs عند `:1280-1294` لا تفرض timeout على العميل المحقون.

`_DeadlineSyncTransport` لا يُركّب عند وجود transport_client. عند deadline يكتفي `_abort_transport` باستدعاء Groq.close ثم `worker.join(timeout=0.2)` دون التحقق من انتهاء الخيط. إغلاق HTTPX client من خيط آخر لا يضمن مقاطعة recv الجاري؛ يحتفظ العميل المحقون بمهلة القراءة الخاصة به، والتي قد تكون أطول من مهلة البوابة.

**تجربة مستقلة:** خادم loopback يقبل الطلب ثم يؤخر headers حتى إشارة تنظيف يدوية. استُخدم Groq حقيقي وHTTPX Client بمهلة 2.0 ثانية وmax_retries=0، مع profile محلي مصطنع وطلب gateway بمهلة 0.1 ثانية. أعادت البوابة MAYBE_DISPATCHED/provider_timeout بعد **0.301 ثانية**، لكن خيط `_worker` بقي حيًا داخل I/O؛ ظل حيًا بعد **0.25 ثانية إضافية** من إرجاع النتيجة. لم ينتهِ إلا بعد تحرير الخادم أثناء تنظيف التجربة؛ انضمت جميع الخيوط وأُغلقت المقابس بعد ذلك.

**الأثر:** منع النجاح المتأخر تحقق، لكن ضمان عدم استمرار خيط/نقل بعد timeout لم يتحقق للعملاء المحقونين؛ يمكن تراكم موارد وإطالة العمل حتى مهلة العميل الخاصة. التجربة لا تدعي تنفيذ محاولة إضافية أو كتابة طبية متأخرة.

**التصحيح:** اجعل deadline وإلغاء I/O والتنظيف جزءًا من عقد كل عميل sync مقبول، أو ارفض عميلًا لا يدعم الإلغاء المطلوب قبل dispatch. لا يكفي ضبط phase timeout أو فحص الزمن بعد العودة أو التخلي عن daemon worker. أضف اختبارًا فعليًا للعميل المحقون أثناء انتظار headers/قراءة معلقة، يثبت انتهاء الخيط والنقل بعد المهلة، مع بقاء النتيجة typed محافظة على احتمال الإرسال. حافظ على sync/Scribe API ولا توسع التعديل إلى T018/T019.

## التحقق المنفذ فعليًا

- `/home/ubuntu/dentix/.venv/bin/python /tmp/t017_36_review_gate.py` — **exit0: 212 passed, 29 warnings in 79.98s؛ 0 failed/skipped**. نفس مجموعة الـ18 ملفًا المسردة في [المراجعة السابقة](T017_REVIEW_d56b4aee.md)، مع PostgreSQL14 محلي مؤقت وTEST_DATABASE_URL وDENTIX_REQUIRE_PG_TESTS=1، وإزالة متغيرات provider/DB البديلة الموروثة، وHF/Transformers offline، وpytest network guard يمنع الشبكة غير المحلية. public schema أُنشئ عبر Base.metadata.create_all؛ ليست هذه تجربة Alembic upgrade أو إثبات RLS جديد. الاختبارات مختلطة unit/mocks/SQLite/PG حسب fixtures، وليست كل212 HTTP/PG. أُوقف العنقود ونُظفت ملفاته. السجل: `/tmp/dentix-t017-revision-36ce62b5-pytest.log`.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 /home/ubuntu/dentix/.venv/bin/python /tmp/t017_36_boundary_probes.py` — **exit0** يعني نجاح الضابط الإيجابي وإعادة إنتاج الفجوتين أعلاه، وليس نجاح المنتج. سجل: `/tmp/dentix-t017-revision-36ce62b5-probes.log`. Groq1.6.0/HTTPX0.28.1، نقل بديل أو loopback فقط؛ لم تتغير ملفات runtime أو اختبارات المستودع.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/ai/provider_gateway.py backend/core/config.py backend/ai/agent/core.py backend/services/ai_service.py backend/services/scribe_service.py backend/tests/provider_profile_test_helper.py backend/tests/test_ai_provider_gateway_t017.py backend/tests/test_ai_egress_accounting.py backend/tests/test_ai_t016_privacy_context.py backend/tests/test_commercial_completion.py backend/tests/test_ai_provider_integration_pr08.py backend/tests/test_groq_model_compatibility.py` — **exit0: All checks passed**.
- `git diff --check 0a0f799e HEAD` في A04 و`git diff --check 4347d3df HEAD` في التخطيط — **exit0**. فُحص diff التصحيح الحقيقي للـ11 ملفًا؛ لا schema/migrations/frontend أو تعديل غير متعلق بالمهمة، ولا إضعاف assertions القائمة.
- `git bundle verify /home/ubuntu/dentix-t017-a04-provider-gateway.bundle` وlist-heads — **exit0**، HEAD=36ce62b5 وprerequisite=0a0f799e؛ حزمة Flash تنفيذ فقط. حزمة المراجع تحفظ مرجعي التنفيذ والتخطيط.
- التخطيط بلا runtime diff مقابل04cfaf0c في backend/ai/core/models/routers/services/schemas/alembic/scripts وfrontend. الشجرتان نظيفتان قبل وثائق المراجع، وكود المرشح لم يُعدَّل أثناء المراجعة.

## القرار والحدود

**CHANGES_REQUIRED / PARTIAL:** إصلاح T017 فقط وإعادتها READY_FOR_REVIEW على رأس جديد. ملاحظتا finish_reason وEOF مغلقتان؛ الملاحظتان المتبقيتان تخصان شمول نفس عقد النقل للعملاء المحقونين. لا بدء T018/T019 أو إعادة تنفيذ T004، ولا توسيع/تجديد شهادة التقييم المصطنع. لا provider حي أو بيانات حقيقية أو تكلفة أو push/PR/merge/deploy؛ بوابات CI/المالك وASR/live/purge والمراجعة النهائية باقية.
