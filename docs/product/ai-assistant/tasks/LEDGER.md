<!-- CLASSIFICATION: ACTIVE -->
# سجل مهام Flash ومراجعات Codex

تاريخ إعداد الحزمة: 2026-11-11. الخطة معتمدة؛ **T001–T003 وT005–T015 مقبولة محليًا؛ بطاقات A02 وA03 مكتملة محليًا ومحفوظة على فرعيهما؛ أحدث قبول A03 على `feat/ai-assistant-a03-state` (`/home/ubuntu/dentix-ai-assistant-a03`) وفرع التخطيط `docs/ai-assistant-redesign-plan` خالٍ من تعديلات runtime. حساب المزود وجدوى الصوت PARTIAL وسياسة الاحتفاظ التشغيلية PENDING**. إجمالي 50: 41 داخل A01–A08 و9 توسعات لاحقة.

NOT_STARTED → READY_FOR_REVIEW → ACCEPTED، أو PARTIAL/BLOCKED من المنفذ وCHANGES_REQUIRED/NEEDS_EVIDENCE من المراجع. القبول يخص head محددًا ويكتبه Codex؛ لا يكفي نجاح test أو وجود commit.

## ترتيب المهام

التبعيات أدناه يجب أن تكون مقبولة. اختر مهمة مؤهلة واحدة؛ الترتيب الرقمي يساعد ولا يبرر تجاوز متطلب ناقص. T005 مقبولة كتقرير جدوى PARTIAL دون اعتماد الصوت؛ T006 مقبولة كجرد وتصميم مع بقاء حفظ المحادثات الحي وتطهير شواهد الحذف غير معتمدين حتى إثبات سياسة الاحتفاظ والفرض. T007–T010 مقبولة على فرع التنفيذ `feat/ai-assistant-a02-contracts`؛ بطاقات A02 مكتملة محليًا، مع حفظ بوابات التشغيل وCI والمالك. T011 مقبولة على `2c53ab53` وT012 على `2de7b925` وT013 على `e0df7a92` وT014 على `c2fc1de4` بعد إغلاق عقد NULL/INDEFINITE وفق T006 وإثبات التشفير عبر عمليات مستقلة. T015 مقبولة على `3e850420` بعد إغلاق الملاحظات الثلاث واختبار الأنواع الستة؛ تمت مراجعة تغطية A03 التراكمية وبطاقاتها مكتملة محليًا دون اعتماد التشغيل الحي. T016 مقبولة على `87fdb63d` بعد إغلاق تصادم بصمة idempotency مع استمرار aliases المعزولة وتنقيح مصادر السياق والحفاظ على المعنى السريري؛ قبول T016 يخص الكود؛ أهلية حساب التقييم موثقة منفصلًا في T002. لا بدء تلقائي لمهمة لاحقة. T004 أصبحت مؤهلة لتجربة مصطنعة محدودة فقط بشهادة الحساب المرتبطة بالمفتاح والصلاحية؛ T004 مقبولة كتقرير قياس بجودة NOT_MET؛ T017 مقبولة محليًا على cbc01945؛ T018 مؤهلة باختبارات PostgreSQL ونقل بديل، دون توسيع شهادة T004 لإرسال سريري. T034 ما زالت تحتاج ASR مقبول الجودة والخصوصية، ولا اعتماد تشغيل حي من شهادة التقييم.

