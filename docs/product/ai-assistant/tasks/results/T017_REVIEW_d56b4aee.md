<!-- CLASSIFICATION: ACTIVE -->
# T017 — مراجعة Codex على d56b4aee

```text
Task / Slice: T017 / A04
Reviewed base: 0a0f799e9283188d872257cf547312bdc30820fe
Reviewed head: d56b4aeea0fe75e3010a12a8aef21d93b0dd108d
Planning delivery head: 1c0bc62a5475840e0592228d4fccd07c753b672b
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — not accepted
Findings: 2 HIGH + 1 MEDIUM blocking; 1 LOW formatting
```

## Findings

### HIGH — عنوان النقل والـAuthorization الفعليان غير مربوطين بالشهادة

**المكان:** `backend/ai/provider_gateway.py:474-480`, `:960-991`؛ فحص `transport_client.api_key` في `_prepare_dispatch` لا يثبت الترويسة النهائية أو عنوان الطلب.

يقارن الحارس `request.endpoint` بـ`allowed_endpoint`، ثم يبني `Groq`/`AsyncGroq` دون تثبيت `base_url` أو منع استبدال Authorization. الـSDK المثبت `groq==1.6.0` يقرأ `GROQ_BASE_URL` عند غياب base_url، ويقرأ `GROQ_CUSTOM_HEADERS` ويدمجها بعد auth headers. المصدر المحلي: `groq/_client.py:88-100,164-175,301-314,377-387`.

**إعادة إنتاج مستقلة:** مع profile مصطنع `VERIFIED_ACTIVE` و`ENVIRONMENT=production` ومفتاح مصطنع مطابق لبصمته، ضُبط `GROQ_BASE_URL=https://unapproved-review.invalid` و`GROQ_CUSTOM_HEADERS=Authorization: Bearer synthetic-unverified-header-key`. استُخدم بناء SDK الحقيقي وتسلسل الطلب الحقيقي، مع `httpx.MockTransport` فقط. في المسارين sync وasync وصل الطلب إلى العنوان البديل وبـAuthorization مختلف عن المفتاح المتحقق منه، وأعادت البوابة `SUCCEEDED`. لا شبكة خارجية أو مفاتيح حقيقية في التجربة.

**الأثر:** إعداد بيئة قديم/متغير يستطيع تجاوز ربط وجهة البيانات والحساب بالشهادة، رغم اجتياز فحص المفتاح والـendpoint الوصفي. لا تدعي المراجعة وقوع تسريب أو استعمال حساب مدفوع فعليًا أو قدرة عميل بعيد على تعديل بيئة الخادم.

**التصحيح المطلوب:** ثبّت وجهة النقل والاعتماد الفعليين على الشهادة المعتمدة، وارفض أو حيّد overrides المتعارضة قبل الإرسال، مع تغطية العملاء المحقونين أيضًا؛ فحص `api_key` وحده غير كافٍ. أضف اختبارين sync/async على مستوى طلب SDK النهائي باستخدام MockTransport، دون فروع إنتاجية خاصة بـMock/MagicMock أو توسيع شهادة T004.

### HIGH — الرد غير المكتمل يُعتمد نجاحًا بمجرد صلاحية JSON

**المكان:** `backend/ai/provider_gateway.py:728-828`، خصوصًا إرجاع `SUCCEEDED` عند `:815`.

`_validate_and_build_success` يفحص choices/content وصلاحية كائن JSON، ولا يفحص `choices[0].finish_reason`. تجربة مستقلة مررت JSON صحيحًا مع كل من `length`, `content_filter`, `tool_calls` فأعادت `SUCCEEDED` في الحالات الثلاث. يدعم العقد الحالي JSON content؛ لا يوجد فيه تحقق مستقل لاكتمال native tool calls.

**الأثر:** يمكن تمرير رد مبتور أو مفلتر أو غير نهائي إلى caller كاستجابة موثوقة؛ JSON صحيح نحويًا لا يثبت اكتمال المعنى. callers تستهلك هذا النجاح، لكن التجربة لم تنفذ كتابة طبية فعلية.

