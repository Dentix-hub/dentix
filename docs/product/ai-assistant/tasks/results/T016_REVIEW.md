<!-- CLASSIFICATION: ACTIVE -->
# T016 — مراجعة Codex على f3b538f5

```text
Task / Slice: T016 / A04
Reviewed execution base: a835c339fcd5cc2f8aa587a50e0094d487307a29
Reviewed execution head: f3b538f5c383a2ffc89ee95aaa4c6a9df4ae83b1
Planning delivery head: 1e24decd21fcc62aae5532b01c1f361268650a24
Outcome: CHANGES_REQUIRED
Review status: DONE; task status: PARTIAL — two HIGH findings
```

## الملاحظات المطلوبة

1. **HIGH — المريض النشط يطغى على هوية مختلفة مذكورة صراحة في الطلب.**
   **الموضع:** `backend/ai/privacy/context_resolver.py:189-209`، وربطه في `backend/services/ai_service.py:383-425`؛ و`AIAgent.process` يعيد تفضيل active_patient_name أيضًا.
   عند وجود active_patient_id مسموح، يعيد resolver المريض النشط قبل استخراج الاسم الصريح في النص. زرعت مريضين مصطنعين ظاهرين لنفس المستخدم داخل العيادة: A «كريم عادل منصور» وB «ليلى سامح زاهر». استدعاء `resolve_patient(text="راجع ملف ليلى سامح زاهر", active_patient_id=A, active_patient_name=A.name)` أعاد resolved/A. بعد ذلك شغلت `AIService.process_query` نفسه على PostgreSQL وحواجز الخطة والحصة الحقيقية؛ بقي session.active_patient_id=A رغم أن الطلب عن B. لم تكن هناك كتابة طبية في التجربة؛ الخلل المثبت هو ربط سياق الهوية خطأ قبل تجهيز الإجراء، وليس دعوى تعديل سجل مريض فعلي. هذا يخالف قصد T016 وSPEC §2 وD06/D11، ولا يكفي أن A نفسه مسموح للمستخدم.
   **المطلوب:** حل أي مرجع صريح في الطلب الحالي أولًا (ID أو اسم) مع إعادة فحص الإذن؛ عند تعارضه مع السياق النشط احسمه محليًا أو اطلب اختيارًا واضحًا وفق العقد، ولا تعُد إلى A بصمت. المرجع الغامض أو المخفي أو غير الموجود لا يرث المريض النشط. اجعل نتيجة الربط المعتمدة واحدة في الخدمة والوكيل بدل إعادة استنتاج المريض من state/الاسم في كل طبقة. أضف اختبارات عبر service على PostgreSQL: A نشط ثم B صريح، اسم متعدد المطابقات مع A نشط، ومعرف/اسم غير مصرح، مع assertions على هوية السياق والمسودة/الاستجابة وعدم side effects؛ استكمال السؤال دون مرجع جديد يمكنه استخدام السياق المسموح.