| المهمة | الشريحة | النتيجة | التبعيات | بوابة إضافية | الحالة | Reviewed head / evidence |
|---|---|---|---|---|---|---|
| [T001](T001.md) | A01 | ثبّت نسخة البداية ومصفوفة المسارات الفعلية | — | — | ACCEPTED | `79bd8006d5688e9780d16a4aeba0a46f6b7a503f` / [مراجعة Codex](results/T001_REVIEW.md) |
| [T002](T002.md) | A01 | أثبت أهلية حساب مجاني وسياسة بياناته دون inference | T001 | — | ACCEPTED | `2154514a198b39733e50b881ccfff0358a2a6d82` / [قبول Codex للتقرير](results/T002_REVIEW_2154514a.md)؛ [ملحق الأدلة](results/T002_PROFILE_ADDENDUM.md) مقبول كتقرير على `9eb87a29` / [مراجعة Codex](results/T002_PROFILE_REVIEW_9eb87a29.md)؛ [قبول profile للتقييم المصطنع فقط](results/T002_PROFILE_REVIEW_OWNER_20261114.md): Free + inference ZDR Enabled + owner key/org binding؛ صلاحية24ساعة ومجموعات الحدود غير مستقلة افتراضيًا |
| [T003](T003.md) | A01 | جمّد مجموعة التقييم ومقاطع الصوت المصطنعة | T001 | — | ACCEPTED | `3dc60aa0df9c4e3e0f344fd354342b7d94ee0744` / [قبول Codex](results/T003_REVIEW_3dc60aa0.md) |
| [T004](T004.md) | A01 | قِس الموديلين داخل الحصة المجانية المحدودة | T002, T003 | شهادة التقييم محدودة الصلاحية/النطاق؛ جودة المنتج NOT_MET | ACCEPTED | `4859f666c7cb864f4282683ec7527b6fb406f1df` / [قبول Codex](results/T004_REVIEW_4859f666.md)؛ تقرير قياس فقط: strict52%/56%، بلا اعتماد سريري |
| [T005](T005.md) | A01 | اختبر جدوى ASR محلي على الموارد الموجودة | T003 | — | ACCEPTED | `cf5f9982edaacf4a715d4983a6cb6a0ad76faa25` / [قبول Codex للتقرير](results/T005_REVIEW_cf5f9982.md)؛ ASR PARTIAL وغير معتمد |
| [T006](T006.md) | A01 | حدد دورة النسخ واستراتيجية منع عودة المحذوف | T001 | — | ACCEPTED | `7adba977fed90fc9beba1fb42805fa252ec9d79b` / [قبول Codex للتقرير](results/T006_REVIEW_7adba977.md)؛ W_infra/M_ops وlive persistence/tombstone purge: PENDING |
| [T007](T007.md) | A02 | وحّد تعريف الأداة وschema والaliases | T001, T003 | — | ACCEPTED | `2a033ec97deaafe4c4384d95e52d4bed4c30c014` / [قبول Codex](results/T007_REVIEW_2a033ec9.md)؛ execution: feat/ai-assistant-a02-contracts، planning reconciliation: 3fca998e |
| [T008](T008.md) | A02 | اربط RBAC والقدرات وسياسة التأكيد بالـcatalog | T007 | — | ACCEPTED | `a1b67e62446a797e72d82219d287321dce3c15e3` / [قبول Codex](results/T008_REVIEW_a1b67e62.md)؛ execution: feat/ai-assistant-a02-contracts |
| [T009](T009.md) | A02 | صحح ادعاءات النجاح في واتساب والتوثيق | T007 | — | ACCEPTED | `600a78efa43714de8706a7464ddad5bd1bfc624a` / [قبول Codex](results/T009_REVIEW_600a78ef.md)؛ execution: feat/ai-assistant-a02-contracts |
| [T010](T010.md) | A02 | صلح ظهور المساعد بمفاتيح الإتاحة الفعلية | T001 | — | ACCEPTED | `a7931912eff84de9abe5e90ba04e2a8371b0efc8` / [قبول Codex](results/T010_REVIEW.md)؛ بطاقات A02 مكتملة محليًا |
| [T011](T011.md) | A03 | أضف تخزين المحادثات والرسائل بعزل المالك | T008 | — | ACCEPTED | `2c53ab53f33e331d87b0b68a6faea57100343ee8` / [قبول Codex](results/T011_REVIEW_2c53ab53.md)؛ live persistence غير مفعّل |
| [T012](T012.md) | A03 | أضف مخزن المسودات وإيصالات التنفيذ | T011 | — | ACCEPTED | `2de7b92522bc9ef60729909361f03b17175eb99a` / [قبول Codex](results/T012_REVIEW.md)؛ schema فقط، لا writers |
| [T013](T013.md) | A03 | أضف request runs وإجمالي سعة المزوّد | T011 | — | ACCEPTED | `e0df7a92e311aaaaad0b7271592e0b2de6bd3994` / [قبول Codex](results/T013_REVIEW_e0df7a92.md)؛ storage فقط، لا provider gateway |
| [T014](T014.md) | A03 | أضف سجل الحذف وتشفير المحتوى المستقر | T011, T012 | — | ACCEPTED | `c2fc1de478a085bbbc8e6e236775b538ab89b6c6` / [قبول Codex](results/T014_REVIEW_c2fc1de4.md)؛ INDEFINITE، لا live/purge admission |
| [T015](T015.md) | A03 | نفّذ API محادثات المالك والاسترجاع والحذف | T011, T012, T014 | — | ACCEPTED | `3e8504203c5fa046589891306cbe910ce1f37cc5` / [قبول Codex](results/T015_REVIEW_3e850420.md)؛ بطاقات A03 مكتملة محليًا، بوابات live/purge باقية |
| [T016](T016.md) | A04 | حل الهوية محليًا ونقّح كل مصادر السياق | T007, T015 | — | ACCEPTED | `87fdb63d3c0780e91c63eafa4a4fae23fede8654` / [قبول Codex](results/T016_REVIEW_87fdb63d.md)؛ T017 مؤهلة للتنفيذ المحلي بعد قبول تقرير T004 |
| [T017](T017.md) | A04 | أنشئ بوابة مزوّد بملف Free موثق ونتائج typed | T002, T004, T007, T013, T016 | — | ACCEPTED | `cbc01945de38bac9facc62236ca2c2bb442620b0` / [قبول Codex](results/T017_REVIEW_cbc01945.md)؛ كل الملاحظات مغلقة، قبول محلي للكود دون تجديد شهادة/تشغيل حي؛ T018 مؤهلة محليًا |
| [T018](T018.md) | A04 | نفّذ حجز سعة المزوّد المشتركة بين workers | T013, T017 | — | ACCEPTED | `4e3aa7ef664847e73a56c09ae053bdf9069b36b8` / [قبول Codex](results/T018_REVIEW_4e3aa7ef.md)؛ durable system-only recovery، single deadline، headers/cooldowns عبر اليوم والدقيقة؛ 277 اختبارًا مستقلاً ناجحًا؛ قبول محلي دون تشغيل حي؛ T019 مؤهلة منفصلة |
| [T019](T019.md) | A04 | طبّق مصفوفة الحصة والـreplay وتسوية الفشل | T017, T018 | — | ACCEPTED | `e5a502b830b9baf7077c99807b8a456a04cf16f2` / [قبول Codex](results/T019_REVIEW_e5a502b8.md)؛ مصفوفة الحصة والتسوية وreplay تشغيلي، تحقق PostgreSQL مستقل 299 اختبارًا؛ T020 مؤهلة |
| [T020](T020.md) | A04 | اربط دورة المحادثة بالبوابة والتشخيص الآمن | T015, T016, T019 | — | ACCEPTED | `5b1b07e809e9ceec6f9f490f5b3626c651945247` / [قبول Codex](results/T020_REVIEW_5b1b07e8.md)؛ استرجاع مشفر وتشخيص منقح وتحقق مستقل 332 اختبارًا؛ A04 مكتملة محليًا وT021 مؤهلة |
| [T021](T021.md) | A05 | نفّذ إصدار المسودة وتعديلها وإلغاءها والتأكيد المقيد | T012, T015, T020 | — | ACCEPTED | `95f3f75b3156452237702b42ae4f789bb2f67a30` / [قبول Codex](results/T021_REVIEW_95f3f75b.md)؛ تأكيد مربوط بالنسخة والصلاحية ومعاينة حقيقية؛ 339 PG14 و36 اختبار واجهة؛ T022 مؤهلة |
| [T022](T022.md) | A05 | ثبت حجز التنفيذ وإيصال النتيجة في transaction واحدة | T021 | — | ACCEPTED | `06b4974ddaa46b82d66cbd51eb221e9acc77ad97` / [قبول Codex](results/T022_REVIEW_06b4974d.md)؛ أثر التنفيذ والإيصال في معاملة واحدة، 346 اختبار PostgreSQL مستقل؛ T023 مؤهلة |
| [T023](T023.md) | A05 | اربط تسجيل المريض بمسودة وتنفيذ حقيقيين | T022 | — | ACCEPTED | `3df555dd414c83a6eea6bc7261cd999006ba2e26` / [قبول Codex](results/T023_REVIEW_3df555dd.md)؛ استخراج محلي وتسجيل مؤكد مع إيصال واحد؛ 405 اختبار PostgreSQL و11 اختبار واجهة؛ T024 مؤهلة |
| [T024](T024.md) | A05 | اربط الحجز بالمراجعة وإعادة فحص التعارض | T022, T023 | — | ACCEPTED | `68108b3dd164278ad2ad9d0f6f126176734d31e9` / [قبول Codex](results/T024_REVIEW_68108b3d.md)؛ حجز مؤكد بقفل مشترك وفحص صلاحيات حي؛ 479 اختبار PostgreSQL ناجحًا عبر تشغيلين و14 اختبار واجهة؛ T025 التالية |
| [T025](T025.md) | A05 | احفظ الملاحظة في موضع الجلسة الصحيح بعد التأكيد | T022 | — | ACCEPTED | `e59611a2d1bc05bf86dc16e1d3edbdef19e97e1d` / [قبول Codex](results/T025_REVIEW_e59611a2.md)؛ حفظ نص مؤكد في موضعه، حماية الدمج، و511 اختبار PostgreSQL مع 82 اختبارًا سريريًا و14 اختبار واجهة؛ T026 التالية |
| [T026](T026.md) | A05 | اربط الدفعة بـBillingService وإيصال لا يتكرر | T022 | — | ACCEPTED | `2983dacaf591ebbb1076c4c5e6bb3560421b6a91` / [قبول Codex](results/T026_REVIEW_2983daca.md)؛ دفعة مؤكدة وإيصال ذري؛ 533 حالة PostgreSQL متحققة و36 اختبار مالية و15 اختبار واجهة؛ T027 التالية |
| [T027](T027.md) | A05 | مرر كتابات العلاج والمخطط القديمة عبر التأكيد | T022, T025, T026 | — | NOT_STARTED | — |
| [T028](T028.md) | A05 | أضف معاينة مؤكدة لكتابة وحذف معرفة العيادة | T022 | — | NOT_STARTED | — |
| [T029](T029.md) | A05 | نفّذ ترتيب الطلب المركب والنجاح الجزئي | T023, T024, T025, T026, T027, T028 | — | NOT_STARTED | — |
| [T030](T030.md) | A06 | ابن لوحة المحادثة وسياق المريض من مصدر حالة واحد | T010, T015, T020 | — | NOT_STARTED | — |
| [T031](T031.md) | A06 | أكمل بطاقات مراجعة الإجراءات وحالاتها | T021, T029, T030 | — | NOT_STARTED | — |
| [T032](T032.md) | A06 | اعرض المصادر والأرقام والمفقود دون اختلاق | T020, T030 | — | NOT_STARTED | — |
| [T033](T033.md) | A06 | حدّث caches وأكمل الإتاحة وRTL/LTR | T024, T025, T026, T031, T032 | — | NOT_STARTED | — |
| [T034](T034.md) | A07 | ادمج ASR المحلي المقبول بحدود موارد مؤقتة | T005, T017, T020, T033 | محرك ASR مقبول الجودة والخصوصية؛ ما زال ناقصًا | NOT_STARTED | — |
| [T035](T035.md) | A07 | صل الميكروفون ومراجعة النص والقراءة المحلية | T031, T034 | — | NOT_STARTED | — |
| [T036](T036.md) | A07 | طبق الانتهاء والحذف والتشخيص بالمدد المعتمدة | T014, T015, T020, T022 | — | NOT_STARTED | — |
| [T037](T037.md) | A07 | استبعد حالة المساعد من الأرشيف وامنع resurfacing | T006, T036 | — | NOT_STARTED | — |
| [T038](T038.md) | A08 | جهّز الانتقال من الحالة القديمة دون تنفيذها | T029, T033, T036, T037 | — | NOT_STARTED | — |
| [T039](T039.md) | A08 | ثبت تحكم الإتاحة والوقف الآمن ودليل المشرف | T034, T035, T038 | — | NOT_STARTED | — |
| [T040](T040.md) | A08 | شغّل القبول النهائي على revision مجمّد | T004, T005, T009, T018, T019, T023, T024, T025, T026, T027, T028, T029, T032, T033, T035, T037, T039 | — | NOT_STARTED | — |
| [T041](T041.md) | A08 | اجمع حزمة المراجعة التراكمية وقبول المالك | T040 | — | NOT_STARTED | — |
| [T042](T042.md) | E01 | أضف عميل Flutter للعقود المشتركة | T041 | WEB_ACCEPTED | NOT_STARTED | — |
| [T043](T043.md) | E01 | ابن تجربة الموبايل للمحادثة والمراجعة | T042 | WEB_ACCEPTED | NOT_STARTED | — |
| [T044](T044.md) | E02 | أضف معالجة إملاء مستمر محلية محدودة | T043 | E01_ACCEPTED | NOT_STARTED | — |
| [T045](T045.md) | E02 | أكمل واجهة الإملاء المستمر ومراجعته الصريحة | T044 | E01_ACCEPTED | NOT_STARTED | — |
| [T046](T046.md) | E03 | طور معرفة العيادة بمصدر وإصدار ومراجعة | T028, T045 | E02_ACCEPTED | NOT_STARTED | — |
| [T047](T047.md) | E03 | طور تحليلات مستندة لبيانات حقيقية فقط | T046 | E02_ACCEPTED | NOT_STARTED | — |
| [T048](T048.md) | E04 | أثبت جدوى تكامل واتساب مجاني ومشروع | T047 | E03_ACCEPTED | NOT_STARTED | — |
| [T049](T049.md) | E04 | ادمج الإرسال والحالة عبر خدمة مثبتة فقط | T048 | E04_FREE_PROVIDER_VERIFIED + APPROVED_TEST_RECIPIENTS | NOT_STARTED | — |
| [T050](T050.md) | E04 | اعرض نتيجة واتساب والتذكيرات بصدق | T049 | E04_FREE_PROVIDER_VERIFIED + APPROVED_TEST_RECIPIENTS | NOT_STARTED | — |