**التصحيح المطلوب:** تحقق من حالة الاكتمال المدعومة قبل النجاح، واحتفظ بسبب النهاية والاستهلاك في النتيجة typed. ارفض length/filter وmissing/unknown/unsupported finish reasons بصورة typed؛ إن دُعم native tool calling فليكن بعقد تحقق صريح. أضف اختبارات sync/async ومسار caller مناسب. doubles الحالية التي تغفل finish_reason تُحدّث إلى `stop` الصريح للنجاح الطبيعي؛ لا تجعل الإنتاج يفترض stop عند غياب الحقل ولا تضعف assertions. لا توسع العمل إلى مصفوفة T019.

### MEDIUM — مهلة المسار المتزامن لا تفرض سقف الزمن الكلي

**المكان:** `backend/ai/provider_gateway.py:977-991,1027-1055,1104-1145`؛ استدعاء create المتزامن عند `:1050` و`:1132`.

المسار async يستعمل `asyncio.wait_for`، بينما sync/Scribe يعتمد على HTTPX phase timeouts فقط. في تجربة SDK/HTTPX حقيقية إلى خادم loopback محلي، أُرسل الرد على دفعات كل 0.02 ثانية. مع `timeout_seconds=0.1` أعادت البوابة `SUCCEEDED` بعد **0.326 ثانية** لأن كل قراءة منفردة لم تتجاوز المهلة. يثبت ذلك عدم وجود deadline كلي؛ لم يحتج الاختبار انتظار 30 ثانية أو مزودًا خارجيًا.

**التصحيح المطلوب:** افرض deadline فعليًا للمسار المتزامن، بما يشمل invoke_sync الذي يستعمله Scribe، مع إيقاف/تنظيف النقل وعدم قبول نجاح متأخر أو إعادة المحاولة. انتهاء المهلة بعد بدء النقل يبقى نتيجة typed محافظة على احتمال الإرسال؛ لا يكفي اكتشاف التجاوز بعد انتظار غير محدود أو ترك worker يواصل النقل بلا حد. اختبر slow/drip response محليًا وحدود الزمن والتنظيف مع الحفاظ على واجهة caller الحالية.

### LOW — فشل فحص المسافات

**المكان:** `backend/core/config.py:163` — سطر فارغ إضافي عند EOF. `git diff --check 0a0f799e HEAD` أعاد **exit 2**. أزل السطر في التصحيح؛ لم يعدّل المراجع كود التنفيذ لإخفاء الفشل.

## تغطية القبول وحدود النطاق

فُحص diff الحقيقي للـ14 ملفًا ومسارات chat/direct analysis/Scribe: عزل النقل، profile/hash/key/expiry/scope/allowlist/ZDR وegress، النتائج typed، تصنيف استثناءات SDK البنيوي، إيقاف retries، وتحرير الحجز عند الرفض المسبق. لم يظهر SDK import مباشر خارج البوابة أو كتابة نطاقية داخلها. اختبارات البروفايل البديلة معزولة؛ لم تُضعف assertions السابقة. تبقى الفجوات أعلاه مانعة لادعاء ربط النقل والرد والمهلة وفق T017.

قبول T004 يخص تقرير القياس بجودة NOT_MET، وشهادته `VERIFIED_FOR_SYNTHETIC_T004_ONLY` لا تمنح إرسالًا تشغيليًا/سريريًا. لم تُرقَّ أو تُجدَّد الشهادة. لا يُطلب هنا تنفيذ حجز workers في T018 أو مصفوفة quota في T019؛ احتفظ بحراس T016 والحسابات والعزل القائمة أثناء إصلاح T017.

## التحقق المنفذ فعليًا

