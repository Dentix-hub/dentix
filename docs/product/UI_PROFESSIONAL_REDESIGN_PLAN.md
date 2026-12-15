# خطة تحويل واجهة DENTIX إلى تصميم إكلينيكي احترافي (Anti-AI-Slop UI Redesign Plan)

- **الحالة العامة:** `IN_PROGRESS` (`6 / 6` جولات مكتملة برمجيًا — بانتظار المراجعة البصرية لاعتماد لقطات Playwright وتشغيل بيئة Flutter)
- **تاريخ الإنشاء:** `2026-12-13`
- **الاتجاه البصري المعتمد:** **Dentix Clinical Workspace** (هادئ، عالي الثقة، قابل للمسح السريع، خالٍ من زخرفة الـ AI)
- **المراجع الحاكمة:**
  - `DENTIX_UI_PRINCIPLES.md` (المبادئ الـ 17 المعتمدة)
  - `docs/product/UI_TOKEN_CONTRACT.md` (عقد التوكنز: الألوان الدلالية، الزوايا، الظلال، التايبوجرافي، الحركة، الـ z-index)
  - `docs/product/UI_PAGE_PATTERN_CONTRACT.md` (أنماط الصفحات: `ResourceIndex`, `ObjectWorkspace`, `SchedulingWorkspace`, `FinancialWorkspace`, `SettingsWorkspace`, `AdminDataWorkspace`)
  - `docs/product/PLAN_02_TASK_LEDGER.md` (تأسيس Plan 02 وقواعد الحراسة البصرية)

---

## ثوابت غير قابلة للتنازل (Non-Negotiable Invariants)

1. **إعادة تصميم واجهة فقط (UI-Only):** ممنوع تغيير أي عقود API، أو مخطط قاعدة البيانات/Alembic، أو قواعد العمل، أو دلالات المسارات (Route contracts).
2. **عزل العيادات والصلاحيات (Tenant Isolation & RBAC):** الحفاظ الكامل على `tenant_id` والصلاحيات على الخادم والواجهة كما هي.
3. **الحفاظ على خطافات الاختبار (`data-testid`):** عدم حذف أو كسر أي `data-testid` أو خصائص `aria-*` تعتمد عليها اختبارات Vitest وPlaywright.
4. **التكافؤ الكامل للغة والوضع (AR/EN RTL + Light/Dark Parity):** كل شاشة ومكوّن يتم تعديله يجب أن يعمل بدقة في العربية (RTL) والإنجليزية (LTR)، والوضع الفاتح والداكن.
5. **تحقق صادق بعد كل جولة (Truthful Verification):** لا تُعتمد أي جولة كـ `DONE` إلا بعد تشغيل `npm run build` و`npm test` و`node scripts/check-design-system-guardrails.mjs` وتسجيل نتائجها الحقيقية في هذا الملف.

---

## لوحة التقدم الرئيسية (Master Progress Tracker)

| الجولة | النطاق الرئيسي | الحالة | تاريخ الإنجاز | بوابة التحقق | ملاحظات / PR |
|---|---|---|---|---|---|
| **الجولة 1 (Wave 1)** | الأساس، التوكنز، الـ Shell، المكوّنات المشتركة، وحذف الكود الميت | ✅ مكتملة (`DONE`) | `2026-12-13` | `build: Exit 0 · eslint: Exit 0 · 30 targeted Vitest suites: PASS · guardrails: 43→40` | تعديل 19 ملفًا وحذف 31 ملف كود ميت (بدون مساس بـ `backend/`)؛ الفحص البصري بالمتصفح بانتظار المعاينة |
| **الجولة 2 (Wave 2)** | الداشبورد الرئيسي، المساعد الذكي (`AIChat`)، الإعداد الأولي، وشاشات الدخول والخطأ | ✅ مكتملة (`DONE`) | `2026-12-13` | `build: Exit 0 · eslint: Exit 0 · 15 targeted Vitest suites (105/105): PASS · guardrails: 40 (0 new)` | إنشاء `AuthLayout.jsx` وتعديل 15 ملفًا في `frontend/` (الداشبورد، المساعد الذكي، الإعداد الأولي، الدخول/الخطأ، والترجمة AR/EN) بدون مساس بـ `backend/` |
| **الجولة 3 (Wave 3)** | الصفحات الإكلينيكية والمواعيد (`Patients`, `PatientDetails` + 5 تابات، `Appointments` + 4 عروض) | ✅ مكتملة (`DONE`) | `2026-12-13` | `build: Exit 0 · eslint: Exit 0 (0 warnings) · 18 targeted Vitest suites (160/160): PASS · guardrails: 40→39` | تعديل 34 ملفًا في `frontend/` (دليل المرضى، ملف المريض + 5 تابات، المواعيد + 4 عروض، CSS التقويم، وترجمة AR/EN) بدون مساس بـ `backend/` |
| **الجولة 4 (Wave 4)** | النظام المالي V2 (`/finance/*` — كل الصفحات والتابات وإصلاح خلل ألوان الديون/المصروفات) | ✅ مكتملة (`DONE`) | `2026-12-13` | `build: Exit 0 · eslint: Exit 0 (0 warnings) · 17 targeted Vitest suites (106/106): PASS · guardrails: 39 (0 new)` | إنشاء `financeLabels.js` وتعديل 34 ملفًا في `frontend/` (المكوّنات المالية المشتركة والغلاف، نظرة عامة، حسابات المرضى، حركات النقدية، فريق العمل، التقارير، والترجمة AR/EN) بدون مساس بـ `backend/` أو أي اختبار |
| **الجولة 5 (Wave 5)** | التشغيل والإعدادات والمستخدمين (`Labs`, `Inventory`, `Settings`, `Users`, `Profile`, `Support`, `Print`) | ✅ مكتملة (`DONE`) | `2026-12-13` | `build: Exit 0 · eslint: Exit 0 (0 warnings) · 15 targeted Vitest suites (90/90): PASS · guardrails: 39→32` | تعديل 29 ملفًا في `frontend/` (المعامل، المخزون، الإعدادات بـ 6 تابات و4 سب-تابات، المستخدمون، الملف الشخصي والأمان، الدعم، الطباعة، والترجمة AR/EN) وترحيل 7 مودالات مخصصة إلى `<Modal>` بدون مساس بـ `backend/` أو أي اختبار |
| **الجولة 6 (Wave 6)** | لوحة `Super Admin` (8 صفحات / 14 تاب) + تطبيق الموبايل (`dentix_mobile`) + الحوكمة والحراسة التلقائية | 🟡 مكتملة برمجيًا (`PARTIAL` — بانتظار المراجعة البصرية وبيئة Flutter) | `2026-12-13` | `build: Exit 0 · eslint: Exit 0 (0 warnings) · 43 Vitest suites (193/193): PASS · guardrails: 0 new (0 arbitrary-radius, 31 legacy) · Flutter CLI N/A (Node parity: PASS)` | تحديث `Super Admin` و`shared/ui` و`dentix_mobile` و`DESIGN.md` وتوسيع `check-design-system-guardrails.mjs` + إضافة `designSystemGuardrails.test.js` بدون تعديل `backend/` أو لقطات Playwright أو أي اختبار قائم |

### بروتوكول المراجعة بعد كل جولة (Post-Round Review Protocol)

بعد انتهاء أي جولة وقبل الانتقال للجولة التالية، يتم تنفيذ الآتي بالترتيب:
1. تحديث كل مربعات الاختيار `[ ]` إلى `[x]` داخل قسم الجولة المكتملة أدناه (أو توضيح أي بند مؤجَّل وسبب تأجيله).
2. تحديث حالة الجولة وتاريخها وبوابة التحقق في **لوحة التقدم الرئيسية**.
3. إضافة سجل جديد في قسم **سجل المراجعة بعد كل جولة (Round Review Log)** بالملفات المعدّلة وأوامر التحقق ونتائجها الفعلية (exit codes).
4. مراجعة `git diff` للتأكد من البقاء داخل نطاق الجولة وعدم وجود تراجع بصري في Light/Dark وAR/EN.

---

## الـ 10 قواعد المرجعية للتصميم الاحترافي في DENTIX (Anti-AI-Slop Rules)

1. **لا تدرّجات ولا هالات ضوئية (No Gradients / Aurora Blobs):** الالتزام بقاعدة `60% خلفية محايدة / 30% أسطح وحدود / 10% لون براند واحد` للإجراءات الأساسية والحالات النشطة فقط. منع `bg-gradient-*` وهالات `blur-[100px]` وتعبئة `<linearGradient>` الزخرفية في الرسوم البيانية.
2. **اللون دلالي فقط (Semantic Color & Alert-Fatigue Prevention):** الأحمر للخطر/المتأخرات فقط، الكهرماني للتنبيه، الأخضر للنجاح/التحصيل الفعلي. حذف مربعات الأيقونات الملوّنة بـ 4 ألوان عشوائية — **وممنوع نهائيًا ظهور الديون أو المصروفات أو تكاليف المعمل باللون الأخضر**.
3. **تسلسل بصري واضح وكسر رتابة الـ 4 كروت المتساوية:** إبراز رقم بطل واحد (`Hero KPI`) + مؤشرات ثانوية مدمجة، ومنع تكديس 6–10 كروت إحصائية متساوية فوق بعض.
4. **إلغاء «كارت داخل كارت» (Kill Card-in-Card Nesting):** استبدال الكروت المتداخلة (3–5 مستويات) بفواصل `divide-y border-border` وتباين هادئ بين `bg-surface` و`bg-surface-subtle`.
5. **قاعدة «الحدّ أو الظل — مش الاتنين معاً» + زوايا منضبطة:** الكروت الثابتة تأخذ حد `1px` بدون `shadow-sm`؛ الظلال (`shadow-medium`/`shadow-high`) للعناصر الطافية فقط (`Popover`, `Drawer`, `Modal`). الالتزام بتوكنز الزوايا: `rounded-control` (`10px`), `rounded-card` (`12px`), `rounded-overlay` (`14px`) — ومنع `rounded-3xl` و`rounded-[2.5rem]` و`rounded-[3rem]`.
6. **أسطح معتمة بدون Glassmorphism على المحتوى:** حذف `backdrop-blur` من الكروت والجداول وأعمدة الكانبان والتولبار (يقتصر على خلفية الـ Overlay فقط).
7. **أرقام بعرض ثابت `tabular-nums` في كل مكان:** كل مبلغ مالي، تاريخ، وقت، رقم ملف، رقم سن، نسبة مئوية، وعداد يأخذ `tabular-nums` (باستخدام `<Money>` أو `tabular-nums`) لمحاذاة الأعمدة رأسيًا.
8. **أيقونات Lucide موحّدة بدون إيموجي خام ولا `Sparkles` ديكوري:** حذف كل الإيموجي الخام (`🏥`, `👨‍⚕️`, `💡`, `📬`, `🌍`, `🎉`, `🦷`, `📊`, `💰`, `⚠️`) واستبدالها بأيقونات Lucide، ومنع استخدام `Sparkles` خارج ميزات الـ AI الفعلية.
9. **نصوص تشغيلية بلا حشو ولا `uppercase tracking-widest` على العربي:** استبدال الترحيبات («أهلاً من جديد» / `welcomeBack`) والشروح الحشوية بتاريخ العمل/الفترة الفعلية أو عداد حيّ، وحذف `uppercase tracking-widest` عن النصوص العربية لعدم تشويه خط `Cairo`.
10. **حركة وظيفية فقط وتنظيف الكلاسات الميتة:** منع `hover:scale` و`rotate-12` و`animate-bounce` و`animate-pulse` الديكوري و`scale-[1.002]` على صفوف الجداول، وإزالة كلاسات `tailwindcss-animate` غير المدعومة (`animate-in`, `fade-in`, `zoom-in`, `slide-in-from-*`, `shadow-xs` غير المعرّف).

---

## تفاصيل الجولات الـ 6 (Detailed Per-Wave Checklists)

---

### الجولة 1 (Wave 1): الأساس والمكوّنات المشتركة وحذف الكود الميت

> **الهدف:** إزالة الجذور النظامية لـ "شكل الـ AI" من الـ CSS والتوكنز والمكوّنات المشتركة (وهو ما يرفع جودة ~70% من شاشات البرنامج تلقائيًا)، وحذف الكود الميت قبل البدء في الصفحات.

#### 1.1 التوكنز والأنماط العامة (`Tokens & Global CSS`)
- [x] **`frontend/src/shared/ui/BackgroundWrapper.jsx` + `frontend/src/App.jsx` (`L135, L160`)**: إزالة الـ 3 هالات الضوئية (`blur-[120px]` / `blur-[100px]`) وغسل الـ `backdrop-blur-[1px]` من خلفية البرنامج وحذف `BackgroundWrapper.jsx`.
- [x] **`frontend/src/index.css`**:
  - تحويل `--background` (`L69, L106`) من `transparent` إلى لون خلفية صلب (`#f8fafc` في الفاتح / `#0b1121` في الداكن).
  - حذف `.glass-card` (`L183-185`) و`.shadow-premium` (`L188-194`).
  - إزالة `transform scale-[1.002]` والخط المتحرك من `tr.group/row:hover` (`L197-203`) لمنع اهتزاز وضبابية صفوف الجداول.
  - إزالة قواعد `@layer base` العالمية على `p, span, label` (`L47-51`) التي تنافس توكنز النصوص (`text-text-primary` / `text-text-secondary`).
- [x] **`frontend/tailwind.config.js`** + **`frontend/src/index.css`**:
  - إضافة `font-variant-numeric: tabular-nums` إلى `.text-type-numeric` داخل `@layer utilities` في `index.css`.
  - حذف الـ 8-color `safelist` (`L111-120`) من `tailwind.config.js` مع الإبقاء على ألوان التوافق (`medical`/`secondary`/`accent`) دون كسر المستهلكين الحاليين حتى اتمام الجولات اللاحقة.

