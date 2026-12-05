<!-- CLASSIFICATION: ACTIVE -->
# T017 — مراجعة فرق العمل الجاري a8f55df9

```text
Task / Slice: T017 / A04
Review date: 2026-11-16 UTC
Execution HEAD at inspection: 47a83cbbf0956c48f0459e5ca55ec3df68554a77
Last committed implementation: 4a350545524618ce705cad7ac13dd2e7a8885765
Planning HEAD at inspection: 60c022c01c200cb62745b8f8c4a25c81c00e240f
Reviewed working diff SHA-256: a8f55df9294ecbd3b7decf9ac7580543ebc1db5b25eecaace452718e88e7e6f6
Outcome: CHANGES_REQUIRED on this WIP; no commit acceptance issued
Review status: DONE
Task status: PARTIAL — implementation, final report and bundle delivery incomplete
Blocking code findings in WIP: 1 MEDIUM
```

## النسخة التي فُحصت

الطلب المرسل انتهى بسجل تشغيل/إلغاء دون بطاقة تسليم نهائية. على القرص ظل HEAD عند commit المراجع 47a83cbb، مع تعديلين غير مثبتين فقط: provider_gateway.py وtest_ai_provider_gateway_t017.py. لا pytest جارٍ وقت الفحص، وتقرير T017/LEDGER لم يعلنا تسليم تصحيح جديد. لم تُنسب نتائج هذا الفحص إلى الكود القديم 4a350545 أو47a83cbb وحده.

حُفظ الفرق كما هو في [a8f55df9.patch.gz](evidence/t017-wip-20261116/a8f55df9.patch.gz). هو gzip للـpatch الأصلي؛ SHA أعلاه للبايتات بعد فك الضغط. يحوي تغييرات runtime والاختبار كدليل غير مطبق داخل docs؛ لم ينشئ المراجع commit تنفيذ ولم يغيّر الملفين أو يضمهما إلى index.

بصمتا محتوى الملفين أثناء الاختبار:

- provider_gateway.py: `59d47b2f727a7850c8413c573764a7fc90e2b1745dcc601490126fab0254ad3d`
- test_ai_provider_gateway_t017.py: `6f468792a1d07a3186738eb8686f804034430ef299901be1cb74b0d599754c79`

بقيت بصمة diff نفسها بعد تنفيذ الاختبارات والتجربة المستقلة. حزمة المراجع تحفظ هذا snapshot إلى جانب التقرير، دون ادعاء حفظه كـruntime commit.

## ما تحقق في فرق العمل الجاري

- حُلت حالة HIGH المحددة في المراجعة السابقة: ref-counted lease يحفظ wrappers حتى انتهاء آخر طلب، وContextVar يعزل verifier لكل استدعاء. الاختبار الجديد يثبت auth/URL rejection والضابط النظيف واستعادة primary/mounts في التداخل الحتمي sync/async. الإغلاق يخص نسخة WIP هذه، ويحتاج إعادة مطابقة رأس التسليم النهائي.
- حُلت حالة خروج RuntimeError من انتظار DNS: backend يفصل resolver عن SDK worker ويوقظه عند deadline، والاختبار يثبت typed timeout وانتهاء SDK worker وعدم حدوث TCP connect متأخر عند تحرير resolver، مع الحفاظ على UNCERTAIN في Scribe.
- NOTE للصدق في التقرير: getaddrinfo الخاص بالنظام قد يبقى في helper daemon باسم dentix-dns-resolver بعد انتهاء SDK worker حتى يعود resolver. لا يرسل هذا helper طلب LLM أو يتصل TCP، لكن ذلك لا يثبت قتل استدعاء DNS نفسه. الاختبار الجديد يستثني helper من عدّ SDK workers ثم يحرره أثناء التنظيف؛ يجب وصف الحد بدقة، لا ادعاء اختفاء كل DNS threads عند المهلة.
- لا إضعاف assertions السابقة؛ الإضافتان تغطيان حالي السباق وDNS، وfinish_reason وحراس الخصوصية والمحاسبة باقية. لا schema/migrations/frontend أو provider حي.

## MEDIUM — إلغاء طلب يعيد استخدام اتصال محفوظ لا ينهي خيطه عند مشاركة العميل

**المكان في WIP:** `backend/ai/provider_gateway.py:362-385,2009-2024,2046-2058`؛ تسجيل socket يحصل في connect_tcp الجديد، وليس عند إسناد اتصال cached إلى الاستدعاء الحالي.