2. **HIGH — هوية ومُعرّفات محلية تصل مكشوفة إلى حدود نقل المزوّد في deidentified.**
   **الموضع:** `backend/ai/privacy/context_resolver.py:230-232` يعيد none عند اسم مرشح بلا تطابق؛ `backend/services/ai_service.py:405-437` يسمح بالاستمرار ويرسل text الخام؛ `backend/ai/privacy/scrubber.py:36-46` و`backend/services/ai_egress_policy.py:21-37` لا يغطيان الهوية المعلومة/غير المحسومة بعقد موحد.
   أثبتت تجربة process_query الحقيقية مع النقل الخارجي وحده مستبدلًا بـfake transport، دون إلغاء commercial/quota/agent/egress:
   - بعد تفريغ السياق، `راجع patient_id: <B.id>` يُحل إلى B المصرح به محليًا، لكن `patient_id: <B.id>` نفسه يبقى في messages المرسلة للنقل. النمط الحالي لا يغطي patient_id بالشرطة السفلية، والأرقام المحلية القصيرة لا تلتقطها قواعد 10–14 رقمًا. هذه هوية حقيقية داخل قاعدة الاختبار يجب أن تبقى محلية وفق **D05**، وليست قياس سن أو سعر يجوز طمسه عشوائيًا.
   - `راجع ملف سليم هاني زاهر` يحمل اسمًا صريحًا مصطنعًا غير موجود في القاعدة. resolver يعيد none بدل حالة عدم حسم تستوجب توضيحًا؛ زاد provider.call_count وظهر الاسم الكامل بلا إخفاء في messages. حتى النص ذو الصياغة المدعومة لا يفشل مغلقًا عندما لا يُحل الاسم.
   - في حالة A/B من الملاحظة الأولى ظهر اسم B كاملًا أيضًا في الحمولة لأن known_pii تحوي A فقط.
   - سجل assistant عادي يحتوي JSON لنتيجة أداة سابقة، مثل `{"patient_name":"منى عادل سالم","phone":"01012345678"}`، مرّ عبر process_query إلى transport بالاسم الكامل؛ أُخفي الهاتف وحده. لم يمر هذا المصدر الفعلي على helper sanitize_tool_output، وهو مثال خروج حساس من history حتى مع سؤال عام بلا اسم مريض جديد.
   **المطلوب:** مرّر الهوية والمراجع المحلية الموثوقة وaliases الطلب إلى بناء السياق النهائي، واحفظ الأصل محليًا فقط. ميّز السؤال العام الخالي من مرجع مريض عن اسم/هوية صريحة غير محسومة؛ الثانية تحتاج توضيحًا محليًا دون dispatch ودون استهلاك inference. لا تكتفِ بإضافة regex لـpatient_id أو قوائم أمثلة؛ افحص user/history/RAG والسياق وأي tool output يدخل prompt عند الحد النهائي مع الحفاظ على النفي وأرقام الأسنان والقياسات والمبالغ. `sanitize_tool_output` حاليًا يُستدعى من اختبار منفرد فقط (لا caller إنتاجي)، فلا يُعد وحده دليلًا على حماية كل مصادر الخروج. أثبت ذلك بتجارب service→agent→prepare_ai_messages→transport، تشمل معرفات عربية/إنجليزية قصيرة وصيغ الأسماء المختلفة وبيانات التاريخ/المراجع، مع zero dispatch والتسوية الصحيحة عند الفشل المحلي. لا تغيّر policy إلى contracted أو تفترض اكتمال ضمانات المزوّد.

## تغطية القبول والاختبارات المنفذة