#### 1.2 المكوّنات المشتركة (`Shared UI Primitives`)
- [x] **`frontend/src/shared/ui/Card.jsx`**: إزالة `backdrop-blur-xl` و`shadow-sm` و`rounded-2xl` (`L4`) وتثبيتها على `bg-surface border border-border rounded-card overflow-hidden`؛ وتوحيد الهيدر (`L6`) على `border-b border-border bg-surface-subtle` صلب.
- [x] **`frontend/src/shared/ui/StatCard.jsx`**:
  - حذف ربع الدائرة الديكوري `rounded-bl-[100px]` (`L69`) ومربع الأيقونة الملوّن الضخم (`L76`) وخريطة الألوان السباعية (`L3-53`).
  - التحويل إلى `bg-surface border border-border rounded-card` مع حالات دلالية فقط، وأيقونة هادئة `size={18}`، وتطبيق `tabular-nums` على `{value}`، وتحويل `subtext` إلى نص ثانوي هادئ مع الحفاظ على بنية DOM و`cursor-pointer` لاختبارات `StatCard.test.jsx` و`SuperAdminAccessibilityResponsive.test.jsx`.
- [x] **`frontend/src/shared/ui/EmptyState.jsx`**: استبدال `rounded-[3rem]` و`backdrop-blur-md` (`L16`) وهالة `blur-3xl animate-pulse` (`L19`) والطفو اللانهائي (`L20-26`) وأيقونة `Ghost` (`L7`) و`whileHover scale` (`L39-40`) بصندوق هادئ `py-12 px-6 rounded-card border border-dashed border-border bg-surface-subtle` وأيقونة `Inbox`.
- [x] **`frontend/src/shared/ui/LoadingSpinner.jsx`**: إزالة مربع التدرج والظل الملوّن و`rounded-2xl` من حاوية `page` (`L34`) واستبداله بـ `bg-surface-subtle border border-border rounded-card` مع الإبقاء على كلاسات `.animate-ping` و`<svg>` ونقاط `.bg-primary/60` للحفاظ على عقد اختبار `LoadingSpinner.test.jsx`.
- [x] **`frontend/src/shared/ui/AdvancedTable.jsx`**: إزالة `group/row` scale (`L38, L59`) و`shadow-sm` و`backdrop-blur-md` (`L188, L194`) و`uppercase tracking-widest` (`L200`)؛ توحيد الحاوية لـ `rounded-card border border-border bg-surface`؛ دمج الترقيم في تذييل الجدول على الديسكتوب وإضافة `tabular-nums` للخلايا والعداد.
- [x] **`frontend/src/shared/ui/DataTable.jsx`**: إزالة `shadow-low` (`L13`) عن الحاوية المسطّحة وإضافة `tabular-nums` على مستوى الجدول (`L15`).
- [x] **`frontend/src/shared/ui/PageHeader.jsx`**: استخدام `text-type-page` على `<h1>` (`L19`)، تقليص الأيقونة إلى `size={22}` (`L20`)، وضبط العنوان الفرعي عند `text-sm text-text-secondary` (`L24`).
- [x] **`frontend/src/shared/ui/TabGroup.jsx`**: إزالة `shadow-lg shadow-primary/30` (`L76`) و`shadow` (`L111`) و`rounded-2xl` (`L94`) واستخدام `rounded-control`/`rounded-md` و`focus-visible:`؛ ربط `layoutId` بـ `useId()`؛ مع الإبقاء المؤقت على `LEGACY_ICON_MAP` لحين ترحيل إيموجي `PatientDetails.jsx` في الجولة 3.
- [x] **`frontend/src/shared/ui/Badge.jsx`**: إضافة خاصية `shape="square"` (`rounded-md`) اختياريًا للجداول الكثيفة مع الحفاظ على الكلاسات الافتراضية وألوان المتغيرات التي يتحقق منها `Badge.test.jsx`.
- [x] **`frontend/src/shared/ui/DentixDialog.jsx`**: إزالة كلاسات `tailwindcss-animate` الميتة (`L48, L74-76`).
- [x] **`frontend/src/shared/ui/GlobalBanner.jsx`**: استبدال تدرج `from-indigo-600 to-teal-600 shadow-md animate-fade-in-down` (`L29-30`) بلون دلالي صلب (`bg-primary-700 text-white border-primary-800`) ونص `text-xs sm:text-sm font-medium`.
- [x] **`frontend/src/shared/ui/SubscriptionBanner.jsx`**: إصلاح تباين `bg-amber-500` مع الأبيض (`bg-amber-100 text-amber-950` / الوضع الداكن)، توحيد ألوان التحذير/الخطر، حذف `shadow-lg` والكلاسات الميتة، تحويل الأزرار لـ `rounded-control`، وإضافة `tabular-nums` للرسالة.
- [x] **`frontend/src/shared/ui/Alert.jsx`**: إضافة ألوان `dark:` الكاملة وتوحيدها على `primary`/`amber`/`red`/`emerald` و`rounded-card`.
- [x] **`frontend/src/shared/ui/SupportModal.jsx`**: إعادة البناء على `DentixDialog` + `Input` + `Button`؛ إزالة `isDarkMode` اليدوي، و`backdrop-blur-md`، ومربع الأيقونة المتوهج، و`uppercase` على العربي، وزر التدرج و`hover:scale-[1.02]`، وتمرير كل النصوص عبر مفاتيح `static.support.*` و`common.close`.
- *(مراجعة مرجعية: `Button.jsx`, `Input.jsx`, `Select.jsx`, `Modal.jsx`, `DentixDrawer.jsx` متوافقة بالفعل ولا تحتاج إعادة كتابة.)*

#### 1.3 الغلاف الرئيسي للتطبيق (`App Shell`)
- [x] **`frontend/src/layouts/Layout.jsx`**:
  - تحويل اسم العيادة `#sidebar-clinic-name` (`L343`) من نص متدرّج `bg-clip-text text-transparent` إلى `text-text-primary font-semibold` وتقليص ارتفاع بلوك الشعار (`L319`) إلى `h-14` (`h-10` عند الطي).
  - حصر ظل الشريط الجانبي (`L303`) على وضع الدرج بالموبايل فقط (`shadow-high lg:shadow-none`).
  - جعل `<header>` الثابت (`L467`) صلبًا `bg-surface border-b border-border` بدون `backdrop-blur-xl` أو `shadow-sm`.
  - تحويل روابط السايدبار والأزرار إلى `rounded-control` بدون `scale-110` أو `shadow-inner`، وتوحيد ألوان `/support` مع التوكنز المحايدة/`primary`.
  - إزالة `animate-pulse` عن فترة السماح، وإضافة `tabular-nums` لعدادات أيام الاشتراك، وإزالة الكلاسات الميتة.