عند تجاوز المهلة يستعمل call_guard.abort سجل المقابس الخاصة بالطلب. إذا أُعيد استخدام اتصال موجود من pool، لا يمر الطلب بـconnect_tcp ولا يُسجل مقبسه في guard الجديد. ومع وجود lease أخرى نشطة يصبح sole_owner=False، فيتجاوز الكود shutdown على مستوى العميل. بعد محاولتي join يرجع typed timeout دون التأكد من انتهاء worker؛ لذلك يستمر I/O رغم انتهاء الاستدعاء.

**التجربة المستقلة:** Groq/HTTPX حقيقيان وHTTP/1.1 loopback keep-alive، بمفتاح/profile مصطنعين فقط:

1. طلب warm-up ناجح يترك اتصالًا محفوظًا في pool.
2. الطلب B يستخدم ذلك الاتصال بمهلة0.15 ثانية. الخادم يقطر response headers كل0.02 ثانية دون إنهائها، فيبقى داخل استقبال headers ولا يُعاد Response إلى wrapper بعد.
3. الطلب C يبدأ على العميل نفسه ويحتفظ بـlease نشطة، بمهلة أطول واتصال مستقل.
4. عاد B بـMAYBE_DISPATCHED/provider_timeout بعد **1.151 ثانية**، لكن خيطه dentix-sync-provider-worker بقي حيًا يستقبل headers. لم ينتهِ إلا بعد تحرير الخادم أثناء التنظيف. أُغلقت المقابس وانضمت كل خيوط التجربة بعد ذلك.

**الأثر:** ضمان إنهاء SDK worker لا يتحقق عند إعادة استخدام الاتصال والتداخل المدعوم. ليست التجربة كتابة طبية أو إرسالًا إلى provider خارجي أو دليل تجاوز tenant؛ الخلل في lifecycle/deadline للنقل المحلي.

**المطلوب:** اربط stream/socket المخصص حاليًا لكل طلب بسجل إلغائه حتى عند cached connections، وألغِ الطلب المنتهي دون إفساد طلب C الصحيح. لا يكفي حذف is_alive أو زيادة join أو إغلاق العميل المشترك كله. أضف اختبارًا حتميًا للـwarm connection + B/C، يثبت انتهاء worker B قبل الرجوع واستمرار C واستعادة wrappers. راجع المسار نفسه في invoke_sync/Scribe دون توسيع العمل إلى حجز سعة T018.

## التحقق الفعلي على snapshot

- `/home/ubuntu/dentix/.venv/bin/python /tmp/t017_wip_review_gate.py` — **exit0: 217 passed, 31 warnings in 82.01s؛ 0 failed/skipped**. مجموعة الـ18 ملفًا نفسها المسردة في [المراجعة الأولى](T017_REVIEW_d56b4aee.md). PostgreSQL14 جديد مستقل على loopback بمنفذ عشوائي وTEST_DATABASE_URL/DENTIX_REQUIRE_PG_TESTS=1، وHF/Transformers offline وحظر الشبكة غير المحلية. public schema عبر Base.metadata.create_all؛ لا ادعاء Alembic/RLS جديد. الاختبارات مختلطة unit/mocks/SQLite/PG، وليست كل217 HTTP/PG. أُوقف عنقود المراجع ونُظف؛ لم يُستخدم أو يُوقف عنقود Flash السابق. سجل: `/tmp/dentix-t017-revision-wip_a8f55df9-pytest.log`.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 /home/ubuntu/dentix/.venv/bin/python /tmp/t017_wip_cached_cancel_probe.py` — **exit0** لإعادة إنتاج العيب أعلاه، وليس نجاح المنتج. سجل: `/tmp/dentix-t017-wip-a8f55df9-cancel-probe.log`. SDK/HTTPX حقيقيان + loopback فقط؛ لا DNS خارجي أو inference.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/ai/provider_gateway.py backend/tests/test_ai_provider_gateway_t017.py` — **exit0: All checks passed**. `git diff --check` لفرق runtime/test — **exit0**.
- `git diff --binary -- backend/ai/provider_gateway.py backend/tests/test_ai_provider_gateway_t017.py | sha256sum` طابق snapshot قبل الاختبارات وبعدها. لم يُدّعَ نجاح bundle تصحيح Flash جديد؛ لم يكن هناك commit تنفيذ جديد لهذا الفرق عند الفحص.

## إتمام التسليم

أكمل T017 فقط من نفس worktree مع الحفاظ على التعديلين الحاليين: أصلح الحالة المتبقية، وثّق نتائج التحقق وحدود DNS بدقة، ثم أنشئ commit تنفيذ فعليًا وحدث T017.md وLEDGER وCURRENT_STATE وسلّم base/head وحزمة متحققًا منها بحالة READY_FOR_REVIEW. لا توريث قبول من نتائج snapshot إذا تغير الكود. لا T018/T019 أو مزود حي أو توسيع شهادة T004 أو push/PR/merge/deploy؛ بوابات التشغيل والمالك باقية.
