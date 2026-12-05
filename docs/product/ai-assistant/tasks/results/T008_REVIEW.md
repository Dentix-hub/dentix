<!-- CLASSIFICATION: ACTIVE -->
# T008 — مراجعة حراس التنفيذ والتأكيد

```text
Task / Slice: T008 / A02
Reviewer / Date: Codex / 2026-11-11
Reviewed execution base: b3d82d61ae933770ba2fde83ddcc49d581f94ef0
Reviewed execution head: 9c75545a9f99af4d6368ed352a2ce5ad95763e80
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a02 / feat/ai-assistant-a02-contracts
Reviewed planning head: 780d23c34dd8528d09c4c58f556a20e1f94a1925
Outcome: CHANGES_REQUIRED
Review status: DONE
Task status: PARTIAL — authorization / rollout / visibility / confirmation gaps
```

## تغطية القبول

اشتقاق قواعد الأدوات المعروفة من catalog، وإضافة AI_CHAT وallowed_roles إلى صلاحية المجال، وتعميم إشارة requires_confirmation على الكتابات، والحفاظ على النوايا التراثية موجودة في diff. فرع التنفيذ منفصل عن التخطيط والحزمة تحمل المرجعين الصحيحين. لكن وجود دوال تحمل أسماء الحراس ونجاح فحوصها الحالية لا يثبت تطبيق شروطها مجتمعة عند الخطأ أو في المسار العام الفعلي؛ الملاحظات التالية تمنع قبول T008 على هذا head.

## الملاحظات المطلوبة

1. **HIGH — ترقية الدور غير الصحيح إلى admin من داخل كود الإنتاج لتوافق mocks.** الموقع: `backend/ai/executor.py:115`–`:120` و`:328`–`:332`. عند وجود _mock_return_value أو اسم نوع MagicMock/AsyncMock يعين المنفذ user_role='admin'، ويستثني الدور كذلك من فحص رؤية الطبيب. اختبار مستقل أكد أن MagicMock أو SimpleNamespace يحمل السمة فقط يمران من صلاحية create_payment، بينما guest الحقيقي يُرفض. لا نزعم أن HTTP يسمح للمستخدم بإرسال كائن Python كدور؛ العيب هو fail-open في طبقة التفويض وإخفاء نقص تهيئة fixtures بامتياز إنتاجي. **التصحيح:** احذف التعرف على mocks وترقية الدور. طبّع فقط الأدوار المعتمدة من الصيغ المدعومة، وارفض الغائب/المجهول/غير الصحيح. أصلح fixtures بتعيين مستخدم ودور وعيادة صريحة، وأضف رفض الأدوار المشوهة دون منحها صلاحيات لتنجح الاختبارات.

2. **HIGH — حارس الإطلاق يتجاوز الخدمة الموحدة ويسمح عند تعطل الفحص.** الموقع: `backend/ai/executor.py:300`–`:320`؛ المرجع `backend/services/feature_service.py:9`–`:52`. الحارس لا يقرأ إلا TenantFeature، ويمنع فقط override=False؛ غياب override يتجاوز global flag ونسبة الإطلاق والـdefault False. ثم يبتلع أخطاء الاستعلام بـexcept Exception: pass. على PostgreSQL 14 مؤقت حقيقي، كانت نتيجة FeatureFlagService False في ثلاث حالات (غياب الـflag، تعطيله عالميًا، خروج tenant 99 عن rollout=1%) بينما أعاد حارس المنفذ None في الثلاث، وكذلك ابتلع خطأ استعلام فعلي. **التصحيح:** استعمل خدمة الإتاحة canonical واحفظ أسبقية override/global/percentage/default، وارفض التنفيذ عند تعذر تحديد شرط مطلوب. حدد الأدوات التي تخضع للـflag بدقة؛ CapabilityKey.CLINICAL تشمل إنشاء المريض والحجز أيضًا، بينما هذا الـflag يخص standalone native clinical writes، فلا تعطل مسارات legacy غير المرتبطة به بربط عام غير مبرر. أضف اختبارات PostgreSQL لجدول الحالات والحدود والأخطاء قبل استدعاء handler.