#### 1.4 حذف الكود الميت (`Dead Code Removal`)
> **تحذير حرج:** فحص الـ imports والاختبارات لكل هدف قبل الحذف؛ **الاحتفاظ** بـ `frontend/src/api/billing.js` لأنه مستخدم فعليًا في Finance V2.
- [x] تم التحقق من خلو الاستيراد وحذف `frontend/src/features/billing/*` (13 ملفًا غير مستخدم، مع الإبقاء على `frontend/src/api/billing.js`).
- [x] تم التحقق من خلو الاستيراد وحذف `frontend/src/features/analytics/*` (10 ملفات).
- [x] تم التحقق من `finance_reports.test.jsx` و`finance_report_export_semantics.test.js` والإبقاء على `reportAdapters.js`، ثم حذف الـ 5 عروض الميتة في `frontend/src/features/finance/reports/components/*` + `reports/hooks/useReports.js`.
- [x] تم حذف `frontend/src/features/finance/pages/CompensationLayout.jsx`.
- [x] **`frontend/src/features/patients/PatientTabs/PatientTimeline.jsx`**: تم تنظيفه بصريًا (حذف خط التدرج، `backdrop-blur-sm`، `rounded-[2rem]`، `shadow-xl`، `hover:scale-110`، `rotate-12`، وإضافة `tabular-nums` مع الحفاظ على `.start-[35px]`) بدلًا من حذفه لأن اختبارات `PatientTimeline.test.jsx` و`formatClinicalNotes.test.jsx` (Bug #16) ما زالت تستورده وتختبره؛ وتأجيل تنظيف `activeTab === 'timeline'` في `PatientDetails.jsx:339` للجولة 3.

#### بوابة تحقق الجولة 1 (`Wave 1 Verification Gate`)
- [x] `cd frontend && npm run build` (Exit `0` بعد آخر تعديل — 4052 وحدة + فحص PWA وMarketing)
- [x] `cd frontend && npx eslint ...` (Exit `0` — 0 أخطاء / 0 تحذيرات على الـ 17 ملف المعدل) و30 حزمة Vitest موجهة تغطي `i18n.resources.test.js` (8/8 مع `--testTimeout=15000` بسبب زمن فحص AST ~4.9–5.3 ثانية) + كل المكوّنات المعدّلة وواجهاتها المستهلكة (Exit `0`)
- [x] `cd frontend && node scripts/check-design-system-guardrails.mjs` (Exit `0` — انخفاض المخالفات القديمة من `43` إلى `40`، و`arbitrary-radius` من `20` إلى `17`)
- [ ] فحص يدوي/بصري في المتصفح: Light/Dark + AR/EN بدون تداخل نصوص أو شفافية قراءة مكسورة *(بانتظار معاينة المستخدم على السيرفر المحلي)*.

---

### الجولة 2 (Wave 2): الداشبورد الرئيسي + المساعد الذكي + الإعداد الأولي + شاشات الدخول والخطأ

#### 2.1 لوحة التحكم الرئيسية (`/`)
- [x] **`frontend/src/pages/Dashboard.jsx` + `frontend/src/features/dashboard/DashboardQuickActions.jsx` + `DashboardCharts.jsx` + `locales/{ar,en}/translation.json`**:
  - استبدال هيدر الترحيب «أهلاً د. {{name}}» (`Dashboard.jsx:325-328`, `translation.json:394-395`) بعنوان عملي وتاريخ يوم العمل الفعلي للعيادة.
  - تحويل الـ 4 كروت الضخمة المتدرّجة في `DashboardQuickActions.jsx` (`L5-54`) إلى **شريط إجراءات مدمج (`Compact Action Bar`)** في الهيدر: زر `primary` واحد (`إضافة مريض`) + 3 أزرار `secondary`/`outline` مدمجة.
  - استبدال الـ 4 `GradientCard` (`Dashboard.jsx:49-71, 382-413`: بقع `blur-3xl`, `rounded-3xl`, `shadow-medium`, `hover:-translate-y-0.5`, وبادجات حشو `حجز مؤكد`/`تحصيلات نقدية`) بـ **هرمية واضحة**: مؤشر بطل (`Hero KPI`: `الدخل اليومي` مع سياق `المستحقات الآجلة`) + 3 مؤشرات ثانوية في شريط/كروت مسطّحة (`rounded-card border border-border bg-surface`) مع `tabular-nums`.
  - إزالة `bg-gradient-to-br` والأيقونة `64px` من كارت «كفاءة العيادة» (`Dashboard.jsx:491-496`) وتطبيق `tabular-nums` على نسبة الكفاءة (`L528`) ومواعيد اليوم (`L574-592`).
  - إزالة `<linearGradient id="colorRevenue">` من `DashboardCharts.jsx:12-27` (تعبئة خفيفة ثابتة أو خط نظيف) وإزالة التغليف الزائد.
  - استبدال الإيموجي الخام (`📊` في `Dashboard.jsx:451` و`💰`/`📈` في `L251`) بأيقونات Lucide.

#### 2.2 المساعد الذكي والإعداد الأولي (`AI Assistant & Onboarding`)
- [x] **`frontend/src/features/ai/AIChat.jsx` + `AssistantLauncherButton.jsx` + `locales/{ar,en}/translation.json` (`ai_chat.*`)**:
  - استبدال الزر العائم الكرتوني `96px` المتنطط (`AIChat.jsx:1463-1479`، `animate-bounce-slow`, `hover:scale-110`, `rotate-90`) بزر دائري هادئ `w-12 h-12 rounded-full bg-primary-700 text-white shadow-medium` بأيقونة `<Bot size={20} />`.
  - إزالة التدرجات الأربعة (`cyan→indigo` / `rose→pink` في الهيدر `L1497`، شريط الإملاء `L1695`، فقاعات المستخدم `L1717`، وزر الإرسال `L2271` مع حذف `hover:scale-105`) لصالح أسطح صلبة (`bg-surface border-b`, `bg-primary-700`, `bg-red-700`).
  - توحيد الـ 5 حبوب الملونة (`L1645-1684`) إلى شيبس محايدة (`bg-surface-subtle border border-border rounded-control`) وإزالة `animate-pulse`.
  - حذف كل الإيموجي الخام (`💡` في `L1778`، و`🎤`/`🎙️`/`👋` في `ai_chat.*`) وإصلاح علامات `**` الخام غير المترجمة في `scribe_mode.banner` (`L1696`).
  - تبسيط بطاقات Action Draft المتداخلة (`L1858-2224`)، وتطبيق `tabular-nums` على الحصة المتبقية والمبالغ (`L1508-1514, L1978, L1984, L2008`).
  - تحديث `AssistantLauncherButton.jsx:29` لاستخدام توكنز `rounded-control border-border bg-surface-subtle`.
- [x] **`frontend/src/features/onboarding/components/OnboardingChecklistWidget.jsx`**:
  - التحويل إلى `rounded-card border border-border bg-surface` (إزالة `rounded-3xl`, `shadow-sm`, `shadow-xs`, وتدرج الهيدر `L63`)، استبدال `Sparkles` (`L38, L67`) بـ `ListChecks`، تفكيك الـ 3 مستويات كروت (`L142-210`) إلى قائمة `divide-y divide-border`، إزالة `uppercase tracking-wider` (`L129-130`)، إضافة `tabular-nums` للنسبة (`L41, L109-113`)، وتقليص عبارات التشجيع الزائدة (`L72, L78`).

#### 2.3 شاشات الدخول والخطأ (`Auth & Error Pages`)
- [x] إنشاء غلاف موحّد `AuthLayout` (خلفية `bg-background` صلبة، شعار `/logo.webp` بارتفاع `h-16`–`h-20`، كارت `rounded-card border border-border bg-surface`) وتطبيقه على الصفحات الأربع:
  - **`frontend/src/pages/ForgotPassword.jsx`** (`L32-94`) و**`frontend/src/pages/ResetPassword.jsx`** (`L63-148`): حذف إيموجي المستشفى العملاق `🏥` (`text-5xl`) وإيموجي `⚠️`، وحذف الخلفيات والأزرار المتدرجة (`sky→blue shadow-lg`) و`rounded-3xl shadow-2xl` واستخدام `Input` و`<Button variant="primary">`.
  - **`frontend/src/pages/Login.jsx`** (`L71-252`): توحيد `Input`/`Button` (`rounded-control`), إزالة الظلال المتوهجة (`shadow-xl shadow-primary-700/25`) والكلاسات الميتة، وتطبيق `font-mono tabular-nums` على حقل كود الـ `2FA` (`L223`).
  - **`frontend/src/pages/RegisterClinic.jsx`** (`L94-226`): ربط `dir` ديناميكيًا باللغة بدل `dir-rtl` الثابت (`L94`)، ترحيل الـ 6 حقول لـ `Input` وزر الإرسال لـ `<Button variant="primary">`.
- [x] **`frontend/src/pages/NotFound.jsx`** (`L10-56`): خلفية `bg-background` صلبة، إلغاء رقم `404` الضخم بالبطاقة العائمة، وتخطيط رأسي نظيف بـ `tabular-nums` وأزرار `Button` بدون `hover:scale-105`.
- [x] **`frontend/src/pages/Unauthorized.jsx`** (`L11-20`): تصغير مربع الأيقونة لـ `p-3 rounded-card` مع دعم الوضع الداكن، و`text-type-page`، و`<Button variant="primary">`.

#### بوابة تحقق الجولة 2 (`Wave 2 Verification Gate`)
- [x] `cd frontend && npm run build` (Exit 0)
- [x] `cd frontend && npm test` (تم تشغيل 15 حزمة Vitest موجهة تغطي `DashboardDataStates`, `DashboardCharts`, `AIChat` بكل عقودها، `Login`, `RegisterClinic`, `ForgotPassword`, `ResetPassword`, `AuthProvider.2fa`, `i18n.resources`, `smoke` — 105/105 PASS)
- [x] `cd frontend && node scripts/check-design-system-guardrails.mjs` (Exit 0 — 40 مخالفة قديمة، 0 مخالفات جديدة)

---

### الجولة 3 (Wave 3): الصفحات الإكلينيكية والمواعيد

#### 3.1 دليل المرضى (`/patients`)
- [x] **`frontend/src/pages/Patients.jsx` (`L112`) + `PatientFilters.jsx` (`L9`) + `PatientQuickActions.jsx` (`L12`) + `PatientQuickFilters.jsx` (`L28`) + `PatientTable.jsx` (`L38, L109, L141-161`)**:
  - إزالة `backdrop-blur-md` عن شريط البحث (`PatientFilters.jsx:9`) وجعل الخلفية صلبة `bg-surface`.
  - استبدال `rounded-2xl shadow-sm` في `Patients.jsx:112` بـ `rounded-card border border-border bg-surface`، وإزالة `shadow-sm` من شيبس الفلتر (`PatientQuickFilters.jsx:28`).
  - استبدال النص الحشوي `patients.workspace_subtitle` (`PatientQuickActions.jsx:12`) بعداد المرضى الفعلي بـ `tabular-nums`.
  - إضافة `tabular-nums` لرقم الملف والسن والهاتف (`PatientTable.jsx:38, 141-143, 160-161`).

#### 3.2 ملف المريض — الغلاف + الـ 5 تابات (`/patients/:id`)
- [x] **غلاف الملف (`PatientDetails.jsx` `L908-918` + `PatientInfoCard.jsx` `L23-113`)**:
  - استبدال الإيموجي الخام في تعريف التابات (`'🦷'`, `'📝'`, `'💰'`, `'📁'`, `'🔬'` عند `PatientDetails.jsx:913-917`) بأيقونات Lucide مباشرة (`Activity`, `FileText`, `WalletCards`, `FolderOpen`, `FlaskConical`).
  - التحويل إلى `TabGroup variant="underline"` وإزالة تغليف `rounded-2xl shadow-sm` المكرّر (`PatientDetails.jsx:908`) للقضاء على تداخل الـ 3–4 كروت.
  - تبسيط `PatientInfoCard.jsx:64` إلى `rounded-card border border-border bg-surface` (حذف `sm:rounded-3xl`, `shadow-sm`, وحركة `slide-in-from-top-4`)، وتوحيد الأزرار عبر `<Button>`، وإضافة `tabular-nums` لرقم الملف والسن والهاتف (`L75-88`).
- [x] **تاب مخطط الأسنان وخطط العلاج (`?tab=chart`)**:
  - `PatientChartTabPanel.jsx` (`L128, L192`) و`ChartQuickActionLauncher.jsx` (`L289-294, L643-678`): استبدال `Sparkles` بأيقونة سريرية (`SlidersHorizontal`)، استبدال رمز `✕` الخام بـ `<X />`، تقليص البادجات داخل مربعات الإجراء، وإضافة `tabular-nums` للأسعار (`L667`).
  - `ChairsideSelectionBar.jsx` (`L46-143`) و`ClinicalChartInspector.jsx` (`L361-545`) و`ChartStickyToolBanner.jsx` (`L26-55`): فكّ تداخل الـ 4 مستويات بفواصل `border-t border-border` بدل تغليف كل جزء بكارت `rounded-2xl shadow-sm`، توحيد ألوان الأزرار (`L111`)، إزالة `hover:scale-[1.02]` (`L534`) و`backdrop-blur-xs` (`L545`) عن صور الأشعة، وإضافة `tabular-nums` لأرقام الأسنان والعدادات.
  - `PlanOverlayActiveBanner.jsx` (`L14-43`): إزالة `animate-pulse` (`L18`) وتوحيد الزوايا لـ `rounded-card`.
  - `ClinicalWorkspaceStatusBanner.jsx` (`L39-105`) و`ClinicalChartWorkspaceShell.jsx` (`L14-39`) + `ClinicalChartComparisonCard.jsx` (`L87`): توكنز دلالية مع دعم الوضع الداكن، حذف `rounded-3xl shadow-sm`، وإضافة `tabular-nums`.
  - **خطط العلاج (`TreatmentPlansCard.jsx`, `PlanCard.jsx`, `PlanPhaseCard.jsx`, `PlanItemRow.jsx`)**: تفكيك الـ 5 مستويات المتداخلة إلى مراحل بفواصل `border-t` وصفوف `divide-y` داخل `rounded-card`؛ استبدال الزر/الأيقونة الخضراء بـ `primary`؛ إزالة الـ subtitle المكرّر (`TreatmentPlansCard.jsx:377`)؛ تحويل التقديرات والنسب إلى نصوص `tabular-nums` نظيفة بدل تكديس 3–4 بادجات مؤطرة.
- [x] **تاب سجل العلاجات وجلسات الرعاية (`?tab=history`: `procedures` & `sessions`)**:
  - `TreatmentHistory.jsx` (`L230-772`): إزالة الكارت الخارجي المكرّر (`L230`)، تحويل الجلسات الموسّعة (`L448-453`) إلى لوحة فرعية مسطّحة بحد جانبي (`border-s-2 border-primary/40`)، استبدال رمز `⚠` الخام (`L417`) بـ `<AlertTriangle />`، حذف مربع `#session.id` المكرر (`L689`)، وإضافة `tabular-nums` للتواريخ وأرقام الأسنان والجلسات والمدد.
  - `GenericVisitWorkspace.jsx` (`L450-1110`): استبدال `Sparkles` في قياسات القنوات (`L1083`) بـ `<Ruler />`، حذف `animate-pulse`/`animate-ping` (`L453, L500`)، وتبسيط الـ 6 كروت `rounded-2xl shadow-xs` داخل المودال إلى أقسام بحدود `rounded-card` مسطّحة مع `tabular-nums`.
  - `RctStructuredCard.jsx` (`L127-451`): حذف `animate-pulse` (`L140`) و`hover:scale-[1.02]` و`backdrop-blur-xs` (`L435-451`)، ترجمة النصوص الإنجليزية الثابتة عبر `t()`، وإضافة `tabular-nums`.
  - `ContinueTreatmentCard.jsx` (`L79-223`) و`CareSessionActiveBanner.jsx` (`L33-82`): حذف `shadow-sm` وإضافة `tabular-nums` لأرقام الجلسات والخطوات والأوقات.
- [x] **تاب الفواتير والمدفوعات (`?tab=billing`: `invoices`, `payments`, `adjustments` — `PatientBilling.jsx` `L166-489`)**:
  - تطبيق `tabular-nums` على كل المؤشرات والبادجات وخلايا التواريخ والمبالغ في الـ 4 جداول مع الحفاظ على القيم الخام المطلوبة في `PatientBilling.test.jsx`.
  - استبدال الـ 3 كروت المتساوية (`L233-277`) بشريط ملخص مقسّم (`divide-x`) يُبرز **الرصيد المتبقي** دلاليًا فقط عند `> 0`.
  - إزالة الظلال المتوهجة (`shadow-emerald-500/20`, `shadow-slate-800/20`) وتوحيد التولبار إلى `<Button>` مع إبقاء أزرار الخصم والاسترداد والتحويل مرئية كما تتطلب الاختبارات.
  - توحيد لون التابات الفرعية النشطة (`L166-181`) إلى `text-primary` وإصلاح `text-right` الثابت (`L298, L378, L412, L456`) إلى `text-start`.
- [x] **تاب الملفات والأشعة (`?tab=files` — `PatientFiles.jsx` `L85-266`)**:
  - نقل اسم الملف والتاريخ (`tabular-nums`) والوسوم السريرية من طبقة التدرج `bg-gradient-to-t` والبادجات الملوّنة بـ `backdrop-blur-xs` فوق صورة الأشعة (`L183-199, L263`) إلى **شريط سفلي نظيف (`border-t border-border bg-surface p-2.5`) أسفل الصورة**.
  - إزالة `group-hover:scale-105` (`L130`) و`hover:scale-110` (`L227-256`) والظل المتوهج على زر الرفع (`L102`).
  - استبدال أيقونة القلم `Edit2` الخاطئة (`L251`) بأيقونة `<ExternalLink />`.
- [x] **تاب طلبات المعامل (`?tab=labs` — `LabOrdersTab.jsx` `L171-606`)**:
  - استبدال الـ 3 كروت المظللة بشريط ملخص مسطّح بـ `tabular-nums`؛ إضافة `tabular-nums` للتواريخ والأسنان والمبالغ؛ استبدال المودال المخصص (`L357-606`) بمكوّن `<Modal>` المشترك؛ إزالة بادج `work_type` (`L276`)؛ وإصلاح `text-right` (`L254`) إلى `text-start`.

#### 3.3 المواعيد والمتابعات (`/appointments` — كل العروض الـ 4)
- [x] **غلاف الصفحة وقائمة الانتظار (`Appointments.jsx` `L466-665` + `NextVisitQueue.jsx` `L68-319`)**:
  - إخفاء الـ 4 `StatCard` العلوية في `Appointments.jsx:502` عند فتح `?view=follow-ups` لمنع تكدس 10 كروت إحصائية على الشاشة.
  - إبراز مؤشر الحالات النشطة (`في الانتظار` / `على الكرسي` عند `> 0`) بدل 4 كروت متساوية ملوّنة، وإزالة العنوان الفرعي الحشوي (`L481`).
  - تبسيط `NextVisitQueue.jsx` لـ `rounded-card` مسطّح بدون تداخل 3 كروت (`L69, L231, L254`)، مع الحفاظ على عقود نصوص `NextVisitQueue.test.jsx` وإضافة `tabular-nums` (`L96-100, L246, L268, L273, L319`).
- [x] **عرض التقويم (`?view=calendar` — `WeeklyCalendar.css` `L2-114` + `Appointments.jsx:541`)**:
  - استبدال الـ 5 تدرجات `linear-gradient(135deg, ...)` (`L84-103`) بألوان إكلينيكية مسطّحة بحد جانبي `3px` (مع دعم كامل لوضعي Light/Dark)، وإزالة ظل الموعد (`L64`).
  - إزالة `backdrop-filter: blur(12px)` والحدود والظل المكرر من `.weekly-calendar-container` (`L4-9`) وتوحيد حاوية `Appointments.jsx:541` على `rounded-card border border-border bg-surface p-3 sm:p-4`.
  - إضافة `font-variant-numeric: tabular-nums` لمحور الساعات وأوقات المواعيد (`L77-81, L109-114`).
- [x] **عرض القائمة (`?view=list` — `Appointments.jsx` `L865-1023`)**: تحويل الحاويات لـ `rounded-card` مسطّح بدون ظل (`L883, L945`)، دمج البادج المكرّر داخل `StatusSelect` بنقطة دلالية ملونة (`L933-982`)، وإضافة `tabular-nums` للأوقات (`L892, L974`).
- [x] **عرض الكانبان (`?view=board` — `Appointments.jsx` `L1025-1196`)**: إزالة `backdrop-blur-md` و`bg-white/60` و`sm:rounded-3xl` (`L1043`)؛ استبدال هيدر العمود المزدوج بنقطة دلالية `8px` + عنوان + عداد `tabular-nums`؛ حذف `shadow-inner` وصناديق الوقت/الملاحظات (`L1130, L1174, L1180`)؛ وحذف البادج المكرر بعرض الكارت (`L1185-1187`).
- [x] **عرض المتابعات (`?view=follow-ups` — `FollowUpDashboard.jsx` `L142-651`)**: دمج الـ 6 كروت الملونة بـ 5 ألوان (`L219-329`) في شريط مقسّم واحد تفاعلي يبرز **المتأخرات** فقط باللون الأحمر عند `> 0` مع الحفاظ على `data-testid="filter-cat-*"`؛ حذف صف الفلاتر المكرّر (`L452-471`) والـ subtitle المكرّر (`L195-201`)؛ ترجمة الحالات (`Requested`, `Scheduled`, `Postponed`, `Stopped`, `Completed`, `Cancelled`) عبر `t()`؛ توحيد الكروت لـ `rounded-card`؛ وإضافة `tabular-nums` في كل الأرقام والتواريخ والترقيم.

#### بوابة تحقق الجولة 3 (`Wave 3 Verification Gate`)
- [x] `cd frontend && npm run build` (Exit 0)
- [x] `cd frontend && npm test` (تم تشغيل 18 حزمة Vitest موجهة تغطي `i18n.resources`, `Patients.archive`, `PatientInfoCard`, `PatientDetails.workspace/chartRoots/identityLoading`, `TreatmentPlansCard`, `TreatmentHistoryCareSessions`, `ContinueTreatmentMultiProcedure`, `PatientBilling`, `LabOrdersTab`, `ClinicalWorkspaceStatusBanner`, `PatientDetailsCareSessionIntegration`, `Appointments`, `NextVisitQueue`, `FollowUpDashboard`, `CareSessionAppointmentIntegration`, `usePatientAttachments` — 160/160 PASS)
- [x] `cd frontend && node scripts/check-design-system-guardrails.mjs` (Exit 0 — تراجع المخالفات القديمة من `40` إلى `39`، 0 مخالفات جديدة)

---

### الجولة 4 (Wave 4): النظام المالي V2 (`Finance V2` — كل الصفحات والتابات)

> **الأولوية الحرجة:** إصلاح خلل الدلالة اللونية في `<Money colored />` الذي يُظهر الديون والمصروفات وتكاليف المعمل والرواتب المستحقة باللون **الأخضر**، وإصلاح خلل `MetricCard` الذي يطبع بادج `"الفترة المحددة"` تلقائيًا.

#### 4.1 المكوّنات المالية المشتركة والغلاف (`/finance`)
- [x] **`frontend/src/features/finance/components/MetricCard.jsx`**:
  - تحويل `rounded-2xl border ... shadow-sm` و`hover:shadow-md` (`L32, L56, L130`) إلى `rounded-card border border-border bg-card` مسطّح.
  - تغيير `scope` الافتراضي (`L17`) من `'period'` إلى `undefined` بحيث لا يظهر `<ScopeBadge>` (`L70`) إلا عند التمرير الصريح (للحالات الاستثنائية مثل `all_time`).
  - حذف مربع الأيقونة `bg-primary/10` (`L61-65`)، إضافة خاصية `emphasis="hero"` لإبراز رقم بطل و`tone` للتلوين الدلالي، وإضافة `tabular-nums` لنسبة الاتجاه (`L100`).
- [x] **`frontend/src/features/finance/components/Money.jsx`**: إضافة خاصية `tone="neutral | positive | negative | warning"` (`L44-50`) ومنع استخدام `colored` للأعباء والديون والمصروفات.
- [x] **`frontend/src/features/finance/components/DataTable.jsx` + `DateRangePicker.jsx` + `FilterBar.jsx`**: إزالة `shadow-sm` من حاويات `DataTable` (`L87, L106, L138, L154, L242`) وإضافة `tabular-nums` للترقيم (`L284`) و`DateRangePicker` (`L77, L86`)؛ وإصلاح استدعاءات `onClearFilters` في الصفحات لتمرير `onReset` المطابق لـ `FilterBar.jsx:13`.
- [x] **`FinanceLayout.jsx` (`L122`) + `FinanceNav.jsx` (`L83, L102`) + `FinanceHeader.jsx` (`L23`)**: إزالة `backdrop-blur-sm` و`shadow-sm`، وتوحيد البطاقة لـ `rounded-card`، وجعل الـ subtitle خاصًا بالتاب أو أقصر.

#### 4.2 نظرة عامة (`/finance/overview`)
- [x] **`HeadlineMetrics.jsx` (`L13, L27`)**: ترقية **صافي النتيجة التشغيلية** كـ Hero Card (`lg:col-span-2 emphasis="hero"`) وتقديم المؤشرات الثلاثة الأخرى كمقاييس ثانوية.
- [x] **`ObligationsSection.jsx` (`L36-113`)**: تفكيك الـ 4 كروت ذات الـ 4 ألوان قوس قزح (`amber`, `blue`, `purple`, `teal`) إلى لوحة التزامات واحدة مسطّحة (`rounded-card border divide-y/divide-x`) بأيقونات محايدة و`ScopeBadge` فقط للبنود التراكمية (`all_time`)، وحذف نص الحشو (`L97-99`).
- [x] **`FinancialTrendChart.jsx` (`L53-176`) + `RecentActivityPreview.jsx` (`L26-116`) + `OverviewPage.jsx` (`L42`)**: إزالة `<linearGradient>` من الرسم البياني (`L136-176`) و`backdrop-blur-sm shadow-xl` من التولتيب (`L53`)، توحيد الكروت لـ `rounded-card` بدون `shadow-sm`، إزالة تكرار نوع الحركة أسفل المبلغ (`RecentActivityPreview.jsx:114-116`)، وإضافة `tabular-nums` للتواريخ والأرقام.

#### 4.3 حسابات المرضى (`/finance/patient-accounts`)
- [x] **`PatientAccountsPage.jsx` (`L112-294`) + `PatientStatementDrawer.jsx` (`L88-243`)**:
  - **إصلاح اللون الأخضر للديون:** إزالة `colored` عن `allTimeDebt` والمديونية (`PatientAccountsPage.jsx:157, 209, 235`, `PatientStatementDrawer.jsx:128`) وتلوين الدين `> 0` بـ `tone="warning"` (محايد عند `0`).
  - تبسيط بانر كشف الحساب (`PatientStatementDrawer.jsx:120-133`) لسطح `bg-surface-subtle` مع حد دلالي عند وجود مديونية فقط، وتحويل صفوف السجل (`L189, L211, L238`) إلى `divide-y divide-border` بدل الكروت المتداخلة.
  - توحيد لون زر التبديل (`L257, L268`)، حذف `ScopeBadge` المكرر على عداد الحسابات، إضافة `tabular-nums`، وتمرير `onReset` إلى `FilterBar` (`L294`).

#### 4.4 حركات النقدية (`/finance/cash-movements`: `payments`, `expenses`, `activity`)
- [x] **`PaymentsPage.jsx` (`L80-267`) + `PaymentDetailDrawer.jsx` (`L67-129`) + `RecordPaymentModal.jsx` (`L91-98`)**: حذف البادجات الثابتة (`"تحصيل نقدي"`, `"دفعة مسددة"`), تعريب شيبس الفلاتر (`patient #`, `receipt #`, إلخ `L250-253`) عبر مفاتيح `finance.payments.filter_*_prefix` مع الحفاظ على عقود الاختبار، حذف شريط المقدمة الديكوري في المودال (`L91-98`)، تحويل الـ 4 صناديق في الدرج إلى `<dl>` مسطّح، إضافة `tabular-nums`، وتمرير `onReset`.
- [x] **`ExpensesPage.jsx` (`L78-250`) + `AddExpenseDrawer.jsx` (`L17-165`) + `DeleteExpenseModal.jsx` (`L44`)**: إزالة `colored` عن المصروفات (تصحيح اللون الأخضر)، تبسيط مصدر `"يدوي"` لنص هادئ بدون بادج مزدحم مع الحفاظ على عقد الاختبار، تقليص بادجات `"الفترة المحددة"` إلى المؤشر الرئيسي فقط، تعريب التصنيفات والعامية المصرية عبر `financeLabels.js` و`ar/en` JSON، حذف الشريط الديكوري (`L92-99`)، واحترام لغة الواجهة مع `tabular-nums`.
- [x] **`ActivityPage.jsx` (`L57-259`) + `ActivityTypeBadge.jsx` (`L16-53`)**: تقليص ألوان `ActivityTypeBadge` (دلالي للداخل ومحايد للخارج مع الحفاظ على `(+)`/`(−)` لعقد الاختبار)، إبراز **صافي التدفق** كـ Hero، إضافة `tabular-nums`، احترام `i18n.language`، وتمرير `onReset`.

#### 4.5 فريق العمل (`/finance/team`: `doctors`, `doctors/:doctorId`, `payroll`)
- [x] **`DoctorCompensationPage.jsx` (`L71-267`) + `DoctorSettingsDrawer.jsx` (`L110-166`)**: إبراز إجمالي مستحقات الأطباء كـ Hero، إزالة `colored` عن `lab_cost` و`total_due` (`L95, L120, L176, L191, L226`)، حذف بادجات الفترة، تنسيق الراتب الثابت عبر `<Money>` (`L108`)، حذف الشريط الديكوري من الدرج، تمرير `onReset` (`L267`) وتنظيف خصائص `DateRangePicker` غير المستخدمة (`L250`).
- [x] **`DoctorDetailPage.jsx` (`L67-214`) + `DoctorCompensationEquation.jsx` (`L28-65`)**: فكّ الكروت الأربعة المتداخلة في المعادلة لشريط مقسّم نظيف بفاصل `− / = / +`، إزالة `colored` عن `labCost` و`discount` و`totalDue` (`DoctorCompensationEquation:49, 71`, `DoctorDetailPage:87, 131`)، مطابقة التابات مع `TeamLayout`، تحديث رابط الرجوع القديم (`L142` من `/finance/compensation` إلى `/finance/team/doctors`)، وإضافة `tabular-nums`.
- [x] **`PayrollPage.jsx` (`L88-389`) + `MonthPicker.jsx` (`L47`) + `SalaryPaymentDrawer.jsx` (`L95-207`) + `StaffSettingsDrawer.jsx` (`L108-140`)**: إبراز **المتبقي للدفع** كـ Hero دلاليًا (`amber` عند `> 0`) وإزالة `colored` عن الرواتب المسددة وغير المدفوعة (`PayrollPage:166, 176, 292, 296, 366, 376`, `SalaryPaymentDrawer:137, 142`)، تعريب المسمى الوظيفي كنص ثانوي بدل البادج الإنجليزي (`L88-90`)، حذف الأشرطة الديكورية بالدرجين، تمرير `onReset` (`L389`)، وإضافة `tabular-nums`.

#### 4.6 التقارير (`/finance/reports`)
- [x] **`frontend/src/features/finance/pages/ReportsPage.jsx` (`L65-525`)**:
  - استبدال الـ 8 كروت المتداخلة في مقارنة الفترات (`L293-314`) بـ **جدول مقارنة فترات واحد** (`المؤشر | الفترة الحالية | السابقة | التغير %`) مع تمييز صف صافي النتيجة التشغيلية وقائمة مقسّمة على الموبايل.
  - تحويل الحاويات (`L245, L318`) إلى `rounded-card`، وتلوين `delta_percent` (`L307-309`) دلاليًا مع `tabular-nums`.
  - ضغط الـ 4 كروت المكررة أسفل الصفحة (`L502-525`) إلى شريط روابط نصي مدمج مع الحفاظ على جميع روابط وعقود الاختبار.
  - تبسيط شارات الموثوقية (`L65-87, L437-440`) وتطبيق `tabular-nums` على النسب والتواريخ والترقيم.

#### بوابة تحقق الجولة 4 (`Wave 4 Verification Gate`)
- [x] `cd frontend && npm run build` (Exit 0)
- [x] `cd frontend && npm test` (تم تشغيل 17 حزمة Vitest تغطي `i18n.resources` + كل الـ 15 اختبار للنظام المالي `finance_*` و`useFinancePermissions` + `PatientBilling.test.jsx` — 106/106 PASS، 0 ملفات اختبار معدّلة)
- [x] `cd frontend && node scripts/check-design-system-guardrails.mjs` (Exit 0 — 39 مخالفة قديمة، 0 مخالفات جديدة)

---

### الجولة 5 (Wave 5): التشغيل والإعدادات والمستخدمين

#### 5.1 المعامل وتفاصيل المعمل (`/labs`)
- [x] **`frontend/src/pages/Labs.jsx` (`L184-298`) + `LabDetailsModal.jsx`**:
  - إزالة مربع الأيقونة المتدرج `from-teal-500 to-indigo-600` (`L250`) من كل كارت معمل، وتوحيد زر الإضافة من `bg-indigo-600 rounded-2xl` (`L184`) إلى `<Button variant="primary">`.
  - استبدال أيقونة `<Crown>` المكرّرة في كروت الإحصائيات (`L203, L211`) بأيقونات معبّرة (`Clock`, `CheckCircle2`) وإضافة `tabular-nums` للأرقام والربح (`L218`)، مع ترحيل المودال الخارجي إلى `<Modal>` المشترك والحفاظ على عقود `LabDetailsModal.test.jsx`.
- [x] **تابات تفاصيل المعمل (`LabOverviewTab.jsx`, `LabOrdersSubTab.jsx`, `LabPaymentsSubTab.jsx`)**:
  - تقليل `shadow-sm` في الـ 3 تابات وتطبيق `tabular-nums` على التكاليف والمدفوع والتواريخ (`LabOverviewTab:33-59`, `LabOrdersSubTab:78-160`, `LabPaymentsSubTab:138-159`).
  - تعريب خيارات حالة الطلب المختلطة (`معلق (Pending)` في `LabOrdersSubTab:27-29`) وطرق الدفع الإنجليزية (`Cash`, `Bank Transfer`, `Vodafone Cash` في `LabPaymentsSubTab:100-103`) وإصلاح `text-right` (`LabOrdersSubTab:125`) إلى `text-start` وتوحيد أزرار `indigo`/`teal` إلى `primary`.

#### 5.2 المخزون (`/inventory`: `stock`, `warehouses`)
- [x] **`frontend/src/pages/Inventory.jsx` (`L48-98`) + `StockList.jsx` (`L140-356`) + `WarehouseList.jsx` (`L55-112`)**:
  - توحيد كروت التنبيهات والبحث والبطاقات لـ `rounded-card` بدون `shadow-sm`/`shadow-low`.
  - **إصلاح الوضع الداكن المكسور في `WarehouseList.jsx` (`L68, L78, L86, L104`)** وفي كروت تنبيهات الصلاحية (`Inventory.jsx`) باستبدال `bg-white text-slate-800` بالتوكنز الدلالية (`bg-surface text-text-primary border-border`) وحذف مربع الأيقونة الملوّن (`L82`).
  - إزالة `uppercase tracking-wide` عن التصنيفات العربية (`StockList.jsx:254, 270, 277`)، توحيد ألوان الأزرار المتفرقة (`L205-213, L302-350`)، وإضافة `tabular-nums` للكميات والأسعار والأيام المتبقية.

#### 5.3 الإعدادات (`/settings` + الـ 6 تابات والـ 4 سب-تابات)
- [x] **غلاف الإعدادات (`frontend/src/pages/Settings.jsx` `L88-189`)**:
  - **حذف البانر الديكوري المتدرّج بنمط الشطرنج (`h-32 bg-gradient-to-r from-primary to-cyan-600`, `L111-123`) ومربع الأيقونة العائم**؛ والبدء مباشرة بعنوان التاب مع `border-b border-border pb-4`.
  - إزالة التوست المخصص (`L184-189`) واستخدام `toast` المشترك عبر جسر `handleMessage`، وتسطيح الحاوية لـ `rounded-card border border-border bg-surface`.
- [x] **الـ 6 تابات والـ 4 سب-تابات (`SettingsTabs/*`)**:
  - توحيد ألوان الحقول والأزرار عبر التابات (إنهاء تضارب `indigo-600` vs `emerald-500` vs `green-600` vs `blue-600`) باستخدام التوكنز الدلالية و`<Button variant="primary">`.
  - **إصلاح الوضع الداكن المفقود والمودالات المخصصة**:
    - `frontend/src/pages/admin/PriceLists.jsx` (`L65-299`) و`InsuranceProviders.jsx` (`L101-241`): استبدال `bg-white`/`bg-gray-50` بالتوكنز الدلالية للوضع الداكن، نقل المحرر والمودال المخصص (`fixed inset-0`) إلى `<Modal>`، تصحيح `text-right` (`PriceLists:91`), وإضافة `tabular-nums` للأسعار والأعداد.
    - `ProceduresSettings.jsx` (`L83-448`): نقل `ProceduresMaterialsModal` ومودال الإجراء من `fixed inset-0 rounded-3xl backdrop-blur-sm` (`L83-84, L474`) إلى `<Modal>`، حذف إيموجي `💡` (`L145`)، وتسطيح كروت الإجراءات (`L399`).
    - `BackupSettings.jsx` (`L257-453`): إصلاح الوضع الداكن في كارت Google Drive ومنطقة الخطر (`L261, L442`)، تصغير مربعات الأيقونات (`L258, L363, L439`)، وتوحيد البطاقات إلى `rounded-card` مع `tabular-nums` للتواريخ والأعداد.
    - `RxSettings.jsx` (`L80-195`): فكّ تداخل الكروت (`L80, L145`) داخل غلاف الإعدادات، وحذف مربعَي الأيقونة والظل المتوهج (`L137`).
    - `GeneralSettings.jsx` (`L44-93`) و`SubscriptionSettings.jsx` (`L50-160`) و`ServicesSettings.jsx` (`L20-41`): إزالة الكروت المتداخلة و`uppercase` (`SubscriptionSettings:70`)، وتوحيد سب-تابات الخدمات، وإضافة `tabular-nums` للتواريخ والمقاعد والـ AI quota.
    - `WorkflowTemplateList.jsx` (`L104-195`): إصلاح `left-3`/`pl-9` غير المنطقي في RTL (`L104, L110`) إلى `start-3`/`ps-9`، إزالة `uppercase` (`L145`)، تصحيح `<Button size="xs">` إلى `size="sm"`، وإضافة `tabular-nums` للإصدار والخطوات.
    - `PwaInstallSection.jsx`, `PwaPushSection.jsx`, `PwaDiagnostics.jsx`: توحيد الزوايا من `rounded-2xl` إلى `rounded-card` ومحاذاة الأزرار مع `<Button>` وإضافة `tabular-nums` للطابع الزمني.

#### 5.4 المستخدمون والملف الشخصي والدعم والطباعة (`/users`, `/profile`, `/support`, `/print/*`)
- [x] **`frontend/src/pages/UsersManager.jsx` (`L160-356`)**: حذف الـ **6 إيموجي للأدوار** (`🔐`, `👨‍⚕️`, `👩‍⚕️`, `📋`, `💰`, `🛠️`) وشبكة الكروت القوس قزح (`L189-226`) واستبدالها بـ `PageHeader` + جدول بيانات موحّد بـ `Badge` دلالي؛ واستبدال المودال المخصص light-only (`L242-356`) بـ `<Modal>` + حقول متوافقة مع الداكن + `<Button>`, وإصلاح عنوان الصفحة للوضع الداكن (`L160`) وتباين أيقونات الصف (`L215, L218`).
- [x] **`frontend/src/pages/UserProfile.jsx` (`L30-103`) + `SecuritySettings.jsx` (`L76-148`)**: حذف بانر الشطرنج المتدرّج (`from-emerald-500 to-teal-600`) والمربع العائم والـ `min-h-screen` المكررة والتوست المخصص؛ استخدام `PageHeader` + `TabGroup` + سطح موحّد + `toast`؛ وإضافة `tabular-nums` للـ IP والجلسات وتسطيح كارت `SecuritySettings` (`L76, L95`).
- [x] **`frontend/src/pages/Support.jsx` (`L57-161`)**: إزالة تدرج ووزن كارت «مواعيد العمل» الضخم (`L93-99`) ودمجه في كارت التواصل، إصلاح الوضع الداكن و`text-right` (`L73-90`)، إزالة تدرج و`hover:scale` زر الإرسال (`L161`)، وتوحيد الهيدر والأزرار عبر `PageHeader` و`<Button>`.
- [x] **تحسينات طفيفة للطباعة (`PrintInvoice.jsx`, `PrintRx.jsx`)**: ضمان `text-slate-900` على ورق الطباعة وتطبيق `tabular-nums` لجدول الفاتورة والمبالغ وإزالة الدائرة الديكورية وتحديث زر إعادة الطباعة (`PrintRx.jsx:45-125`).

#### بوابة تحقق الجولة 5 (`Wave 5 Verification Gate`)
- [x] `cd frontend && npm run build` (Exit 0 — 4054 وحدة، نجاح PWA + `verify-marketing`)
- [x] `cd frontend && npm test` (تم تشغيل 15 حزمة Vitest تغطي `i18n.resources` + `LabDetailsModal` + `LabStatusMappingAndBadges` + `LabOrdersTab` + `WarehouseList` + `Settings.backupReadiness` + `BackupSettings` + `GeneralSettings` + `SubscriptionSettings` + `PwaDiagnostics` + `SecuritySettings` + `UsersManager` + `procedureChartSettingsAndLauncher` + `WorkflowTemplateEditor` + `SettingsManager` — 90/90 PASS، 0 ملفات اختبار معدّلة)
- [x] `cd frontend && node scripts/check-design-system-guardrails.mjs` (Exit 0 — انخفضت المخالفات القديمة من `39` إلى `32`، و`0` مخالفات جديدة)

---

### الجولة 6 (Wave 6): لوحة `Super Admin` + الموبايل (`dentix_mobile`) + الحوكمة والحراسة التلقائية

#### 6.1 إصلاحات شاملة في لوحة `Super Admin` (`/admin/*` و`/ai/stats`)
- [x] **فكّ الـ 6 هيدرات المؤطرة بـ `rounded-3xl shadow-sm p-6`**: في `Overview.jsx` (`L61`), `TenantsPage.jsx` (`L428`), `UsersPage.jsx` (`L144`), `FinancePage.jsx` (`L223`), `CommunicationsPage.jsx` (`L128`), `SystemPage.jsx` (`L223`) لتصبح هيدرات نظيفة مثل `SystemLogs.jsx:160-184`.
- [x] **إصلاح مفاتيح `frontend/src/locales/en/translation.json` غير المكتملة**: استبدال النصوص الخام مثل `"Overview Title"`, `"Overview Subtitle"`, `"Tenants Subtitle"`, `"Users Subtitle"`, `"Change Plan Title"`, `"Manual Renewal Title"`, `"Toggle Status Title"`, ومفاتيح `super_admin.palette.*` (`"Search Placeholder"`، إلخ)، ومواءمة نص `backup.policy_desc`.
- [x] **إضافة `tabular-nums` عبر كل صفحات الـ Super Admin** (حاليًا موجودة مرتين فقط في 35 ملفًا).
- [x] **`/ai/stats` (`AIAdminDashboard.jsx` `L70-327`)**: حذف البانر الأرجواني `bg-indigo-600 rounded-3xl` والهالتين الضوئيتين (`blur-[100px]`, `blur-[80px]`) والـ `backdrop-blur-md` (`L70-92`)، واستبداله بهيدر عادي + محوّل الفترة؛ استبدال كروت الأيقونات الملوّنة بشريط KPI مسطّح بـ `tabular-nums` للتكلفة والطلبات ونسبة النجاح؛ توحيد الكارتين `rounded-[2.5rem]` (`L155, L190`) وباقي الكروت لـ `rounded-card`؛ حذف `<linearGradient id="usageGradient">`؛ وحذف كروت المستخدمين المتداخلة والوسم المكرر `"SYSTEM USER"` (`L254-261`).
- [x] **`/admin/settings` (الـ 7 تابات: `commercial`, `settings`, `features`, `profile`, `backup`, `security`, `sessions`)**:
  - **`security` (`HealthAlerts.jsx` `L35-116`, `SecurityPanel.jsx` `L144-407`, `AuditLogViewer.jsx` `L184-481`, `useSystemHealth.js`)**: إزالة هالة `w-64 h-64 blur-[100px]`، دمج الـ 7 كروت KPI المتكدسة في شريط ملخص أمني واحد بـ `tabular-nums`؛ حذف كل `rounded-[3rem]` و`rounded-[2.5rem]` و`rounded-3xl` و`backdrop-blur`؛ حذف تدرجَيْ الرسم (`L218-258`) وتدرج الهيدر (`L268`)؛ حذف `group-hover:scale-110` (`AuditLogViewer:305`) و`active:scale-90` ورمز `↺` الخام (`HealthAlerts:116` ← `<RefreshCw />`)؛ ترحيل مودال `AuditLogViewer` (`L389`) إلى `<Modal>`؛ وحذف `uppercase tracking-widest` عن العربي.
  - **`sessions` (`SessionManager.jsx` `L109-217`)**: تحويل شبكة الكروت والـ `rounded-[3rem]` إلى جدول بيانات مدمج (`tabular-nums` للتواريخ، `font-mono` للـ IP)، وترجمة `"IP & Location"` (`L178`) و`"Unknown user agent"` (`L209`).
  - **`settings` (`SettingsManager.jsx` `L86-251`), `features` (`FeatureManager.jsx` `L144-236`), `profile` (`SystemPage.jsx:256-329`, `TwoFactorSetup.jsx`), `backup` (`SystemPage.jsx:331-448`), `commercial`**: توحيد الكروت إلى `rounded-card` بدون ظلال متوهجة؛ تجميع حفظ معلومات الدعم في زر Save واحد في `SettingsManager`؛ تصغير حقول الملف الشخصي وإزالة `rounded-overlay` عن الكروت العادية؛ وتطبيق `tabular-nums` لكود الـ 2FA ونسب الإطلاق.
- [x] **`/admin/finance` (`FinancePage.jsx` + الـ 5 تابات)**:
  - إصلاح ستايل الحالة النشطة المفقود لتاب `commercial` (`FinancePage.jsx:234`) وحذف `hover:scale-105` والظل المتوهج من زر تسجيل الدفعة (`L271`).
  - **`plans` (`PlansManager.jsx` `L251-348`, `PlanCreateFormCard.jsx`, `PlanEditFormCard.jsx`, `PlanAIToolPolicy.jsx`)**: حذف طبقة التدرج العلوية `rounded-t-[2.5rem]`، حذف `animate-pulse` وأيقونات `Sparkles` على المزايا (`L325, L341`)، إلغاء `scale-105` عند التعديل (نقل التعديل لـ `<Modal>`/`Drawer`)، فكّ تداخل الكروت، وإضافة `tabular-nums`.
  - **`reports` (`FinanceReports.jsx` `L29-331`)**: حذف كارت MRR الأخضر المتدرج بهالة `blur-3xl group-hover:scale-150` و`backdrop-blur-md` (`L119-127`)، تحويل الـ 6 كروت `rounded-[2.5rem]` إلى `rounded-card` مسطّح، تحويل قوائم المتأخرات ومخاطر التسرب لجداول مدمجة، حذف `<linearGradient>` من الرسم، وإصلاح مفاتيح الترجمة الخاطئة `super_admin.ai.logs.*` (`L65, L76, L275`).
  - **`payments` (`PaymentsManager.jsx`), `subscriptions` (`ActiveSubscriptions.jsx`), `commercial` (`CommercialLaunchControls.jsx`, `CatalogSetupControl.jsx`)**: تسطيح الكروت، تقليل `p-6` إلى `px-4 py-3`، إضافة دعم الوضع الداكن للبادجات، وتنسيق `CatalogSetupControl` وتطبيق `tabular-nums`.
- [x] **باقي صفحات الأدمن**:
  - `/admin` (`Overview.jsx`, `DashboardStats.jsx`, `AdminCharts.jsx`, `ActivityFeed.jsx`, `SystemHealth.jsx`): شريط KPI مسطّح بـ `tabular-nums`، حذف البادج الميتة `"Platform Admin"` و`<linearGradient>` والعلامة المائية `<Activity size={200}>` (`SystemHealth:153`) و`dark:bg-opacity-10` المكسورة (`ActivityFeed:68`).
  - `/admin/tenants` (`TenantsManager.jsx`, `TenantDetailPanel.jsx` `L320-1063`, `TenantsPage.jsx` `L566`): إزالة إيموجي `💡` (`TenantsPage:566`)، دمج شريط البحث مع الجدول، توحيد أزرار الصف، استبدال بانر التدرج والـ `backdrop-blur-md` لقسم الـ Impersonation (`TenantDetailPanel:334-389`) بلوحة أمان محايدة واضحة، تفكيك الـ 18+ كارت داخل الـ Drawer إلى `<dl>` مقسّم، وترجمة قسم تصدير `.dmig` (`L951-1063`).
  - `/admin/users` (`UsersManager.jsx`): دمج البحث مع الجدول، حذف مربع `<User />` المكرّر، وتهدئة بادجات الأدوار الخمسة.
  - `/admin/messages` (`SupportInbox.jsx` `L57-211`, `NotificationsManager.jsx` `L54-194`): حذف الـ **9 إيموجي الخام** من `NotificationsManager` وإيموجي `📬` من `SupportInbox:164`، ودمج عدادات الدعم في شريط فلاتر مدمج بـ `tabular-nums`.
  - `/admin/system/logs` (`SystemLogs.jsx` `L122, L186-206`): إزالة غلاف `<Card>` المزدوج حول `<DataTable>`، حذف إيموجي `🎉` (`L206`)، وإضافة `tabular-nums` للطابع الزمني (`L122`).

#### 6.2 تطبيق الموبايل (`dentix_mobile`)
- [x] **الثيم الأساسي (`dentix_mobile/lib/core/theme/app_theme.dart` + `app_colors.dart`)**: جعل `CardThemeData` و`ElevatedButtonThemeData` بـ `elevation: 0` وحدود `1px` رفيعة و`radius: 8–10`، إضافة ستايل/مساعد `FontFeature.tabularFigures()`، استبدال `BottomNavigationBarThemeData` الميتة بـ `NavigationBarThemeData`، وإصلاح تباين `#0D47A1` في الوضع الداكن.
- [x] **الداشبورد (`dashboard/presentation/pages/dashboard_page.dart`)**: إزالة `l10n.welcomeBack` (`L65`) واستبداله بعنوان/تاريخ تشغيلي، كسر شبكة `2×2` المتساوية (`L159-195`) إلى Hero + شريط 3 مؤشرات، حذف مربعات/دوائر الأيقونات الملوّنة (`L97-146, L210-217`)، تعريب الـ 4 TODOs الإنجليزية (`Financial`, `Prescriptions`, `Lab Orders`, `Pending Appts`) واستبدال `\$` الثابت بـ `currency` + `tabularFigures()`، وربط الـ `onTap` للمواعيد.
- [x] **نظرة عامة مالية (`financial/presentation/pages/financial_overview_page.dart`)**: تحويل الـ 3 كروت الملوّنة بالباستيل و`CircleAvatar` الملوّن (`L208-261`) إلى أسطح محايدة بحدود رفيعة وتلوين دلالي للرقم فقط مع `tabularFigures()` وعملة العيادة.
- [x] **باقي شاشات الموبايل**:
  - `more_page.dart` و`patient_detail_page.dart`: حذف مربعات الأيقونات الملوّنة وإضافة `tabularFigures()` وتعديل تباين `AppColors.warning` وأسطح الداكن.
  - `splash_page.dart` و`login_page.dart`: استبدال `BorderRadius.circular(30)` + `blurRadius: 20` وأيقونة `Icons.local_hospital` بشعار `DentixBrandMark` مسطّح.
  - `appointment_calendar_page.dart`, `add_appointment_page.dart`, `add_patient_page.dart`, `prescriptions_list_page.dart`, `lab_orders_list_page.dart`, `patient_list_page.dart`, `settings_page.dart`, `record_payment_sheet.dart`: استكمال مفاتيح ARB لـ `app_ar.arb`/`app_en.arb`/`app_localizations*.dart` (`146` مفتاح متكافئ)، إزالة `OutlineInputBorder()` اليدوي ليرث الثيم، حذف زر التعديل الميت في `settings_page.dart:141-146`، وتطبيق `tabularFigures()` على التواريخ والأرقام والكميات.

#### 6.3 الحوكمة والحراسة التلقائية (`Governance & Automated Guardrails`)
- [x] تحديث `frontend/DESIGN.md` القديم لإزالة توصيات glassmorphism و`rounded-2xl` وتطابقه الكامل مع `DENTIX_UI_PRINCIPLES.md` و`UI_TOKEN_CONTRACT.md`.
- [x] توسيع `frontend/scripts/check-design-system-guardrails.mjs` (على الـ diff الجديد) لرصد ومنع إضافة: `bg-gradient-*` الزخرفية، `backdrop-blur-*` على محتوى الكروت والجداول، والإيموجي الخام كأيقونات واجهة + إضافة `frontend/src/tests/designSystemGuardrails.test.js`.
- [ ] مراجعة وتحديث لقطات Playwright البصرية (`frontend/e2e/ui-regression.spec.ts-snapshots/` — المرحلة الثانية في Plan 02) **فقط** بعد اعتماد التصميم الجديد من المستخدم.

#### بوابة تحقق الجولة 6 (`Wave 6 Verification Gate`)
- [x] `cd frontend && npm run build` (Exit `0`)
- [x] `cd frontend && npx vitest run --testTimeout=15000` (43 حزمة مستهدفة بما فيها `AIAdminDashboard.test.jsx`, `SecurityPanel.test.jsx`, `PlansManager.test.jsx`, `TenantDetailPanel.test.jsx`, `i18n.resources.test.js`, `designSystemGuardrails.test.js` → `43/43` files, `193/193` tests passed — Exit `0`)
- [ ] `cd frontend && node scripts/check-design-system-guardrails.mjs --strict` (تم تصفير `arbitrary-radius: 0` و`0` مخالفات جديدة في diff الجولة 6؛ بينما ما زالت `31` مخالفة قديمة خارج نطاق الجولة 6 في ملفات إرث مثل `inventory/` و`patients/` و`clinical-chart/` و`AuthProvider.jsx`)
- [ ] `cd dentix_mobile && flutter analyze && flutter test` *(بيئة `flutter` / `dart` غير مثبتة على المضيف؛ تم التحقق بدلًا منها عبر سكريبت Node لتوازن الـ ARBs والـ 107 ملفات Dart وتكافؤ الـ 146 مفتاحًا بنسبة 100% — Exit `0`)*

---

## تنبيهات حرجة ومخاطر قبل التنفيذ (Critical Pitfalls)

1. **لا تحذف `frontend/src/api/billing.js`:** رغم أن مجلد `frontend/src/features/billing/` كود ميت، فإن ملف الـ API في `src/api/billing.js` ما زال مستخدمًا في hooks نظام Finance V2.
2. **افحص الاختبارات قبل حذف أي ملف ميت:** تأكد من عدم وجود اختبارات تستورد `PatientTimeline.jsx` أو `reportAdapters.js` (`finance_reports.test.jsx` / `finance_report_export_semantics.test.js`) قبل الحذف.
3. **حافظ على `data-testid` والراوتات التوافقية:** إعادة التصميم شكلية وهيكلية في الواجهة فقط؛ لا تغيّر أسماء الـ routes أو الـ redirects في `App.jsx` ولا تزِل خطافات الاختبار.
4. **فصل الفروع (Git Branch Isolation):** يوجد حاليًا تعديلات backend غير مدمجة على الفرع الحالي (`fix/procedure-delete-cascade`) — عند بدء تنفيذ الجولة 1 يُفضّل العمل في فرع نظيف مخصص لإعادة التصميم بعيدًا عن تعديلات الباك-إند.

---

## سجل المراجعة بعد كل جولة (Round Review Log)

> أضف فقرة مطابقة لهذا القالب أسفل هذا القسم بعد إتمام كل جولة:

```markdown
### مراجعة الجولة [X] — [اسم الجولة]
- **التاريخ:** YYYY-MM-DD
- **الفرع / PR:** `branch-name` (#PR)
- **الحالة:** DONE / PARTIAL / BLOCKED
- **أبرز ما تم إنجازه:**
  - ...
- **الملفات المعدّلة / المحذوفة:**
  - `path/to/file.jsx`
- **نتائج بوابة التحقق (Real Exit Codes):**
  - `npm run build` -> Exit `0`
  - `npm test` -> Exit `0` (`X` files passed)
  - `node scripts/check-design-system-guardrails.mjs` -> Exit `0` (`...`)
- **ملاحظات / متبقيات للجولة القادمة:**
  - ...
```

### مراجعة الجولة 1 — الأساس والمكوّنات المشتركة وحذف الكود الميت
- **التاريخ:** 2026-12-13
- **الفرع / PR:** العمل محليًا في `frontend/` (تمت المحافظة على `backend/` و`docs/audits/` بدون أي تعديل)
- **الحالة:** `DONE` (الكود والبوابات الآلية مكتملة؛ الفحص البصري في المتصفح بانتظار المعاينة)
- **أبرز ما تم إنجازه:**
  - إزالة `BackgroundWrapper.jsx` وهالات الخلفية الضبابية وتثبيت خلفية صلبة (`#f8fafc` / `#0b1121`) في `index.css`؛ إزالة `.glass-card` و`.shadow-premium` وتكبير صفوف الجداول `scale-[1.002]`؛ وإضافة `tabular-nums` إلى `.text-type-numeric` وحذف الـ 8-color `safelist` من `tailwind.config.js`.
  - إعادة بناء وتنظيف 14 مكوّنًا مشتركًا في `frontend/src/shared/ui/` (`Card`, `StatCard`, `EmptyState`, `LoadingSpinner`, `AdvancedTable`, `DataTable`, `PageHeader`, `TabGroup`, `Badge`, `DentixDialog`, `GlobalBanner`, `SubscriptionBanner`, `Alert`, `SupportModal`) وإعادة بناء `SupportModal` على `DentixDialog` + `Input` + `Button`.
  - تنظيف الغلاف الرئيسي `Layout.jsx`: إزالة التدرج النصي من اسم العيادة، وتوحيد ارتفاع الشعار (`h-14`)، وإزالة `backdrop-blur-xl` و`shadow-sm` من الهيدر، وحصر ظل السايدبار على الموبايل فقط، وإزالة `scale-110` و`shadow-inner` و`animate-pulse` مع إضافة `tabular-nums`.
  - حذف 31 ملف كود ميت بالكامل (`BackgroundWrapper.jsx`، و`features/billing/*` 13 ملفًا، و`features/analytics/*` 10 ملفات، و`features/finance/reports/components/*` 5 ملفات، و`useReports.js`، و`CompensationLayout.jsx`) مع الإبقاء على `src/api/billing.js` و`reportAdapters.js`؛ وتنظيف `PatientTimeline.jsx` بصريًا مع الإبقاء عليه لخدمة اختبارات Bug #16.
- **الملفات المعدّلة / المحذوفة (50 ملفًا، +321 / -4409 سطرًا):**
  - تعديل (19 ملفًا): `frontend/src/App.jsx`, `frontend/src/index.css`, `frontend/tailwind.config.js`, `frontend/src/layouts/Layout.jsx`, `frontend/src/features/patients/PatientTabs/PatientTimeline.jsx`, `frontend/src/shared/ui/{AdvancedTable,Alert,Badge,Card,DataTable,DentixDialog,EmptyState,GlobalBanner,LoadingSpinner,PageHeader,StatCard,SubscriptionBanner,SupportModal,TabGroup}.jsx`
  - حذف (31 ملفًا): `frontend/src/shared/ui/BackgroundWrapper.jsx`, `frontend/src/features/billing/**` (13 ملفًا), `frontend/src/features/analytics/**` (10 ملفات), `frontend/src/features/finance/reports/components/**` (5 ملفات), `frontend/src/features/finance/reports/hooks/useReports.js`, `frontend/src/features/finance/pages/CompensationLayout.jsx`
- **نتائج بوابة التحقق (Real Exit Codes):**
  - `cd frontend && npm run build` → Exit `0` (4052 وحدة، نجاح PWA + verify-marketing)
  - `cd frontend && npx eslint ...` (17 ملفًا معدلًا) → Exit `0` (0 أخطاء / 0 تحذيرات)
  - `cd frontend && npx vitest run --testTimeout=15000 src/i18n.resources.test.js` → Exit `0` (`8/8` tests passed؛ ملاحظة: اختبار فحص AST استغرق `4899ms`–`5355ms` محليًا وتجاوز مهلة 5000ms الافتراضية قبل رفع المهلة، كما أكد `extractI18nKeys()` وجود `0` مفاتيح ناقصة)
  - `cd frontend && npx vitest run ...` (11 حزمة مكونات وتقارير: `StatCard`, `LoadingSpinner`, `Badge`, `OverlayPrimitives`, `PatientTimeline`, `formatClinicalNotes`, `SuperAdminAccessibilityResponsive`, `pr10CommercialFrontendConsistency`, `finance_reports`, `finance_report_export_semantics`, `SettingsManager`) → Passed (`53/53` داخل تلك الحزم)
  - `cd frontend && npx vitest run --testTimeout=15000 ...` (18 حزمة مستهلكة وأساسيات: `layoutAIAssistantVisibility`, `layoutDataPolicy`, `Modal`, `Button`, `FormPrimitives`, `ConfirmDialogFeedback`, `smoke`, `DashboardDataStates`, `Appointments`, `Overview`, `SystemLogs`, `PatientDetails.workspace`, `UsersManager`, `assistantConversation.integration`, `assistantActionReview.integration`, `finance_foundation`, `finance_navigation_contract`, `finance_datatable_mobile_contract`) → Exit `0` (`18/18` files, `127/127` tests passed)
  - `cd frontend && node scripts/check-design-system-guardrails.mjs` → Exit `0` (فحص 617 ملفًا؛ المخالفات القديمة انخفضت من `43` إلى `40`، و`arbitrary-radius` من `20` إلى `17`)
- **ملاحظات / متبقيات للجولات القادمة:**
  - `TabGroup.jsx` ما زال يحتفظ بـ `LEGACY_ICON_MAP` مؤقتًا لحين إزالة الإيموجي الخام في `PatientDetails.jsx` في الجولة 3.
  - تنظيف `activeTab === 'timeline'` في `PatientDetails.jsx:339` مؤجل للجولة 3.
  - لم يتم تشغيل الـ 212 ملف Vitest دفعة واحدة حتى النهاية بسبب البطء التسلسلي (`fileParallelism: false` + مهلة 5000ms لاختبار `i18n.resources.test.js`)؛ تم تغطية 30 حزمة اختبار مباشرة لكل الملفات المعدلة ومستهلكيها.

### مراجعة الجولة 2 — الداشبورد الرئيسي، المساعد الذكي، الإعداد الأولي، وشاشات الدخول والخطأ
- **التاريخ:** 2026-12-13
- **الفرع / PR:** العمل محليًا في `frontend/` (تمت المحافظة على `backend/` و`docs/audits/` بدون أي تعديل)
- **الحالة:** `DONE` (الكود والبوابات الآلية مكتملة؛ الفحص البصري في المتصفح بانتظار المعاينة)
- **أبرز ما تم إنجازه:**
  - **الداشبورد الرئيسي:** استبدال هيدر الترحيب باسم العيادة وتاريخ يوم العمل الفعلي مع دمج شريط الإجراءات المدمج (`DashboardQuickActions` بأزرار `Button` — زر `primary` واحد و3 `secondary`) داخل `PageHeader`؛ استبدال الـ 4 `GradientCard` بـ `KpiMetricCard` مسطّحة بهرمية واضحة (`Hero KPI` للدخل اليومي `lg:col-span-2` + 3 مؤشرات ثانوية بـ `tabular-nums`) مع الحفاظ الكامل على عقود `DashboardDataStates.test.jsx`؛ تبسيط كارت كفاءة العيادة وقائمة مواعيد اليوم؛ إزالة `<linearGradient id="colorRevenue">` مع الحفاظ على `AreaChart`/`.recharts-area-curve` في `DashboardCharts.jsx`؛ استبدال الإيموجي الخام (`📊`/`💰`/`📈`) بأيقونات Lucide.
  - **المساعد الذكي والإعداد الأولي:** استبدال الزر العائم الكرتوني `96px` المتنطط في `AIChat.jsx` بزر دائري هادئ `h-12 w-12 bg-primary-700` بأيقونة `Bot` وحذف حالة `avatarError`؛ إزالة التدرجات الأربعة (الهيدر، شريط التوثيق، فقاعة المستخدم، وزر الإرسال) وتوحيد الحبوب الخمسة إلى شيبس محايدة؛ إزالة الإيموجي الخام (`💡`/`🎤`/`🎙️`/`👋`) وعلامات `**` الخام من `scribe_mode.banner` في `ar/en`؛ تبسيط بطاقات `ActionDraft` مع `tabular-nums`؛ تحديث `AssistantLauncherButton.jsx`؛ إعادة بناء `OnboardingChecklistWidget.jsx` على قائمة `divide-y divide-border` مسطّحة بأيقونة `ListChecks`.
  - **شاشات الدخول والخطأ:** إنشاء `frontend/src/components/auth/AuthLayout.jsx` موحّد (خلفية `bg-background`، شعار `/logo.webp` مدمج `h-16 sm:h-20`، كارت `rounded-card`) وتطبيقه على `Login.jsx` و`RegisterClinic.jsx` و`ForgotPassword.jsx` و`ResetPassword.jsx` (حذف `🏥` و`⚠️` والخلفيات/الأزرار المتدرجة وإصلاح `dir` الديناميكي في التسجيل وإصلاح تمرير `isLoading` الصحيح لـ `Button`)، وتنظيف `NotFound.jsx` و`Unauthorized.jsx`.
- **الملفات الجديدة / المعدّلة (16 ملفًا):**
  - جديد (1): `frontend/src/components/auth/AuthLayout.jsx`
  - معدّل (15): `frontend/src/pages/Dashboard.jsx`, `frontend/src/features/dashboard/DashboardQuickActions.jsx`, `frontend/src/features/dashboard/DashboardCharts.jsx`, `frontend/src/features/dashboard/DashboardStateFeedback.jsx`, `frontend/src/features/ai/AIChat.jsx`, `frontend/src/features/ai/AssistantLauncherButton.jsx`, `frontend/src/features/onboarding/components/OnboardingChecklistWidget.jsx`, `frontend/src/pages/Login.jsx`, `frontend/src/pages/RegisterClinic.jsx`, `frontend/src/pages/ForgotPassword.jsx`, `frontend/src/pages/ResetPassword.jsx`, `frontend/src/pages/NotFound.jsx`, `frontend/src/pages/Unauthorized.jsx`, `frontend/src/locales/ar/translation.json`, `frontend/src/locales/en/translation.json`
- **نتائج بوابة التحقق (Real Exit Codes):**
  - `cd frontend && npx eslint <14 Wave 2 JS/JSX files>` → Exit `0` (0 أخطاء / 0 تحذيرات)
  - `cd frontend && npm run build` → Exit `0` (4053 وحدة، نجاح PWA + verify-marketing)
  - `cd frontend && npx vitest run --testTimeout=15000` (15 حزمة: `i18n.resources`, `DashboardDataStates`, `DashboardCharts`, `AIChat.accessibility`, `AIChatActionDraft`, `AIChatQuota`, `assistantActionReview.integration`, `assistantConversation.integration`, `assistantRolloutControl`, `Login`, `RegisterClinic.visibility`, `ForgotPassword.help`, `reset_password`, `AuthProvider.2fa`, `smoke`) → Exit `0` (`15/15` files, `105/105` tests passed)
  - إعادة تشغيل `RegisterClinic.visibility`, `ForgotPassword.help`, `reset_password` + `eslint` + `npm run build` بعد إصلاح `isLoading` على `Button` → Exit `0` (`3/3` files, `6/6` tests passed، 0 تحذيرات React)
  - `cd frontend && node scripts/check-design-system-guardrails.mjs` → Exit `0` (فحص 618 ملفًا؛ المخالفات القديمة ثابتة عند `40`، 0 مخالفات جديدة)
- **ملاحظات / متبقيات للجولات القادمة:**
  - جاهزون للانتقال إلى **الجولة 3 (Wave 3)**: الصفحات الإكلينيكية والمواعيد (`Patients`, `PatientDetails` + 5 تابات، و`Appointments` + 4 عروض).

### مراجعة الجولة 3 — `2026-12-13` — الحالة: `DONE`
- **الملفات المعدّلة (34 ملفًا في `frontend/` بدون أي مساس بـ `backend/`):**
  - **دليل المرضى (5 ملفات):** `Patients.jsx`, `PatientFilters.jsx`, `PatientQuickActions.jsx`, `PatientQuickFilters.jsx`, `PatientTable.jsx` (إزالة `backdrop-blur-md` والظلال، عداد المرضى الحي، و`tabular-nums`).
  - **ملف المريض ومخطط الأسنان وخطط العلاج (13 ملفًا):** `PatientDetails.jsx` (أيقونات Lucide + `TabGroup underline` بدون كارت خارجي مكرّر), `PatientInfoCard.jsx`, `PatientChartTabPanel.jsx`, `ChairsideSelectionBar.jsx`, `PlanOverlayActiveBanner.jsx`, `ChartStickyToolBanner.jsx`, `ClinicalWorkspaceStatusBanner.jsx`, `ClinicalChartWorkspaceShell.jsx`, `ClinicalChartComparisonCard.jsx`, `ClinicalChartInspector.jsx`, `ChartQuickActionLauncher.jsx`, `TreatmentPlansCard.jsx`, `PlanCard.jsx`, `PlanPhaseCard.jsx`, `PlanItemRow.jsx` (تفكيك تداخل الـ 5 مستويات لـ `divide-y` وتوحيد ألوان الإجراء الأساسي وحذف `Sparkles` الديكوري و`animate-pulse` و`hover:scale`).
  - **سجل العلاجات وجلسات الرعاية (5 ملفات):** `TreatmentHistory.jsx`, `GenericVisitWorkspace.jsx`, `RctStructuredCard.jsx`, `ContinueTreatmentCard.jsx`, `CareSessionActiveBanner.jsx` (استبدال `Sparkles` بـ `Ruler` و`⚠` بـ `AlertTriangle`، إزالة `animate-pulse`/`animate-ping`، وتعريب حالات الخطوات مع `tabular-nums`).
  - **الفواتير والملفات والأشعة والمعامل (3 ملفات):** `PatientBilling.jsx` (شريط ملخص `divide-x` يبرز المتبقي فقط عند `> 0`، إصلاح `text-start`، و`tabular-nums`), `PatientFiles.jsx` (نقل البيانات والوسوم السريرية من فوق صورة الأشعة إلى شريط سفلي نظيف + `<ExternalLink />`), `LabOrdersTab.jsx` (تحويل المودال المخصص إلى `<Modal>` المشترك مما خفّض مخالفات الحراسة بمقدار 1).
  - **المواعيد والمتابعات (4 ملفات):** `Appointments.jsx` (إخفاء كروت الإحصاء العلوية عند فتح `?view=follow-ups`، دمج حالة الموعد في `StatusSelect`، تنظيف كانبان بدون `backdrop-blur`/`shadow-inner`), `NextVisitQueue.jsx`, `WeeklyCalendar.css` (استبدال 5 تدرجات بألوان إكلينيكية مسطّحة بحد جانبي `3px` لـ Light/Dark + `tabular-nums`), `FollowUpDashboard.jsx` (شريط KPI موحّد تفاعلي يبرز المتأخرات فقط عند `> 0` بدون تكرار صف الفلاتر، وتعريب الحالات).
  - **الترجمة (ملفان):** `frontend/src/locales/ar/translation.json`, `frontend/src/locales/en/translation.json` (إضافة مفاتيح `care_session.step_partial/skipped/pending` و`follow_up.status_*` بتكافؤ تام).
- **نتائج بوابة التحقق (أوامر منفّذة فعليًا):**
  - `cd frontend && npx eslint <31 Wave 3 JS/JSX files>` → Exit `0` (0 errors, 0 warnings)
  - `cd frontend && npm run build` → Exit `0` (4053 وحدة، نجاح PWA + verify-marketing)
  - `cd frontend && npx vitest run --testTimeout=15000` (18 حزمة: `i18n.resources`, `Patients.archive`, `PatientInfoCard`, `PatientDetails.workspace`, `PatientDetails.chartRoots`, `PatientDetails.identityLoading`, `TreatmentPlansCard`, `TreatmentHistoryCareSessions`, `ContinueTreatmentMultiProcedure`, `PatientBilling`, `LabOrdersTab`, `ClinicalWorkspaceStatusBanner`, `PatientDetailsCareSessionIntegration`, `Appointments`, `NextVisitQueue`, `FollowUpDashboard`, `CareSessionAppointmentIntegration`, `usePatientAttachments`) → Exit `0` (`18/18` files, `160/160` tests passed)
  - `cd frontend && node scripts/check-design-system-guardrails.mjs` → Exit `0` (فحص 618 ملفًا؛ تراجعت المخالفات القديمة من `40` إلى `39` بعد ترحيل مودال `LabOrdersTab.jsx`، و0 مخالفات جديدة)
- **ملاحظات / متبقيات للجولات القادمة:**
  - جاهزون للانتقال إلى **الجولة 4 (Wave 4)**: النظام المالي V2 (`/finance/*`) وإصلاح خلل الألوان الدلالية في `<Money colored />` و`MetricCard`.

### مراجعة الجولة 4 — `2026-12-13` — الحالة: `DONE`
- **الملفات المُنشأة والمعدّلة (35 ملفًا في `frontend/` بدون أي مساس بـ `backend/` أو أي اختبار):**
  - **ملف جديد (1):** `frontend/src/features/finance/utils/financeLabels.js` (مساعدات ترجمة ثابتة لتصنيفات المصروفات ومسميات الوظائف في مسير الرواتب).
  - **المكوّنات المشتركة والغلاف (8 ملفات):** `Money.jsx` (إضافة `tone="neutral|positive|negative|warning"`), `MetricCard.jsx` (إزالة `scope="period"` التلقائي، حذف مربع الأيقونة الملوّن، إضافة `emphasis="hero"` و`tone`), `DataTable.jsx`, `DateRangePicker.jsx`, `FilterBar.jsx`, `FinanceLayout.jsx`, `FinanceNav.jsx` (إزالة `backdrop-blur-sm` والظلال), `FinanceHeader.jsx`.
  - **نظرة عامة وحسابات المرضى (7 ملفات):** `HeadlineMetrics.jsx` (ترقية صافي النتيجة التشغيلية لـ Hero), `ObligationsSection.jsx` (لوحة التزامات مسطّحة موحّدة بدون ألوان قوس قزح), `FinancialTrendChart.jsx` (إزالة `<linearGradient>` و`backdrop-blur-sm`), `RecentActivityPreview.jsx`, `OverviewPage.jsx`, `PatientAccountsPage.jsx` و`PatientStatementDrawer.jsx` (تصحيح اللون الأخضر للديون إلى `tone="warning"` عند `> 0`، تفكيك كروت السجل لـ `divide-y`، وتمرير `onReset`).
  - **حركات النقدية (8 ملفات):** `PaymentsPage.jsx`, `PaymentDetailDrawer.jsx` (تحويل الصناديق الأربعة لـ `<dl>` مقسّم وحذف البادجات الديكورية), `RecordPaymentModal.jsx`, `ExpensesPage.jsx`, `AddExpenseDrawer.jsx`, `DeleteExpenseModal.jsx` (تصحيح اللون الأخضر للمصروفات، تعريب التصنيفات والعامية المصرية، وتقليص بادجات الفترة), `ActivityPage.jsx`, `ActivityTypeBadge.jsx` (تهدئة ألوان الصادر مع الحفاظ على `(+)`/`(−)`، ترقية صافي الحركة لـ Hero، واحترام لغة الواجهة).
  - **فريق العمل والتقارير (9 ملفات):** `DoctorCompensationPage.jsx`, `DoctorSettingsDrawer.jsx`, `DoctorCompensationEquation.jsx` (شريط معادلة مقسّم مسطّح وإزالة اللون الأخضر عن تكاليف المعمل والمستحقات), `DoctorDetailPage.jsx` (تصحيح رابط الرجوع `/finance/team/doctors` ولغة التاريخ وألوان الخصم والمعامل), `PayrollPage.jsx`, `MonthPicker.jsx`, `SalaryPaymentDrawer.jsx`, `StaffSettingsDrawer.jsx` (إبراز المتبقي للصرف بـ `tone="warning"`، تعريب المسميات الوظيفية، وتمرير `onReset`), `ReportsPage.jsx` (جدول مقارنة فترات واحد بدل 8 كروت متداخلة، وضغط المصادر التشغيلية السفلية لشريط روابط مدمج).
  - **الترجمة (ملفان):** `frontend/src/locales/ar/translation.json`, `frontend/src/locales/en/translation.json` (إضافة مفاتيح `finance.payments.filter_*_prefix`, `finance.expenses.categories.*`, `finance.compensation.treatments_tab/lab_orders_tab`, `finance.payroll.roles.*`, `finance.reports.col_*` وتصحيح `finance.expenses.lab_hint` إلى العربية الفصحى بتكافؤ تام).
- **نتائج بوابة التحقق (أوامر منفّذة فعليًا):**
  - `cd frontend && npx eslint <33 Wave 4 JS/JSX files>` → Exit `0` (0 errors, 0 warnings)
  - `cd frontend && npm run build` → Exit `0` (4054 وحدة، نجاح PWA + verify-marketing)
  - `cd frontend && npx vitest run --testTimeout=15000` (17 حزمة: `i18n.resources`, `finance_foundation`, `finance_navigation_contract`, `finance_datatable_mobile_contract`, `finance_overview`, `finance_patient_accounts`, `finance_payments`, `finance_expenses`, `finance_activity`, `finance_doctor_compensation`, `finance_payroll`, `finance_reports`, `finance_authoritative_zero_values`, `finance_date_presets_timezone`, `finance_report_export_semantics`, `useFinancePermissions`, `PatientBilling`) → Exit `0` (`17/17` files, `106/106` tests passed)
  - `cd frontend && node scripts/check-design-system-guardrails.mjs` → Exit `0` (فحص 619 ملفًا؛ المخالفات القديمة ثابتة عند `39`، و0 مخالفات جديدة)
- **ملاحظات / متبقيات للجولات القادمة:**
  - جاهزون للانتقال إلى **الجولة 5 (Wave 5)**: التشغيل والإعدادات والمستخدمين (`Labs`, `Inventory`, `Settings`, `Users`, `Profile`, `Support`, `Print`).

### مراجعة الجولة 5 — `2026-12-13` — الحالة: `DONE`
- **الملفات المعدّلة (29 ملفًا في `frontend/` بدون أي مساس بـ `backend/` أو أي اختبار):**
  - **المعامل وتفاصيل المعمل (5 ملفات):** `Labs.jsx`, `LabDetailsModal.jsx` (ترحيل المودال الخارجي إلى `<Modal>` المشترك مع الحفاظ على `rounded-2xl dark:bg-slate-900` و`LabDetailsModal.test.jsx`، واستبدال `<Crown>` و`gradient` بأيقونات دلالية وتوكنز `primary`), `LabOverviewTab.jsx`, `LabOrdersSubTab.jsx` (توحيد `text-start` وتعريب الحالات ولغة التاريخ الديناميكية), `LabPaymentsSubTab.jsx` (تعريب طرق الدفع عبر مساعد ثابت مع حفظ القيم البرمجية للـ API).
  - **المخزون والمستودعات (3 ملفات):** `Inventory.jsx` (إصلاح الوضع الداكن لكروت الصلاحية وإزالة `animate-in`), `StockList.jsx` (إزالة `uppercase tracking-wide` عن العربي وإضافة `aria-label` و`tabular-nums`), `WarehouseList.jsx` (إصلاح الوضع الداكن الكامل وحذف مربع الأيقونة الملوّن وترجمة تلميح الحذف).
  - **الإعدادات والتابات والخدمات (13 ملفًا):** `Settings.jsx` (حذف بانر الشطرنج والتوست المخصص وتمرير جسر `toast`), `GeneralSettings.jsx`, `SubscriptionSettings.jsx` (تسطيح الكروت وحذف `uppercase` وإضافة `tabular-nums`), `ServicesSettings.jsx`, `ProceduresSettings.jsx` (ترحيل المودالَيْن إلى `<Modal>` وحذف `💡` مع الحفاظ على كل `data-testid` و`ProcedureChartAppearanceControl`), `PriceLists.jsx` و`InsuranceProviders.jsx` (إصلاح الوضع الداكن الكامل وترحيل الـ 3 مودالات المخصصة إلى `<Modal>` وتصحيح `text-right`), `BackupSettings.jsx` (إصلاح الوضع الداكن في كارت Drive ومنطقة الخطر والحفاظ على `title={undefined}` وتوقيع `t()`), `RxSettings.jsx`, `WorkflowTemplateList.jsx` (إصلاح `start-3`/`ps-9` و`size="sm"`), `PwaInstallSection.jsx`, `PwaPushSection.jsx`, `PwaDiagnostics.jsx`.
  - **المستخدمون والملف الشخصي والدعم والطباعة (6 ملفات):** `UsersManager.jsx` (حذف الـ 6 إيموجي وتحويل الكروت القوس قزح لجدول دلالي موحّد + ترحيل المودال إلى `<Modal>`), `UserProfile.jsx` و`SecuritySettings.jsx` (حذف بانر الشطرنج والتوست المخصص واستخدام `PageHeader`/`TabGroup` و`tabular-nums` للـ IP والجلسات), `Support.jsx` (دمج مواعيد العمل وإزالة التدرج وإصلاح الداكن وتكسر الموبايل مع الحفاظ على `title={supportInfo.email}`), `PrintInvoice.jsx`, `PrintRx.jsx` (ضمان `text-slate-900` و`tabular-nums` على ورق الطباعة).
  - **الترجمة (ملفان):** `frontend/src/locales/ar/translation.json`, `frontend/src/locales/en/translation.json` (تنظيف النصوص المختلطة مثل `معلق (Pending)` و`ننفذ` و`Expiring Soon` وإضافة مفاتيح `labs.details.payments.methods`, `users.table`, `insurance.*_fail`, `settings.price_lists.*_fail`, `inventory.warehouses.delete_tooltip` بتكافؤ تام).
- **نتائج بوابة التحقق (أوامر منفّذة فعليًا):**
  - `cd frontend && npx eslint <all 27 Wave 5 JS/JSX files>` → Exit `0` (0 errors, 0 warnings)
  - `cd frontend && npm run build` → Exit `0` (4054 وحدة، نجاح PWA + `verify-marketing`)
  - `cd frontend && npx vitest run --testTimeout=15000` (15 حزمة: `i18n.resources`, `LabDetailsModal`, `LabStatusMappingAndBadges`, `LabOrdersTab`, `WarehouseList`, `Settings.backupReadiness`, `BackupSettings`, `GeneralSettings`, `SubscriptionSettings`, `PwaDiagnostics`, `SecuritySettings`, `UsersManager`, `procedureChartSettingsAndLauncher`, `WorkflowTemplateEditor`, `SettingsManager`) → Exit `0` (`15/15` files, `90/90` tests passed، 0 ملفات اختبار معدّلة)
  - `cd frontend && node scripts/check-design-system-guardrails.mjs` → Exit `0` (فحص 619 ملفًا؛ انخفضت المخالفات القديمة من `39` إلى `32` بعد ترحيل 7 مودالات مخصصة إلى `<Modal>`، و0 مخالفات جديدة)
- **ملاحظات / متبقيات للجولات القادمة:**
  - جاهزون للانتقال إلى **الجولة 6 (Wave 6)**: لوحة `Super Admin` + تطبيق الموبايل (`dentix_mobile`) + الحوكمة والحراسة التلقائية.

### مراجعة الجولة 6 — `2026-12-13` — الحالة: `PARTIAL` (`6 / 6` جولات مكتملة برمجيًا؛ بانتظار المراجعة البصرية وبيئة Flutter)
- **الملفات المعدّلة / المنشأة:**
  - **لوحة `Super Admin` و`shared/ui` (الويب):** `frontend/src/pages/admin/{Overview,TenantsPage,UsersPage,FinancePage,CommunicationsPage,SystemPage,SystemLogs}.jsx`, `frontend/src/features/admin/SuperAdmin/{DashboardStats,AdminCharts,ActivityFeed,SystemHealth,AIAdminDashboard,HealthAlerts,SecurityPanel,AuditLogViewer,SessionManager,SettingsManager,FeatureManager,TwoFactorSetup,PlansManager,PlanCreateFormCard,PlanEditFormCard,PlanAIToolPolicy,FinanceReports,PaymentsManager,ActiveSubscriptions,CommercialLaunchControls,CatalogSetupControl,TenantsManager,TenantDetailPanel,TenantCommercialOverrides,UsersManager,SupportInbox,NotificationsManager,SuperAdminCommandPalette}.jsx`, `frontend/src/features/admin/SuperAdmin/hooks/useSystemHealth.js`, `frontend/src/shared/ui/{CommandPalette,PatientSelect,ToastProvider,TabGroup}.jsx`.
  - **الترجمة (الويب):** `frontend/src/locales/superAdmin.js`, `frontend/src/locales/en/translation.json`, `frontend/src/locales/ar/translation.json` (تنظيف النصوص غير المترجمة ومفاتيح `.dmig` وتكافؤ `ar`/`en`).
  - **تطبيق الموبايل (`dentix_mobile`, 24 ملفًا بدون مساس بـ `.freezed.dart`/`.g.dart`):** `dentix_mobile/lib/core/constants/app_constants.dart`, `dentix_mobile/lib/core/theme/{app_colors,app_theme}.dart`, `dentix_mobile/lib/shared/widgets/dentix_brand_mark.dart` (`DentixBrandMark`), `dentix_mobile/lib/core/router/app_router.dart`, `dentix_mobile/lib/core/l10n/{app_en.arb,app_ar.arb,app_localizations.dart,app_localizations_en.dart,app_localizations_ar.dart}`, و14 ملف شاشات/كيان (`splash_page`, `login_page`, `dashboard_page`, `financial_overview_page`, `record_payment_sheet`, `financial_transaction_entity`, `more_page`, `settings_page`, `patient_list_page`, `add_patient_page`, `patient_detail_page`, `appointment_calendar_page`, `add_appointment_page`, `prescriptions_list_page`, `lab_orders_list_page`).
  - **الحوكمة والحراسة:** إعادة كتابة `frontend/DESIGN.md` إلى `v2.0.0`, توسيع `frontend/scripts/check-design-system-guardrails.mjs` (إضافة قواعد `decorative-gradient`, `content-backdrop-blur`, `raw-ui-emoji` + فلترة الـ diff وتصدير دوال الاختبار), وإنشاء `frontend/src/tests/designSystemGuardrails.test.js`.
  - **التثبيت على حدود النطاق:** صفر تعديلات في `backend/`, `docs/audits/`, `frontend/e2e/` (اللقطات البصرية لم تُحدّث بعد), وأي ملف اختبار قائم مسبقًا.
- **نتائج بوابة التحقق (أوامر منفّذة فعليًا بعد آخر تعديل):**
  - `cd frontend && npx eslint --max-warnings 0 scripts/check-design-system-guardrails.mjs src/tests/designSystemGuardrails.test.js src/locales/superAdmin.js src/pages/admin/*.jsx src/features/admin/SuperAdmin/*.jsx src/features/admin/SuperAdmin/hooks/useSystemHealth.js src/shared/ui/{CommandPalette,PatientSelect,ToastProvider,TabGroup}.jsx` → Exit `0` (`0` errors, `0` warnings)
  - `cd frontend && npm run build` → Exit `0` (`4054` modules transformed)
  - `cd frontend && npx vitest run --testTimeout=15000 src/i18n.resources.test.js src/tests/designSystemGuardrails.test.js src/features/admin/SuperAdmin/*.test.* src/pages/admin/*.test.* src/shared/ui/*.test.*` → Exit `0` (`43/43` test files passed, `193/193` tests passed)
  - `cd frontend && node scripts/check-design-system-guardrails.mjs` → Exit `0` (`620` source files; `31` legacy findings total across 9 rules — original 6 rules at `11` with `arbitrary-radius: 0`; `scanAddedDiffText` over Wave 6 & full uncommitted `src` diff = `0` new violations)
  - تحقق الموبايل عبر Node (`dentix_mobile/`) → Exit `0` (`146` unique keys & `0` duplicates in `app_en.arb`/`app_ar.arb`, `0` missing/identical stubs, `146/146/146` getters across `app_localizations*.dart`, delimiter check passed on `107` non-generated `.dart` files, `0` occurrences of `Icons.local_hospital`, `\$`, `EdgeInsets.only(left|right)`)
- **متبقيات معتمدة على البيئة / المراجعة البشرية:**
  - `flutter analyze && flutter test` لم يُنفّذ لعدم تثبيت `flutter` و`dart` على المضيف؛ يتطلب تشغيله في بيئة Flutter.
  - لقطات Playwright البصرية (`frontend/e2e/ui-regression.spec.ts-snapshots/`) لم تُعدّل بانتظار المعاينة والموافقة البصرية من المستخدم.


