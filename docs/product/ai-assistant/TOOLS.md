<!-- CLASSIFICATION: ACTIVE -->
# مصفوفة أدوات المساعد والانتقال

المصدر: AST الملفات `backend/ai/tools/definitions.py` و`backend/ai/executor.py`
في نقطة البداية `04cfaf0c`. يوجد 32 تعريفًا افتراضيًا؛ الجدول يطابقها واحدًا بواحد.
هذا inventory وتصميم انتقال، وليس إثبات نجاح تنفيذ الأدوات أو موافقة على توسيع أي صلاحية.

## قواعد المصفوفة

- كل أداة تحتاج AI_CHAT، وعزل العيادة، وحدود ظهور المريض، وقدرتها التجارية، وفحص حدود الحقول، بالإضافة لإذن العمود.
- الأذونات هنا snapshot من المنفذ الحالي؛ عند اختلافها مع HTTP/service canonical تتم المصالحة في A02 وتوثق قبل التغيير، ولا يحل الاختلاف بإعطاء دور صلاحية مالية أو طبية جديدة.
- تعريف `allowed_roles` النصي وحده لا يملك السلطة؛ يستمد التعريف الموحد الشروط من RBAC والخدمات المعتمدة ويختبر اتفاق المسارات.
- لا تزيل مرحلة الانتقال route أو وظيفة حقيقية. القراءة المتاحة تبقى عبر facade متحقق؛ الكتابة تعود بنتيجة أو معاينة مؤكدة وفق D09، وليس تنفيذًا صامتًا.
- A02 يثبت catalog والتوافق، A04 يضيف النقل الآمن والمحاسبة، A05 يثبت التنفيذ والتأكيد، A06 يكمل عرض المصادر والنتائج.
- المرحلة اللاحقة تعني تطويرًا إضافيًا؛ لا اعتبار stub أو نجاح وهمي وظيفة مكتملة.

## التعريفات الافتراضية

