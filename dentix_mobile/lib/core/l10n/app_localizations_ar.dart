// ignore: unused_import
import 'package:intl/intl.dart' as intl;
import 'app_localizations.dart';

// ignore_for_file: type=lint

/// The translations for Arabic (`ar`).
class AppLocalizationsAr extends AppLocalizations {
  AppLocalizationsAr([String locale = 'ar']) : super(locale);

  @override
  String get appTitle => 'دنتكس';

  @override
  String get login => 'تسجيل الدخول';

  @override
  String get email => 'البريد الإلكتروني';

  @override
  String get password => 'كلمة المرور';

  @override
  String get invalidEmail => 'البريد الإلكتروني غير صالح';

  @override
  String get invalidPassword => 'كلمة المرور يجب أن تكون 6 أحرف على الأقل';

  @override
  String get loginFailed => 'فشل تسجيل الدخول، يرجى التحقق من البيانات';

  @override
  String get dashboard => 'لوحة التحكم';

  @override
  String get patients => 'المرضى';

  @override
  String get appointments => 'المواعيد';

  @override
  String get more => 'المزيد';

  @override
  String get settings => 'الإعدادات';

  @override
  String get logout => 'تسجيل الخروج';

  @override
  String get search => 'بحث';

  @override
  String get loading => 'جاري التحميل...';

  @override
  String get error => 'حدث خطأ';

  @override
  String get retry => 'إعادة المحاولة';

  @override
  String get totalPatients => 'إجمالي المرضى';

  @override
  String get todayAppointments => 'مواعيد اليوم';

  @override
  String get todayRevenue => 'إيرادات اليوم';

  @override
  String get welcome => 'مرحباً بك في دنتكس';

  @override
  String get pleaseLogin => 'يرجى تسجيل الدخول للمتابعة';

  @override
  String get welcomeBack => 'مرحباً بعودتك!';

  @override
  String get noAppointmentsToday => 'لا توجد مواعيد اليوم';

  @override
  String get searchPatients => 'بحث عن مريض...';

  @override
  String get noPatientsFound => 'لم يتم العثور على مرضى';

  @override
  String get addFirstPatient => 'أضف أول مريض للبدء';

  @override
  String get addPatient => 'إضافة مريض';

  @override
  String get newAppointment => 'موعد جديد';

  @override
  String get calendarView => 'عرض التقويم';

  @override
  String get selectDate => 'حدد تاريخاً لعرض المواعيد';

  @override
  String get noAppointments => 'لا توجد مواعيد';

  @override
  String get tapToAddAppointment => 'اضغط على الزر لإضافة موعد';

  @override
  String get appearance => 'المظهر';

  @override
  String get darkMode => 'الوضع الليلي';

  @override
  String get language => 'اللغة';

  @override
  String get account => 'الحساب';

  @override
  String get changePassword => 'تغيير كلمة المرور';

  @override
  String get notifications => 'الإشعارات';

  @override
  String get about => 'حول التطبيق';

  @override
  String get version => 'الإصدار';

  @override
  String get helpSupport => 'المساعدة والدعم';

  @override
  String get cancel => 'إلغاء';

  @override
  String get confirmLogout => 'هل أنت متأكد من تسجيل الخروج؟';

  @override
  String get dentalManagement => 'نظام إدارة عيادات الأسنان';

  @override
  String get profile => 'الملف الشخصي';

  @override
  String get treatments => 'العلاجات';

  @override
  String get history => 'السجل';

  @override
  String get contactInfo => 'معلومات التواصل';

  @override
  String get personalInfo => 'المعلومات الشخصية';

  @override
  String get medicalInfo => 'المعلومات الطبية';

  @override
  String get medicalHistory => 'التاريخ الطبي';

  @override
  String get allergies => 'الحساسية';

  @override
  String get notAvailable => 'غير متوفر';

  @override
  String get noMedicalHistory => 'لا يوجد تاريخ طبي مسجل';

  @override
  String get noAllergies => 'لا يوجد حساسية مسجلة';

  @override
  String get noTreatments => 'لا توجد علاجات بعد';

  @override
  String get historyComingSoon => 'سجل المواعيد قريباً';

  @override
  String get themeSystem => 'افتراضي النظام';

  @override
  String get themeLight => 'فاتح';

  @override
  String get themeDark => 'داكن';

  @override
  String get theme => 'السمة';

  @override
  String get security => 'الأمان';

  @override
  String get financialOverview => 'النظرة المالية العامة';

  @override
  String get recordPayment => 'تسجيل دفعة';

  @override
  String get revenue => 'الإيرادات';

  @override
  String get expense => 'المصروفات';

  @override
  String get netIncome => 'صافي الدخل';

  @override
  String transactionNumber(int number) {
    return 'معاملة رقم $number';
  }

  @override
  String get amount => 'المبلغ';

  @override
  String get date => 'التاريخ';

  @override
  String get patientId => 'رقم المريض';