## بوابات التوسعات

| البوابة | من يثبتها وما معناها | الوضع الحالي |
|---|---|---|
| WEB_ACCEPTED | المالك يقبل إصدار الويب على exact staging revision بعد مراجعة Codex والتحقق المطلوب؛ لا يعني إذن نشر main | NOT_RUN |
| E01_ACCEPTED | قبول الموبايل للسيناريوهات الأساسية بعد T042/T043 | NOT_RUN |
| E02_ACCEPTED | قبول الإملاء المستمر بعد T044/T045 | NOT_RUN |
| E03_ACCEPTED | قبول المعرفة والتحليلات بعد T046/T047 | NOT_RUN |
| E04_FREE_PROVIDER_VERIFIED | Codex يراجع جدوى T048 وتصميم التكامل المجاني المناسب والخصوصية؛ عند عدم الجدوى يظل الإرسال غير متاح | NOT_RUN |
| APPROVED_TEST_RECIPIENTS | تفويض مالك صريح بإرسال اختبار إلى مستلمين مصطنعين محددين؛ لا يستنتج من اعتماد خطة | NOT_RUN |

لا تبدأ runtime المهمة التالية تلقائيًا. استعمل [HANDOFF](HANDOFF.md) و[REVIEW](REVIEW.md). [تغطية القرارات](COVERAGE.md) لا تمثل دليل تنفيذ.