| الأداة | الإذن الحالي الإضافي | النمط المستهدف والتأكيد | الانتقال والقبول الخاص |
|---|---|---|---|
| `get_patient_file` | PATIENT_READ | قراءة | A02/A06؛ حقول مرئية فقط، اختيار عند تعدد الهوية |
| `get_financial_record` | RECEIVABLE_READ | قراءة مالية | A02/A06؛ مصدر Finance V2، لا أصفار بديلة عن missing |
| `search_patients` | PATIENT_SEARCH | قراءة | A02/A06؛ tenant + visibility، حد نتائج، escaping مطابق للبحث الحالي |
| `get_patients_with_balance` | RECEIVABLE_READ | قراءة مالية | A02/A06؛ الحساب canonical والمرضى المسموحون فقط |
| `create_patient` | PATIENT_CREATE | مسودة ثم تأكيد | A05؛ بيانات محلية ومراجعة الازدواج ومنع التكرار |
| `get_appointments` | APPOINTMENT_READ | قراءة | A02/A06؛ تاريخ/منطقة زمنية وحدود ظهور المريض |
| `find_available_slots` | APPOINTMENT_READ | قراءة | A02/A06؛ عرض وقت متاح لا يمثل حجزًا ولا يكشف أسماء غير مسموحة |
| `smart_book_appointment` | APPOINTMENT_CREATE | مسودة ثم تأكيد | A05؛ اقتراحات الخدمة لا تتحول لحجز دون اختيار وتحقق تعارض جديد |
| `create_appointment` | APPOINTMENT_CREATE | مسودة ثم تأكيد | A05؛ نفس قواعد الحجز اليدوي، transaction وإيصال |
| `record_medical_note` | CLINICAL_WRITE | مسودة طبية ثم تأكيد | A05؛ قيود الكاتب/الحقول الحالية، موضع جلسة أو اختيار صريح، لا تشخيص مولد |
| `add_treatment_voice` | CLINICAL_WRITE | كتابة legacy مؤكدة | A05؛ حفظ الوظيفة الحقيقية دون inference تشخيص؛ كل دفعة مستقلة في خطوة مؤكدة، وتفعيل سريري قائم |
| `parse_medical_dictation` | غير موجود في map الحالية | تحليل لمسودة، لا حفظ | A02/A04؛ حسم الإذن مع نطاقه الطبي ودور الطبيب؛ لا default allow ولا تجاوز egress/free quota |
| `get_procedure_price` | REPORT_READ | قراءة سعر | A02/A06؛ مصالحة إذن سعر الإجراء مع endpoint واللائحة المختارة، لا توسيع تقارير الاستقبال |
| `get_dashboard_stats` | APPOINTMENT_READ | قراءة مقيّدة الحقول | A02/A06؛ الإيرادات تحتاج REPORT_READ كما في handler، وإظهار فترة المصدر |
| `get_today_payments` | PAYMENT_READ | قراءة مالية | A02/A06؛ حدود clinic-wide/domain، تاريخ العيادة |
| `get_clinic_info` | SYSTEM_CONFIG | قراءة إدارية | A02/A06؛ بيانات آمنة دون secrets أو raw إعدادات |
| `create_payment` | PAYMENT_CREATE | مسودة ثم تأكيد | A05؛ مبلغ Decimal، patient ID ثابت، BillingService، لا تغيير عمولة أو تكرار |
| `learn_clinic_info` | SYSTEM_CONFIG | كتابة معرفة مؤكدة | facade في A05؛ المصدر والتاريخ والكاتب وحدود العيادة مطلوبة؛ تطوير المراجعة في E03 |
| `list_my_knowledge` | SYSTEM_CONFIG | قراءة معرفة | A02/A06؛ tenant-scoped، تاريخ ومصدر وحدود صلاحية المعلومة |
| `forget_info` | SYSTEM_CONFIG | حذف معرفة مؤكد | A05؛ تحقق ownership، معاينة العنصر وتدقيق دون حذف محتوى عيادة أخرى |
| `get_doctor_ranking` | REPORT_READ | قراءة تقرير | A02/A06؛ الفترة والمقياس والمعادلة من خدمات التقارير |
| `compare_periods` | REPORT_READ | قراءة تقرير | A02/A06؛ الفترتان والمقارنة وخلو البيانات ظاهرة، لا نسب مخترعة |
| `get_top_procedures` | REPORT_READ | قراءة تقرير | A02/A06؛ ترتيب/فترة/حد نتائج من بيانات فعلية |
| `get_revenue_trend` | REPORT_READ | قراءة تقرير | A02/A06؛ مصدر الإيراد canonical ووقت الجلب |
| `send_appointment_reminders` | APPOINTMENT_UPDATE | غير متاح حاليًا؛ إرسال مؤكد مستقبلًا | A02 يزيل نجاح mock؛ E04 يحتاج تكامل مجاني مثبت وقواعد رسالة وموافقات وصلاحية مناسبة |
| `send_whatsapp_message` | APPOINTMENT_UPDATE | غير متاح حاليًا؛ إرسال مؤكد مستقبلًا | A02 لا يدعي sent/queued؛ E04 يحتاج نتيجة إرسال حقيقية ولا يساوي فتح رابط إرسالًا |
| `get_users_list` | SYSTEM_CONFIG | قراءة إدارية | A02/A06؛ نفس tenant والحقول المسموح بها، لا كشف email/غيره لمجرد أن النموذج طلبه |
| `get_expenses` | EXPENSE_READ | قراءة مالية | A02/A06؛ الفترة والحساب canonical؛ لا وصول طبيب تلقائي لمالية العيادة |
| `get_lab_orders` | CLINICAL_READ | قراءة سريرية | A02/A06؛ قدرة المعامل التجارية وvisibility والحدود الحالية |
| `get_recent_treatments` | CLINICAL_READ | قراءة سريرية | A02/A06؛ المرئي والنشط والتاريخ الصحيح، لا مزج مرضى |
| `get_ai_stats` | SYSTEM_CONFIG | قراءة تشغيل | A02/A07؛ نفس نطاق endpoint المعتمد، بيانات منقحة لا نصوص محادثات خاصة |
| `summarize_patient` | PATIENT_READ | قراءة/تلخيص | A04/A06؛ المصدر واضح، حفظ النفي والاشتباه، إخفاء المالي دون RECEIVABLE_READ |

