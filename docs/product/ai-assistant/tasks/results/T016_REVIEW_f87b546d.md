<!-- CLASSIFICATION: ACTIVE -->
# T016 — إعادة مراجعة Codex على f87b546d

```text
Task / Slice: T016 / A04
Reviewed execution base: 134798be5906e452a9b5c4e567637caf90ed49ac
Reviewed execution head: f87b546d9fe5dfd1d3b0143ddedf137b88783af0
Planning delivery head: 040fa26ab62a26ade8f95aea893cda7abf1535d1
Outcome: CHANGES_REQUIRED
Review status: DONE; task status: PARTIAL
Findings: 1 HIGH remaining
```

## إغلاق الملاحظتين السابقتين

- **CLOSED:** ناتج PatientToolAdapter.get_patient_file الفعلي يمر الآن بالتنقيح البنيوي عبر RAG وhistory، مع إخفاء patient.id/name وحفظ معرف العلاج 87 وتكلفته 460 في التجربة المستقلة. الاختبارات الجديدة تغطي أيضًا JSON المضمن في user_input ومسار helper مخرجات الأداة. لا استنتاج سلامة كل أشكال الترميز من هذه الأمثلة وحدها.
- **CLOSED:** «المريض لا يعاني من ألم» وThe patient denies diabetes أصبحتا تصلان للنقل بمعنى النفي والعَرَض كما هما؛ قواعد الأسماء/السجل لم تعد تحذفهما. positive controls للاسم والمعرف والهاتف موجودة وناجحة في المجموعة الحالية. استمرار أمثلة A→B واسم صريح غير موجود دون dispatch ومواضع patient_id=46 مقابل السن 46/التكلفة 460 نجح أيضًا في التجربة المستقلة.

## الملاحظة المتبقية

**HIGH — تجاوز حد فك JSON يرجع إلى معالجة نصية تسمح بخروج معرف محلي داخل JSON مرمّز.**

- **الموضع:** `backend/ai/privacy/context_resolver.py:378-386` في sanitize_source_text. سياق مساعد: `backend/services/ai_egress_policy.py:81-117`؛ دفاع JSON النهائي يفحص dict/list ولا يفك سلاسل JSON الموجودة في القيم.
- **السبب:** الشرط `_depth >= 3` يعامل الوصول إلى حد التحليل مثل نص عادي ويمرره إلى `_sanitize_plain_segment`. هذا يوقف المعالجة البنيوية التي تعرف patient.id، لكنه لا يرفض المصدر ولا يمنع dispatch. مرور نفس القيمة عبر دفاع egress لا يصلح ذلك لأنه يترك قيمة payload النصية كما هي. وجود حد موارد مقبول، لكن fallback لا ينبغي أن يحوّل مصدرًا لم يُفحص بنيويًا إلى مصدر معتمد للخروج.
- **إعادة الإنتاج الفعلية:** على PostgreSQL ومريض مصطنع مصرح ID=46، أخذت ناتج الـadapter الحقيقي، ثم بنيت مصدر RAG بـ:
  ```python
  nested = json.dumps(adapter_result, ensure_ascii=False, default=str)
  for _ in range(4):
      nested = json.dumps({"payload": nested}, ensure_ascii=False)
  ```
  مصدر RAG البديل أعاد nested، وشغلت process_query بسؤال عام. زاد provider.call_count ووصلت الرسائل إلى fake transport. التقطت JSON الخارجي من **system message الفعلية عند النقل** وفككت حقل payload أربع مرات بـjson.loads؛ بقي `decoded["patient"]["id"] == 46` عددًا صحيحًا محليًا. إذن الإخفاء لم يصل إلى الهوية داخل المصدر، حتى لو كانت القيمة مرمّزة بعلامات اقتباس/escape. المصدر كله JSON صحيح وليس حقن SQL أو كودًا أو نوع content غير مقبول. الفحص الأول لم يثبت خروج الاسم الكامل؛ لم أعتبره finding. الدليل المصنّف هنا هو المعرف الذي ثبت بفك الحمولة المنقولة نفسها، لا دعوى تسرب أسماء أو اتصال خارجي حقيقي.
- **الأثر:** يمكن لمصدر تاريخ/RAG/نص أداة غير موثوق تجاوز حماية البنية عبر طبقات ترميز صحيحة، فتخرج هوية محلية رغم D05 ومتطلب الفشل المغلق عند تعذر التنقيح. هذه حالة في الحارس الجديد الذي يعلن حدًا صريحًا، وليست مطالبة بمعالجة غير محدودة أو دعم كل تنسيق نصي محتمل.
- **التصحيح المطلوب:** عند بلوغ ميزانية التحليل/العمق مع بقاء بنية مرمّزة لم يتحقق أمانها، أوقف الطلب بخطأ typed آمن **قبل dispatch** وحرر الحجز طبقًا للمسار القائم، أو أكمل تحققًا بنيويًا محدودًا يثبت أن الناتج لا يحمل هوية. لا يكفي رفع العدد 3 إلى عدد أكبر، ولا الرجوع إلى regex عام أو محو كل الأرقام. راجع نقاط fallback في التجهيز ودفاع egress لمنع المرور الصامت عند تجاوز الحدود. أضف regression يفشل على هذا الرأس ثم يثبت zero provider dispatch وRELEASED/عدم استهلاك وحدة إضافية لمصدر يتجاوز الحد، مع اختبارات على الحد وتحته عبر user/history/RAG/tool strings، وبقاء المصدر المدعوم والنفي والأسنان والمبالغ والقياسات سليمة.