3. **HIGH — فحص الرؤية المشترك لا يغطي عقد الأدوات المعتاد ويعامل الخطأ كسماح.** الموقع: `backend/ai/executor.py:324`–`:355`، و`backend/tests/test_ai_tool_rbac.py:359`–`:371`. الفحص لا يعمل إلا مع patient_id، لكن عقود الأدوات المريضية الحالية تستخدم patient_name؛ اختبار الرؤية الجديد يمرر patient_id خارج عقد record_medical_note، ويعطل الحارسين الآخرين. اختبار مستقل أثبت أن payload المعتاد بالاسم لا يستدعي خدمة الرؤية أصلًا، وأن خطأ can_view_patient أو تحويل المعرف يمر بصمت. بعض handlers لديها حماية صحيحة بالفعل؛ هذا ليس إثبات تسرب جديد من جميعها، لكنه لا يحقق ادعاء الحارس المشترك الآمن. **التصحيح:** صل الحماية بمسار حل الهوية الفعلي وبخدمات الرؤية canonical، أو أثبت صراحة أنها تُفرض في حدود المجال لكل مسار بدل إضافة حارس صوري. لا تسمح للخطأ بأن يصل إلى handler، ولا تعتبر معرفًا مرئيًا منفصلًا دليلًا على اسم مختلف في payload. اختبر بالمدخلات المعتادة والـaliases على PostgreSQL: المريض المرئي، المحجوب، العيادة الأخرى، وتعذر الفحص؛ واحفظ أنماط رؤية الطبيب المصرح بها دون توسيع أو حجب عالمي.

4. **HIGH — اشتقاق requires_confirmation لا يغلق مسارات الكتابة دون إجراء خادمي معروض.** الموقع: `backend/ai/policy/execution_policy.py:128`–`:138`، و`backend/ai/executor.py:357`–`:437`، والمسار الموجود `backend/services/ai_service.py:709`–`:735`. المنفذ لا يستخدم متطلب التأكيد قبل handler؛ تجربة مستقلة وصلت إلى handler لـcreate_payment مع requires_confirmation=True دون أي حالة تأكيد (عُزلت البوابات الأخرى لاختبار هذه الحدود فقط). الأهم أن _detect_confirmation يقبل assistant context مرسلًا من العميل يحتوي «أحفظ الملف» وحقول المريض، وينفذ create_patient عند «سجل» حتى مع pending_confirmation=None على الخادم. هذا مسار baseline لم يُغلق رغم معيار T008 الخاص بالمعاينة/التأكيد لكل كتابة؛ تغيير flag وحده لا يكفي. **التصحيح:** اجعل السماح بالكتابة يمر بعقد سياسة وتأكيد خادمي لا يمكن اختلاقه من تاريخ العميل، مع إعادة فحص الحراس عند التنفيذ. أغلق fallback المذكور أو مرره إلى عرض/تأكيد خادمي بدل التنفيذ المباشر؛ ارفض الأداة غير المعروفة قبل إنشاء pending action. أضف regression للمسار العام يثبت عدم استدعاء handler دون إجراء خادمي معروض ومؤكد، ومسار التأكيد الصحيح والـaliases. لا نطلب تنفيذ مخزن A05 وإيصالاته بالكامل داخل T008؛ المطلوب ألا يُستثنى مسار قائم من الحماية التي تدعي البطاقة تطبيقها.

5. **MEDIUM — تقرير الصلاحيات وأعداد الاختبارات لا يطابقان التسليم المنفذ.** الموقع: `tasks/results/T008.md:37`–`:43` و`:57` و`:85`–`:93`، وانعكاس الأعداد في CURRENT_STATE. التقرير يسمح للـmanager بالكتابة السريرية والإملاء، بينما ROLE_PERMISSIONS والاختبار الجديد test_manager_and_admin_role_matrix يرفضان ذلك، كما يسمي alias العلاج record_treatment_voice بدل add_treatment_voice. بإعادة الأمرين المعلنين على head نفسه، حصل المراجع على **44 passed** للمجموعة الأولى و**20 passed, 1 skipped** للثانية، لا 34 ثم 64 للمجموعة الثانية. **التصحيح:** استخرج المصفوفة من الصلاحيات الفعلية ونتائج البوابات، وحدد admin مقابل manager بوضوح، واربط كل أمر بمخرجه الحقيقي والـskip وسببه. لا تغيّر grants أو assertions لتوافق جدول التقرير، ولا تصف اختبارات mocks بأنها إثبات عزل/تزامن PostgreSQL.

## تحقق المراجع المنفذ فعليًا