## أسماء إضافية وتعارضات يجب حسمها

المنفذ يحتوي أسماء أكثر من التعريفات الـ32. لا تعتبر هذه القائمة دعوة لإتاحة أي منها تلقائيًا:

| الاسم/الفئة | القرار الهندسي في A02/A05 |
|---|---|
| `add_treatment` | alias متحقق لـadd_treatment_voice يخضع لنفس المسودة والتأكيد، ولا مسار كتابة ثانٍ |
| `analyze_medical_dictation` | alias لتحليل الإملاء؛ نفس الإذن والمحاسبة والخصوصية |
| `get_procedures_list` | مراجعة التوجيه الحالي إلى get_procedure_price ومعنى المعلمات؛ تعريف قراءة متوافق واضح إذا بقي الاسم مستخدمًا |
| `update_tooth_status` | writer حقيقي غير موجود في definitions الافتراضية؛ يبقى facade بصلاحية CLINICAL_WRITE وpreview/confirmation والـrollout الحالي، لا تحديث من ذكر السن في ملحوظة |
| `get_subscription_info` | قراءة SYSTEM_CONFIG دون تغيير باقة؛ معلومات الإتاحة من المصدر الحالي |
| `greeting` / `response` | ناتج محادثة بلا side effects؛ لا executor عام يخفي أداة مجهولة |
| `add_expense` / `update_patient_record` / `get_working_hours` | أسماء في السياسة لا يثبت catalog الحالي handler لها؛ لا تعرض كقدرات مكتملة. تستعمل مسارات المجال الحقيقية فقط إذا دخلت النطاق بتصميم منفصل |
| extensions والعينة echo | جرد discovery/config؛ لا تشغيل تلقائي من اكتشاف ملف. أي extension لازم تعريف صريح typed وإذن وقدرة واختبارات |

## أمثلة الأدوار في السيناريوهات الأولى

هذه أمثلة مشتقة من `backend/core/permissions.py`؛ field/domain checks تزيدها تقييدًا ولا تقللها.

| الدور | البحث/الملف | تسجيل مريض | حجز | دفعة | توثيق |
|---|---|---|---|---|---|
| doctor | حسب visibility | نعم | نعم | لا وفق المصفوفة الحالية | ضمن صلاحياته وموضع الجلسة |
| receptionist | حسب visibility | نعم | نعم | نعم | لا كتابة سريرية |
| accountant | قراءة مسموحة | لا | لا إنشاء | نعم | لا كتابة سريرية |
| assistant | قراءة مسموحة | لا | لا إنشاء | لا | لا كتابة سريرية |
| nurse | قراءة مسموحة | لا | لا إنشاء | لا | الملاحظات/الحقول الأساسية المسموحة حاليًا فقط؛ لا تفويض طبيب تلقائي |
| manager | حسب المصفوفة الحالية | نعم | نعم | نعم | لا CLINICAL_WRITE في المصفوفة الحالية |
| admin/super_admin | حسب آلية العيادة والصلاحيات المعتمدة | وفق RBAC | وفق RBAC | وفق RBAC | وفق RBAC وسياسات المجال؛ لا عبور عيادات من المحادثة |

المصفوفة النهائية تختبر الأدوار الفعلية والـoverrides وcommercial/rollout معًا.
تعارض Role.DOCTOR مع allowed_roles النصية في legacy لا يحل بتعديل الأدوار عالميًا دون مهمة صريحة.