## التحقق المنفذ

- فحص diff 134798be..f87b546d الحقيقي في resolver/scrubber/egress والاختبارين الجديدين. الاختبارات تضيف assertions ولا تزيل سابقاتها. تتبعت JSONDecoder.raw_decode وميزانية _depth وإعادة الدخول من سلاسل الأداة، ثم دفاع egress النهائي.
- الأمر الفعلي: `/home/ubuntu/dentix/.venv/bin/pytest -p no:ddtrace --no-cov -o addopts= -q --disable-warnings backend/tests/test_ai_t016_privacy_context.py backend/tests/test_ai_deidentification.py backend/tests/test_ai_egress_policy.py backend/tests/test_ai_egress_accounting.py backend/tests/test_ai_session_isolation.py backend/ai/tests/test_tool_executor.py backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_tool_rbac.py backend/tests/test_ai_truthful_outcomes.py` — **exit 0؛ 108 passed, 15 warnings in 42.01s؛ 0 failed/skipped**. PostgreSQL14 مؤقت لحالات PG مع TEST_DATABASE_URL وDENTIX_REQUIRE_PG_TESTS=1؛ متغيرات DB البديلة الموروثة محذوفة، وDATABASE_URL محلي للاستيراد وHF/Transformers offline. المجموعة مختلطة unit/mocks/SQLite/PG بحسب تصميمها وليست كلها اختبارات RLS. سجل مساعد: `/tmp/dentix-t016-revision-f87b546d-pytest.log`.
- تجربة مستقلة على plan/tenant/قاعدة PostgreSQL وcommercial/quota/agent/egress وPatientToolAdapter الحقيقيين. النقل الخارجي fake وRAG مصدر اختبار؛ caller مصرح له بالمرضى داخل عيادة الاختبار. نجحت أمثلة الإغلاق أعلاه. اختبار الافتراض الأول لخروج الاسم أعاد **exit 1** لأن الاسم لم يظهر؛ لم يُسجل كعيب مؤكد. بعد فحص البنية الفعلية، أكد الحاضن **exit 0** خروج patient.id=46 بعد فك أربع طبقات من حمولة النقل. هذا exit 0 يثبت إعادة إنتاج العيب ولا يعني اجتياز الخصوصية. لم أعد تشغيل مجموعة الـ108 بعد ذلك لأن runtime لم يتغير؛ أضيف فقط فحص الحد البنيوي الجديد. سجل مساعد نهائي: `/tmp/dentix-t016-revision-f87b546d-probes.log`. لم تتغير ملفات التنفيذ/الاختبارات في المستودع أثناء التجربة، والحاضنات أوقفت PostgreSQL وحذفت مجلداتها في finally. لا ادعاء RLS بدور DB مقيد أو اختبار API/JWT من هذه التجربة.
- `/home/ubuntu/dentix/.venv/bin/ruff check backend/ai/privacy/scrubber.py backend/ai/privacy/context_resolver.py backend/services/ai_egress_policy.py backend/tests/test_ai_t016_privacy_context.py` — **exit 0؛ All checks passed**. `git diff --check 134798be HEAD` — **exit 0**.
- `git bundle verify /home/ubuntu/dentix-t016-a04-privacy-context.bundle` وlist-heads — **exit 0**؛ HEAD=f87b546d، prerequisite=134798be. التنفيذ فقط في الحزمة الأصلية؛ bundle المراجع يحفظ التخطيط أيضًا. A03 باقية على a835c339، ولا diff في models/migrations/crypto/preflight/store/واجهات المحادثات/frontend مقابل قاعدة التصحيح. التخطيط بلا runtime diff مقابل 04cfaf0c؛ شجرتا التسليم نظيفتان قبل وثائق المراجع.

## حدود النتيجة والخطوة التالية

الملاحظتان في مراجعة a40062c1 مغلقتان على أمثلتهما، والتراجع الوحيد المصنف هنا هو fail-open عند حد التنقيح البنيوي الجديد. قبول T007–T015 باقٍ. لا provider حي أو أسرار/مرضى حقيقيون أو DB مستضاف أو تكلفة إضافية أو push/PR/merge/deploy. بوابات Free/privacy وASR وW_infra/M_ops وlive/purge باقية دون تغيير.

Next action: أصلح **T016 فقط** على فرع A04 القائم، ثم READY_FOR_REVIEW. لا تبدأ T017؛ تبعيات T004/Free/privacy ما زالت ناقصة أيضًا. لا تحول قبولًا محليًا محتملًا لاحقًا إلى تفويض تشغيل أو benchmark خارجي تلقائيًا.