1. **اختبارات T017 الصغيرة:** pytest على `backend/tests/test_ai_provider_gateway_t017.py -k 'not all_three_paths'` مع `-p no:ddtrace --no-cov -o addopts= -q --disable-warnings` — **exit 0: 5 passed, 2 deselected, 17 warnings in 3.29s**. Deselected ليست skipped.
2. **المجموعة الموسعة:** `/home/ubuntu/dentix/.venv/bin/python /tmp/t017_review_gate.py` — **exit 0: 209 passed, 27 warnings in 80.34s؛ 0 failed/skipped**. الحاضن شغّل PostgreSQL14 مؤقتًا على loopback وقاعدة اختبار منفصلة، وحذف متغيرات DB/provider الموروثة، وضبط TEST_DATABASE_URL وDENTIX_REQUIRE_PG_TESTS=1 وHF/Transformers offline، ومنع الشبكة غير المحلية عبر pytest plugin. أُنشئ public schema عبر `Base.metadata.create_all`؛ هذا ليس إثبات Alembic upgrade أو RLS جديد. الاختبارات مختلطة unit/mocks/SQLite/PG حسب fixtures، وليست كل209 HTTP أو PostgreSQL. أُوقف العنقود ونُظفت ملفاته. السجل: `/tmp/dentix-t017-revision-d56b4aee-pytest.log`.

   أمر pytest داخل الحاضن: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings -p t017_network_guard` مع الملفات:

   ```text
   backend/tests/test_ai_provider_gateway_t017.py
   backend/tests/test_ai_egress_policy.py
   backend/tests/test_ai_deidentification.py
   backend/tests/test_ai_prompt_egress_compatibility.py
   backend/tests/test_groq_model_compatibility.py
   backend/tests/test_ai_truthful_outcomes.py
   backend/tests/test_ai_t016_privacy_context.py
   backend/tests/test_ai_egress_accounting.py
   backend/tests/test_commercial_completion.py
   backend/tests/test_commercial_plan_completion.py
   backend/tests/test_promotion_ai_policy.py
   backend/tests/test_commercial_release_hardening.py
   backend/tests/test_ai_provider_integration_pr08.py
   backend/ai/tests/test_tool_executor.py
   backend/tests/test_ai_tool_catalog_contract.py
   backend/tests/test_ai_tool_rbac.py
   backend/tests/test_ai_session_isolation.py
   backend/tests/test_pr01_stale_session_context.py
   ```

3. **التجارب المستقلة الثلاث:** `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 /home/ubuntu/dentix/.venv/bin/python /tmp/t017_gateway_boundary_probes.py` — **exit 0** يعني نجاح إعادة إنتاج العيوب، لا نجاح المنتج. أكدت SDK endpoint/auth override في sync/async، finish reasons الثلاثة، وdeadline المتزامن أعلاه. SDK `groq 1.6.0` و`httpx 0.28.1`. مفاتيح وprofiles مصطنعة ونقل بديل/loopback فقط؛ لم تُعدَّل ملفات runtime أو اختبارات المستودع.
4. **Ruff على ملفات Python الـ12 المتغيرة:** `/home/ubuntu/dentix/.venv/bin/ruff check` مع provider_gateway/config/core/ai_service/scribe_service وملفات الاختبار السبعة المتغيرة — **exit 0: All checks passed**. **diff --check للمرشح: exit 2** بسبب ملاحظة EOF؛ لا يُوصف بأنه نظيف.
5. `git bundle verify /home/ubuntu/dentix-t017-a04-provider-gateway.bundle` وlist-heads — **exit 0**؛ الحزمة الأصلية تحفظ HEAD=d56b4aee وتتطلب base=0a0f799e، تنفيذ فقط. حزمة المراجع تحفظ مرجعي التنفيذ والتخطيط بعد وثائق المراجعة.
6. التخطيط بلا runtime diff مقابل04cfaf0c في backend/ai/core/models/routers/services/schemas/alembic/scripts وfrontend. الشجرتان نظيفتان قبل وثائق المراجع؛ لم يُغير المراجع runtime المرشح.

## القرار والخطوة التالية

**CHANGES_REQUIRED / PARTIAL:** أعد T017 فقط للتصحيح والاختبارات المذكورة، ثم READY_FOR_REVIEW على رأس جديد مع base/head والأوامر/exit codes وحزمة متحقق منها. T018/T019 لم تصبحا مؤهلتين للبدء من هذا التسليم. لا provider حي أو بيانات حقيقية أو تكلفة أو push/PR/merge/deploy. بوابات CI/المالك والتشغيل الحي وASR/purge والمراجعة النهائية باقية.