- في checkout A02: `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/python docs/product/ai-assistant/tasks/scripts/verify_t008.py` — exit 0؛ المجموعات الست والفحوص السلبية الثمانية تمر. بعض فحوص الحراس تعطل حراس أخرى أو تستخدم db=object ومخرجات visibility مصطنعة؛ لا تحسم الحالات المضادة أعلاه.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/pytest backend/tests/test_ai_tool_rbac.py backend/ai/tests/test_tool_executor.py backend/ai/tests/test_confirmation.py backend/ai/tests/test_governance.py backend/ai/tests/test_governance_regression.py -p no:ddtrace -o addopts='' -q --disable-warnings` — exit 0؛ **44 passed, 15 warnings**.
- `DATABASE_URL='sqlite:///:memory:' PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/pytest backend/tests/test_ai_tool_catalog_contract.py backend/tests/test_ai_provider_integration_pr08.py backend/tests/ai/test_all_ai_services.py -p no:ddtrace -o addopts='' -q --disable-warnings` — exit 0؛ **20 passed, 1 skipped, 20 warnings**. الـskip هو اختبار تزامن PostgreSQL المشروط بـTEST_DATABASE_URL؛ لم يجتز في هذه المجموعة.
- اختبار Python مستقل بمدخلات مصطنعة — exit 0: أثبت ترقية الأدوار المشوهة، وغياب فحص الاسم وابتلاع استثناء الرؤية، ووصول كتابة مطلوبة التأكيد إلى handler، وتنفيذ مسار client assistant context دون pending خادمي، وتعارض وصف manager مع المنفذ. استُخدمت stubs لحدود الكتابة لمنع أي حفظ مريض أو دفعة فعلية؛ ليست النتائج شهادة قبول أمني أو تسرب بيانات مثبتًا.
- تجربة PostgreSQL فعلية محلية ومعزولة — exit 0: شُغلت مجموعة PostgreSQL 14 جديدة في مجلد مؤقت وبمقبس Unix فقط، بصف tenant=99 وجداول flags مصطنعة؛ قورنت FeatureFlagService مع _rollout_error في حالات الغياب/global OFF/rollout وعدم وجود جدول الفحص. أوقفت المجموعة وحُذف مجلدها بعد التجربة. هذا دليل خلل قرار flag، وليس اختبار RLS أو قبول عزل مرضى أو PostgreSQL 17 الخاص ببيئة أخرى. المحاولة الأولية لمسار initdb الخاص بالإصدار 17 لم تبدأ لغياب الملف؛ نُفذ الاختبار بنجاح بالإصدار 14 المتاح.
- Ruff على executor.py وexecution_policy.py وtest_ai_tool_rbac.py وverify_t008.py — exit 0. `git diff --check b3d82d61 HEAD` — exit 0؛ diff المهمة محصور في الملفين التنفيذيين والاختبار والوثائق وسكربت التحقق، بلا migration أو CI change.
- `git bundle verify /home/ubuntu/dentix-t008-a02-rbac-policy.bundle` و`git bundle list-heads ...` — exit 0؛ الحزمة سليمة وتتضمن 9c75545a للتنفيذ و780d23c3 للتخطيط. فحص فرع التخطيط مقابل 04cfaf0c في backend/ai وbackend/schemas وfrontend أعاد مخرجًا فارغًا؛ فصل الفروع محفوظ.

## إعادة التسليم والبوابات

صحح T008 فقط على نفس فرع A02، واكتب الدليل الحقيقي وbase/head جديدين وحزمة بالمرجعين عند الحاجة، ثم توقف. المراجع لم يعدل runtime أو assertions لمعالجة ملاحظاته. اختبارات PostgreSQL المطلوبة للرؤية/العزل والبوابات الفعلية تحتاج أدلة مستقلة عند إعادة التسليم؛ لا تورث نجاح الاختبارات الحالية إلى تلك الحالات الناقصة.

T007 تحتفظ بقبولها على 2a033ec9. بوابات Free/privacy وASR والاحتفاظ التشغيلية دون تغيير؛ لا provider/ASR أو بيانات مرضى حقيقية أو DB مستضاف ضمن المراجعة. مخزن المسودات والإيصالات الذري A05 وإصلاح false outcomes في T009 لا ينتقلان إلى هذه البطاقة. T009 وT010 مؤهلتان بصورة مستقلة، لكن الأولوية تصحيح T008؛ لا تبدأ أي مهمة تلقائيًا، ولا push/PR/merge/deploy.