- فُحص diff المهمة ومسارات التنفيذ المتغيرة والبطاقة وD05/D06/D11، مع تتبع تجميع messages قبل `client.chat.completions.create`. استخراج التسجيل محليًا قبل scrub (ASCII/هندي) ورفض دور system من التاريخ وعزل خريطة aliases والأنماط المختبرة نجحت. حل الهوية والتوضيح وفحص كل المصادر **جزئيان** بسبب المثالين أعلاه؛ نجاح regex أو عينة الهاتف وحدهما ليس قبول الخصوصية.
- شغلت مجموعة التسليم الموسعة مع اختبارات الحفاظ على العقود/الصلاحيات/صدق النتائج: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_ai_t016_privacy_context.py backend/tests/test_ai_deidentification.py backend/tests/test_ai_egress_policy.py backend/tests/test_ai_egress_accounting.py backend/tests/test_ai_session_isolation.py backend/ai/tests/test_tool_executor.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py` — **exit 0؛ 101 passed, 15 warnings in 35.58s؛ 0 failed/skipped**. PostgreSQL14 مؤقت فعلي لحالات PG مع TEST_DATABASE_URL باسم اختبار وDENTIX_REQUIRE_PG_TESTS=1؛ متغيرات DB البديلة الموروثة محذوفة، HF/Transformers offline، ولا transport خارجي حي. بعض الاختبارات unit/mocks/SQLite بحسب تصميمها؛ لا توصف الـ101 كلها بأنها اختبارات RLS فعلية. سجل مساعد: `/tmp/dentix-t016-codex-pytest.log`.
- تجربة مستقلة أعادت استعمال إعداد plan/tenant/async DB من fixtures السياسة/المحاسبة، مع بيانات مرضى مصطنعة جديدة: `ContextResolver` و`AIService` وcommercial guard والحجز والتسوية و`AIAgent` و`prepare_ai_messages` كلها حقيقية. استُبدل اتصال المزوّد وحده بالنقل البديل الموجود في fixture، وRAG search بمصدر اختبار فارغ، كما في اختبارات الخروج القائمة. caller إداري مصرح له بالمريضين؛ لا ادعاء اختبار دور DB مقيد/RLS أو تسرب عابر للعيادات في هذه التجربة. أثبتت A بدل B ثم خروج اسم B، وحل B عبر ID مع خروج المعرف نفسه، واسمًا غير محسوم مع dispatch وظهور الاسم عند حدود النقل، واسم patient_name من JSON في history مع إخفاء الهاتف فقط. **exit 0 للحاضن يعني نجاح إعادة إنتاج العيبين، لا اجتياز الخصوصية.** لا تعديل لملفات التنفيذ أو الاختبارات في المستودع. سجل مساعد: `/tmp/dentix-t016-codex-probes.log`. حاضنا الاختبارات والتجربة أوقفا PostgreSQL وحذفا مجلداته في finally.
- Ruff بالأمر الفعلي `/home/ubuntu/dentix/.venv/bin/ruff check backend/ai/privacy/scrubber.py backend/ai/privacy/context_resolver.py backend/ai/validation_layer.py backend/ai/agent/intent_detector.py backend/ai/agent/core.py backend/services/ai_egress_policy.py backend/services/ai_service.py backend/tests/test_ai_t016_privacy_context.py` — **exit 0؛ All checks passed**. `git diff --check a835c339 HEAD` — **exit 0**.
- `git bundle verify /home/ubuntu/dentix-t016-a04-privacy-context.bundle` و`list-heads` — **exit 0**؛ تحتوي HEAD=f3b538f5 وتحتاج a835c339. الحزمة التنفيذية لا تحتوي planning head=1e24decd؛ سيحفظ bundle المراجعة كلا الفرعين ولا يُنسب ذلك لحزمة التسليم الأصلية.
- A03 بقيت على a835c339، و`git diff --quiet a835c339 f3b538f5 -- backend/models backend/alembic backend/core backend/scripts backend/services/assistant_storage.py backend/services/assistant_conversations_service.py backend/schemas/assistant_conversations.py frontend` — **exit 0**. التخطيط بلا diff runtime مقابل 04cfaf0c على المسارات المتفق عليها، والشجرتان نظيفتان قبل وثائق المراجع. التغيير في agent/service/egress/privacy/intent والتحقق فقط؛ لا تعديل جداول أو migrations أو السجلات المالية/الطبية القديمة. اختبار corpus الحالي يستخدم 15 حالة مع رقم هاتف مصطنع، لا يثبت جودة/خصوصية corpus الكامل.

## حدود النتيجة والخطوة التالية

قبول T007–T015 السابق باقٍ؛ المراجع لا يصلح runtime نيابة عن Flash. تظل Free/privacy وASR غير معتمدين، وبوابات W_infra/M_ops والحفظ الحي وpurge باقية. لا استدعاء مزوّد حقيقي أو بيانات حقيقية أو مفاتيح حقيقية أو DB مستضاف أو تكلفة إضافية أو push/PR/merge/deploy.

Next action: تصحيح **T016 فقط** على فرع A04 نفسه ثم READY_FOR_REVIEW. T017 وما بعدها NOT_STARTED، وتبعيات T004/Free/privacy الناقصة لا تُتجاوز حتى لو قبلت T016 لاحقًا.