  @override
  String get description => 'الوصف';

  @override
  String get requiredField => 'هذا الحقل مطلوب';

  @override
  String get invalidAmount => 'يرجى إدخال مبلغ صحيح';

  @override
  String get invalidNumber => 'يرجى إدخال رقم صحيح';

  @override
  String get paymentRecorded => 'تم تسجيل الدفعة بنجاح';

  @override
  String get prescriptions => 'الوصفات الطبية';

  @override
  String get createPrescription => 'إنشاء وصفة طبية';

  @override
  String get noPrescriptions => 'لا توجد وصفات طبية بعد';

  @override
  String get medications => 'الأدوية';

  @override
  String get addMedication => 'إضافة دواء';

  @override
  String get medication => 'دواء';

  @override
  String get medicationId => 'رقم الدواء';

  @override
  String get dosage => 'الجرعة';

  @override
  String get frequency => 'التكرار';

  @override
  String get duration => 'المدة';

  @override
  String get noMedicationsAdded => 'لم تتم إضافة أدوية بعد';

  @override
  String get addAtLeastOneMedication => 'يرجى إضافة دواء واحد على الأقل';

  @override
  String get prescriptionCreated => 'تم إنشاء الوصفة الطبية بنجاح';

  @override
  String get labOrders => 'طلبات المعمل';

  @override
  String get createLabOrder => 'إنشاء طلب معمل';

  @override
  String get noLabOrders => 'لا توجد طلبات معمل بعد';

  @override
  String get dueDate => 'تاريخ الاستحقاق';

  @override
  String get overdue => 'متأخر';

  @override
  String get all => 'الكل';

  @override
  String get statusPending => 'قيد الانتظار';

  @override
  String get statusInProgress => 'قيد التنفيذ';

  @override
  String get statusCompleted => 'مكتمل';

  @override
  String get statusCancelled => 'ملغى';

  @override
  String get featureComingSoon => 'قريباً';

  @override
  String patientNumber(int number) {
    return 'مريض رقم $number';
  }

  @override
  String get labName => 'اسم المعمل';

  @override
  String get workItems => 'بنود العمل';

  @override
  String get addWorkItem => 'إضافة بند عمل';

  @override
  String get workItem => 'بند العمل';

  @override
  String get workType => 'نوع العمل';

  @override
  String get quantity => 'الكمية';

  @override
  String get material => 'المادة';

  @override
  String get shade => 'درجة اللون';

  @override
  String get noWorkItemsAdded => 'لم تتم إضافة بنود عمل بعد';

  @override
  String get addAtLeastOneWorkItem => 'يرجى إضافة بند عمل واحد على الأقل';

  @override
  String get labOrderCreated => 'تم إنشاء طلب المعمل بنجاح';

  @override
  String get currentPassword => 'كلمة المرور الحالية';

  @override
  String get newPassword => 'كلمة المرور الجديدة';

  @override
  String get confirmPassword => 'تأكيد كلمة المرور';

  @override
  String get passwordTooShort => 'كلمة المرور يجب أن تكون 6 أحرف على الأقل';

  @override
  String get passwordsDoNotMatch => 'كلمتا المرور غير متطابقتين';

  @override
  String get passwordChanged => 'تم تغيير كلمة المرور بنجاح';

  @override
  String get passwordChangeFailed => 'فشل تغيير كلمة المرور';

  @override
  String get fullName => 'الاسم الكامل';

  @override
  String get phone => 'رقم الهاتف';

  @override
  String get dateOfBirth => 'تاريخ الميلاد';

  @override
  String get gender => 'الجنس';

  @override
  String get address => 'العنوان';

  @override
  String get notes => 'ملاحظات';

  @override
  String get save => 'حفظ';

  @override
  String get male => 'ذكر';

  @override
  String get female => 'أنثى';

  @override
  String get appointmentCreated => 'تم إنشاء الموعد بنجاح';

  @override
  String get noInfoAvailable => 'لا توجد معلومات متاحة';

  @override
  String get currency => 'ج.م';

  @override
  String get financial => 'المالية';

  @override
  String get pendingAppointments => 'المواعيد المعلقة';

  @override
  String get userFallback => 'مستخدم';

  @override
  String get patientAdded => 'تمت إضافة المريض بنجاح';

  @override
  String get startTime => 'وقت البدء';

  @override
  String get endTime => 'وقت الانتهاء';

  @override
  String get procedure => 'الإجراء';

  @override
  String get enterPatientId => 'أدخل رقم المريض مباشرة';

  @override
  String get unknown => 'غير معروف';

  @override
  String get general => 'عام';

  @override
  String get confirmCancelAppointment => 'هل أنت متأكد من إلغاء هذا الموعد؟';

  @override
  String get yes => 'نعم';

  @override
  String get completeAppointmentQuestion => 'إتمام الموعد؟';

  @override
  String get markAppointmentCompleted => 'هل تريد تحديد هذا الموعد كمكتمل؟';
}
