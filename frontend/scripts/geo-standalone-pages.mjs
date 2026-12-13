/**
 * geo-standalone-pages.mjs
 * Dedicated bilingual GEO/AI-search standalone pages targeting high-intent
 * conversational queries without keyword cannibalization:
 * - /ar/how-to-choose-dental-clinic-software & /en/how-to-choose-dental-clinic-software
 * - /ar/paper-vs-cloud-dental-software & /en/paper-vs-cloud-dental-software
 * - /ar/dental-odontogram-guide & /en/dental-odontogram-guide
 * - /ar/faq & /en/faq
 *
 * Truthfulness rules:
 * - Restates only verified Dentix capabilities already published on dentixs.app
 *   or documented in docs/product/CURRENT_STATE.md.
 * - Zero fabricated prices, trials, ratings, customer counts, or certifications.
 * - External statistics are verified at source (WHO 2025-03-17, ADA MouthHealthy).
 */
import {
  GEO_EXPANSION_DATE,
  ORIGIN,
  ORGANIZATION_ID,
  WEBSITE_ID,
  buildFaqNode,
  buildHowToNode,
  buildSpeakable,
} from './seo-shared.mjs';
import {
  renderFaqSection,
  renderQuickAnswer,
  renderSourceNote,
  renderTable,
} from './guide-content.mjs';

const WHO_URL = 'https://www.who.int/news-room/fact-sheets/detail/oral-health';
const ADA_URL = 'https://www.mouthhealthy.org/all-topics-a-z/baby-teeth';

function baseArticleGraph({ canonicalUrl, headline, description, lang }) {
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'Organization',
        '@id': ORGANIZATION_ID,
        name: 'Dentix',
        url: ORIGIN,
        logo: `${ORIGIN}/logo.webp`,
      },
      {
        '@type': 'Article',
        '@id': `${canonicalUrl}#webpage`,
        url: canonicalUrl,
        headline,
        description,
        inLanguage: lang,
        isPartOf: {
          '@type': 'WebSite',
          '@id': WEBSITE_ID,
          url: ORIGIN,
          name: 'Dentix',
        },
      },
    ],
  };
}

function buildChooseGuide(lang, helpers) {
  const isAr = lang === 'ar';
  const slug = 'how-to-choose-dental-clinic-software';
  const canonicalUrl = `${ORIGIN}/${lang}/${slug}`;
  const otherLang = isAr ? 'en' : 'ar';

  const quick = isAr
    ? 'لاختيار برنامج إدارة عيادة أسنان مناسب، تحقق من 6 أساسيات قبل التفعيل: العمل من المتصفح دون سيرفر محلي، دعم العربية والإنجليزية حسب كل مستخدم، مخطط أسنان للبالغين والأطفال، جدول مواعيد بقائمة انتظار، تتبع الفواتير وتكاليف المعامل، وعزل بيانات كل عيادة.'
    : 'To choose dental clinic management software, verify six essentials before activation: browser access with no local server, per-user Arabic and English interface support, adult and pediatric dental charting, a live appointment waiting queue, billing and dental lab tracking, and tenant data isolation.';

  const criteriaTable = isAr
    ? {
        caption: 'معايير تقييم برنامج إدارة عيادة الأسنان',
        headers: ['المعيار', 'ما يجب التحقق منه', 'كيف يغطيه Dentix'],
        rows: [
          ['التشغيل والأجهزة', 'هل يعمل على الكمبيوتر والتابلت دون خادم داخلي؟', 'يعمل من المتصفح ويمكن تثبيته كتطبيق (PWA) دون سيرفر محلي'],
          ['اللغة للفريق', 'هل يختار كل موظف لغته دون تغيير لغة الآخرين؟', 'واجهة عربية (RTL) وإنجليزية (LTR) مستقلة لكل مستخدم'],
          ['الملف الطبي والمخطط', 'هل يجمع التنبيهات والأشعة ومخطط أسنان للبالغين والأطفال؟', 'سجل طبي إلكتروني ومخطط أسنان (Odontogram) على مستوى أسطح السن'],
          ['المواعيد والانتظار', 'هل يربط الاستقبال بغرفة الكشف لحظياً؟', 'حالات حجز حية وقائمة انتظار عند الاستقبال وقائمة متابعة للجلسات'],
          ['المالية والمعامل', 'هل يربط الإجراء بالحساب ويتابع ديون المعامل؟', 'كشف حساب للمريض، سندات قبض، طلبات معامل، ومصروفات تشغيلية'],
          ['الصلاحيات وعزل البيانات', 'هل يرى كل دور ما يحتاجه فقط مع عزل بيانات العيادة؟', 'صلاحيات حسب الدور (طبيب، استقبال، إدارة) وعزل بيانات بين العيادات'],
        ],
      }
    : {
        caption: 'Checklist for evaluating dental clinic software',
        headers: ['Criterion', 'What to verify', 'How Dentix handles it'],
        rows: [
          ['Deployment and devices', 'Does it run on computers and tablets without an on-premise server?', 'Runs in modern web browsers and can be installed as a PWA with no local server'],
          ['Bilingual team workflow', 'Can reception and dentists use different interface languages?', 'Full Arabic (RTL) and English (LTR) support configured independently per user'],
          ['Records and charting', 'Does it combine medical alerts, X-rays, and adult/pediatric charting?', 'Electronic dental records plus an interactive surface-level odontogram'],
          ['Appointments and queue', 'Does reception see live visit status and waiting order?', 'Live appointment statuses, front-desk waiting queue, and multi-visit follow-up lists'],
          ['Finances and lab costs', 'Do treatments update balances and track dental lab dues?', 'Integrated patient ledger, receipts, lab orders/technician dues, and clinic expenses'],
          ['Roles and isolation', 'Are permissions scoped per role and clinic records isolated?', 'Role-based access (Doctor, Reception, Admin) and strict tenant data isolation'],
        ],
      };

  const steps = isAr
    ? [
        'حدد احتياجات فريقك اليومية: عدد الأطباء وموظفي الاستقبال، وهل تحتاج العيادة واجهة عربية وإنجليزية معاً.',
        'راجع سير العمل السريري المطلوب: التنبيهات المرضية، صور الأشعة، مخطط الأسنان للبالغين والأطفال، وجلسات علاج الجذور.',
        'تحقق من الدورة المالية: ربط الإجراء بحساب المريض، إصدار سندات القبض، وتتبع طلبات ومستحقات معامل الأسنان.',
        'تواصل مع فريق البرنامج لتأكيد تفاصيل الاشتراك ومدة التفعيل قبل نقل عمل العيادة.',
      ]
    : [
        'Map your daily clinic team: doctor, reception, and manager roles, and whether staff need Arabic and English interfaces.',
        'Check required clinical charting: medical alerts, attached X-rays, adult and pediatric odontograms, and endodontic session notes.',
        'Verify financial controls: linking chart procedures to patient balances, issuing payment receipts, and tracking dental lab dues.',
        'Contact the vendor team to confirm available subscription options, cost, and activation details before rolling out.',
      ];

  const faq = isAr
    ? [
        { question: 'ما أهم فرق بين البرنامج السحابي وبرنامج سطح المكتب لعيادة الأسنان؟', answer: 'البرنامج السحابي يعمل من متصفح الإنترنت على الكمبيوتر والتابلت دون الحاجة لسيرفر داخل العيادة أو تثبيت على كل جهاز، بينما برامج سطح المكتب تعتمد عادةً على جهاز محلي وتثبيت تقليدي.' },
        { question: 'هل أحتاج إلى أجهزة خاصة لتشغيل Dentix في العيادة؟', answer: 'لا. يعمل Dentix داخل متصفحات الويب الحديثة على الكمبيوتر أو التابلت، ويمكن تثبيته كتطبيق ويب (PWA) دون الحاجة لخادم محلي.' },
        { question: 'هل يمكن للطبيب استخدام الإنجليزية بينما يعمل الاستقبال بالعربية؟', answer: 'نعم. يختار كل مستخدم لغة واجهته داخل حسابه (عربي أو إنجليزي) دون التأثير على بقية أعضاء الفريق.' },
        { question: 'كيف أتأكد أن البرنامج يغطي حسابات المعامل ومصروفات العيادة؟', answer: 'تحقق من وجود وحدة لتسجيل طلبات معامل الأسنان وتكاليفها وحساب مستحقات الفنيين، إلى جانب سجل للمصروفات التشغيلية اليومية كما في Dentix.' },
        { question: 'كيف أستفسر عن خطة الاشتراك المناسبة لعيادتي في Dentix؟', answer: 'تواصل مباشرة مع فريق Dentix عبر واتساب +201010285288 أو البريد الإلكتروني support@dentixs.app لمناقشة حجم فريقك والباقة المتاحة قبل التفعيل.' },
      ]
    : [
        { question: 'What is the main difference between cloud and desktop dental software?', answer: 'Cloud software runs in a web browser on computers and tablets without an on-premise clinic server or per-device installation, while traditional desktop tools rely on local hardware setup.' },
        { question: 'Do I need specialized hardware to run Dentix in my clinic?', answer: 'No. Dentix runs inside modern web browsers on computers or tablets and can be installed as a PWA without a local clinic server.' },
        { question: 'Can dentists use English while the reception desk uses Arabic?', answer: 'Yes. Each staff member chooses their preferred interface language inside their own account without changing anyone else on the team.' },
        { question: 'How do I verify that software covers lab costs and clinic expenses?', answer: 'Check that the platform records dental laboratory orders and technician dues alongside daily operating expenses and patient payment receipts, as Dentix does.' },
        { question: 'How do I ask about the right Dentix subscription for my clinic?', answer: 'Message the Dentix team on WhatsApp +201010285288 or email support@dentixs.app to confirm available subscription details, cost, and duration before activation.' },
      ];

  const faqTitle = isAr ? 'الأسئلة الشائعة' : 'Frequently asked questions';
  const howToTitle = isAr ? 'كيف تقارن وتختار برنامج العيادة في 4 خطوات؟' : 'How do you evaluate dental clinic software in 4 steps?';

  const contentHtml = `
      <nav class="toc-box" aria-label="${isAr ? 'محتويات الدليل' : 'Guide sections'}">
        <span class="toc-label">${isAr ? 'محاور الدليل:' : 'In this guide:'}</span>
        <a class="toc-pill" href="#s1">${isAr ? 'معايير الاختيار' : 'Selection Criteria'}</a>
        <a class="toc-pill" href="#s2">${isAr ? 'خطوات التقييم' : '4-Step Evaluation'}</a>
        <a class="toc-pill" href="#s3">${isAr ? 'أسئلة قبل التفعيل' : 'Before Activation'}</a>
        <a class="toc-pill" href="#faq">${faqTitle}</a>
      </nav>

      <div class="prose-card">
        ${renderQuickAnswer(lang, quick)}

        <section id="s1" class="prose-section">
          <h2>${isAr ? 'ما المعايير الأساسية لاختيار برنامج إدارة عيادة أسنان؟' : 'What criteria matter when choosing dental clinic software?'}</h2>
          <p>${isAr
            ? 'اختيار نظام لعيادة الأسنان يعتمد على التوافق مع حركة العمل اليومية بين الاستقبال وطبيب الأسنان والإدارة. الجدول التالي يلخص المعايير العملية التي ينبغي فحصها قبل اعتماد أي برنامج:'
            : 'Choosing dental practice management software depends on how well it connects the reception desk, dentists at the chair, and clinic management. The table below summarizes the practical criteria to check before adopting a system:'}</p>
          ${renderTable(criteriaTable)}
        </section>

        <section id="s2" class="prose-section">
          <h2>${howToTitle}</h2>
          <p>${isAr
            ? 'اتبع هذه الخطوات العملية لتقييم جاهزية النظام لعيادتك دون تعطيل جدول المرضى:'
            : 'Follow these four practical steps to evaluate a platform for your clinic without disrupting daily patient care:'}</p>
          <ol class="prose-list">
            ${steps.map((step) => `<li>${step}</li>`).join('\n            ')}
          </ol>
        </section>

        <section id="s3" class="prose-section">
          <h2>${isAr ? 'ما الذي يجب تأكيده مع فريق البرنامج قبل الاشتراك؟' : 'What should you confirm with the team before subscribing?'}</h2>
          <p>${isAr
            ? 'قبل الاتفاق على التفعيل أو التجديد، راجع مع فريق الدعم الباقة المتاحة والتكلفة ومدة الاشتراك والأدوار المشمولة. يمكنك استكشاف تفاصيل النظام في <a href="/ar/dental-clinic-management-software">دليل برنامج إدارة عيادات الأسنان</a> أو زيارة <a href="/ar/plans">صفحة خيارات الاشتراك</a>.'
            : 'Before agreeing to activation or renewal, confirm the available plan, cost, subscription duration, and included capabilities directly with support. You can review the full workflow in our <a href="/en/dental-clinic-management-software">Dental Clinic Management Software Guide</a> or visit the <a href="/en/plans">Subscription Plans page</a>.'}</p>
        </section>

        ${renderFaqSection(faqTitle, faq)}
      </div>
      ${helpers.renderRelatedGuides(lang, slug)}
      ${helpers.renderCtaBand(lang)}`;

  const headline = isAr ? 'كيف تختار برنامج إدارة عيادة أسنان؟' : 'How to Choose Dental Clinic Management Software';
  const desc = isAr
    ? 'دليل عملي لاختيار برنامج إدارة عيادة الأسنان: العمل من المتصفح، الواجهة العربية والإنجليزية، مخطط الأسنان، قوائم الانتظار، وحسابات العيادة.'
    : 'Practical checklist to choose dental clinic management software: browser access, Arabic/English UI, odontogram charting, waiting queues, and billing.';

  return helpers.renderSubpageLayout({
    lang,
    dir: isAr ? 'rtl' : 'ltr',
    canonicalUrl,
    hreflangAr: `${ORIGIN}/ar/${slug}`,
    hreflangEn: `${ORIGIN}/en/${slug}`,
    hreflangDefault: `${ORIGIN}/ar/${slug}`,
    targetLangUrl: `/${otherLang}/${slug}`,
    targetLangText: isAr ? 'English' : 'العربية',
    targetLangAria: isAr ? 'Switch to English software selection guide' : 'التبديل إلى دليل اختيار برنامج عيادة الأسنان بالعربية',
    targetLangCode: otherLang,
    title: isAr ? 'Dentix — كيف تختار برنامج إدارة عيادة أسنان؟' : 'Dentix — How to Choose Dental Clinic Software',
    metaDescription: desc,
    activeNav: 'guides',
    kicker: isAr ? 'دليل الاختيار' : 'Selection Guide',
    heroTitle: headline,
    heroLead: isAr
      ? 'قائمة فحص عملية تساعد أصحاب عيادات الأسنان على مقارنة الأنظمة السحابية والتحقق من جاهزية الملفات والمخطط والمواعيد والحسابات قبل التفعيل.'
      : 'A practical evaluation checklist to help dental clinic owners compare cloud software across patient records, charting, waiting queues, and finances.',
    structuredData: baseArticleGraph({ canonicalUrl, headline, description: desc, lang }),
    breadcrumbName: isAr ? 'اختيار برنامج العيادة' : 'Choose Clinic Software',
    datePublished: GEO_EXPANSION_DATE,
    dateModified: GEO_EXPANSION_DATE,
    extraStructuredNodes: [
      buildHowToNode({ id: `${canonicalUrl}#howto`, lang, name: howToTitle, steps }),
      buildFaqNode({ id: `${canonicalUrl}#faq`, lang, items: faq }),
    ],
    contentHtml,
  });
}

function buildPaperVsCloudGuide(lang, helpers) {
  const isAr = lang === 'ar';
  const slug = 'paper-vs-cloud-dental-software';
  const canonicalUrl = `${ORIGIN}/${lang}/${slug}`;
  const otherLang = isAr ? 'en' : 'ar';

  const quick = isAr
    ? 'الفرق الجوهري بين الدفاتر الورقية وبرنامج عيادة الأسنان السحابي هو سرعة الوصول ودقة الربط: الورق يعرض السجلات للتلف وتضارب المواعيد وضياع المتبقيات، بينما يربط النظام السحابي مثل Dentix ملف المريض ومخطط الأسنان وقائمة الانتظار والحسابات في شاشة واحدة من المتصفح.'
    : 'The core difference between paper charts and cloud dental software is instant access and connected data: paper folders risk misplaced histories, double bookings, and missed balances, while cloud software like Dentix connects patient records, dental charting, waiting queues, and billing in one browser workspace.';

  const compareTable = isAr
    ? {
        caption: 'مقارنة عملية: الدفاتر الورقية وExcel مقابل Dentix السحابي',
        headers: ['العملية اليومية', 'الدفاتر الورقية وملفات Excel', 'برنامج عيادة سحابي (Dentix)'],
        rows: [
          ['استرجاع ملف المريض', 'بحث يدوي في الأرفف مع احتمال فقدان الأوراق', 'بحث فوري بالاسم أو رقم الملف من أي متصفح'],
          ['التنبيهات المرضية والحساسية', 'مكتوبة بخط اليد وقد لا ينتبه لها الطبيب سريعاً', 'تظهر التنبيهات الصحية والحساسية الدوائية فور فتح الملف'],
          ['حجز المواعيد وصالة الانتظار', 'تضارب في الحجوزات وغياب رؤية لحظية لترتيب الدخول', 'حالات حجز حية (محجوز، حضر، داخل الغرفة، انتهى) وقائمة انتظار'],
          ['توثيق حالة كل سن', 'ملاحظات نصية مختصرة يصعب تتبع تطورها عبر الجلسات', 'مخطط أسنان تفاعلي (Odontogram) يوثق الأسطح والعلاج والمقترحات'],
          ['حسابات المريض وسندات القبض', 'حساب يدوي للمتبقي مع احتمالية نسيان تسجيل إجراء', 'يرتبط الإجراء في المخطط مباشرة بكشف حساب المريض وسند القبض'],
          ['طلبات ومستحقات معامل الأسنان', 'دفاتر منفصلة تصعب مطابقتها في نهاية الشهر', 'تسجيل طلبات المعامل وتكاليفها وحساب ديون المعامل في مكان واحد'],
          ['العمل بفريق ثنائي اللغة', 'نماذج ثابتة بلغة واحدة فقط', 'يختار كل مستخدم العربية أو الإنجليزية من حسابه بشكل مستقل'],
        ],
      }
    : {
        caption: 'Side-by-side comparison: Paper & spreadsheets vs Dentix cloud software',
        headers: ['Daily clinic workflow', 'Paper notebooks & spreadsheets', 'Cloud dental software (Dentix)'],
        rows: [
          ['Retrieving patient files', 'Manual shelf lookup with risk of misplaced folders', 'Instant lookup by name or file number from any browser'],
          ['Medical alerts and allergies', 'Handwritten notes that can be overlooked in busy hours', 'Chronic conditions and drug/latex allergies appear when the chart opens'],
          ['Booking and waiting queue', 'Overlapping slots and unclear order for seated patients', 'Live appointment statuses (Scheduled, Arrived, In Chair, Completed) and queue'],
          ['Tooth-by-tooth charting', 'Brief written notes that are hard to follow across visits', 'Interactive dental chart (odontogram) tracking surfaces, existing work, and plans'],
          ['Patient balances and receipts', 'Manual balance math with risk of missed procedure charges', 'Charted procedures update the patient ledger and itemized receipts directly'],
          ['Dental lab reconciliation', 'Separate notebooks that are difficult to match monthly', 'Lab orders (crowns, bridges, prosthetics) and technician dues tracked together'],
          ['Bilingual clinic teams', 'Fixed single-language forms', 'Arabic and English interfaces chosen independently per user account'],
        ],
      };

  const faq = isAr
    ? [
        { question: 'متى يكون الوقت مناسباً لنقل عيادة الأسنان من الورق إلى السحابة؟', answer: 'عندما تبدأ العيادة في مواجهة تأخر البحث عن ملفات المرضى، أو تضارب المواعيد، أو صعوبة تتبع الأرصدة المتبقية وتكاليف معامل الأسنان بين الزيارات.' },
        { question: 'هل يتطلب الانتقال إلى Dentix شراء سيرفر للعيادة؟', answer: 'لا. يعمل Dentix مباشرة عبر متصفح الإنترنت على أجهزة الكمبيوتر والتابلت المتوفرة لديك ويمكن تثبيته كتطبيق (PWA) دون سيرفر محلي.' },
        { question: 'كيف تبدأ العيادة العمل على Dentix دون تعطيل اليوم العادي؟', answer: 'تنشئ حساب العيادة، وتعد قائمة أسعار الإجراءات والخدمات، وتضيف حسابات الأطباء والاستقبال بصلاحياتهم، ثم تبدأ بتسجيل مواعيد وملفات المرضى مباشرة.' },
        { question: 'هل يحل النظام السحابي محل ملفات Excel في حسابات العيادة؟', answer: 'نعم. يجمع Dentix فواتير الإجراءات، سندات القبض، أرصدة المرضى المتبقية، مستحقات المعامل، والمصروفات التشغيلية في تقارير مالية موحدة.' },
        { question: 'ماذا عن خصوصية ملفات المرضى مقارنة بالملفات الورقية؟', answer: 'في Dentix تُحفظ السجلات بعزل بيانات بين العيادات وصلاحيات محددة لكل دور، ويمكن مراجعة التفاصيل في صفحة سياسة الخصوصية.' },
      ]
    : [
        { question: 'When should a dental clinic switch from paper charts to cloud software?', answer: 'When searching for physical folders slows check-in, bookings overlap, or tracking unpaid patient balances and dental laboratory dues across visits becomes error-prone.' },
        { question: 'Does moving to Dentix require buying a clinic server?', answer: 'No. Dentix runs in modern web browsers on existing computers or tablets and can be pinned as a PWA with no local server.' },
        { question: 'How can a clinic transition without disrupting daily appointments?', answer: 'Create the clinic account, set up your procedure price list, add staff accounts with their roles, and start recording patient check-ins and visits directly in the browser.' },
        { question: 'Does cloud dental software replace separate billing spreadsheets?', answer: 'Yes. Dentix brings procedure invoices, payment receipts, remaining patient balances, dental lab dues, and clinic operating expenses into one set of financial summaries.' },
        { question: 'How is patient privacy handled compared to paper cabinets?', answer: 'Dentix safeguards records with strict tenant isolation between clinics and role-based access per staff member. Technical details are available in the Privacy Policy.' },
      ];

  const faqTitle = isAr ? 'الأسئلة الشائعة' : 'Frequently asked questions';

  const contentHtml = `
      <nav class="toc-box" aria-label="${isAr ? 'محتويات المقارنة' : 'Comparison sections'}">
        <span class="toc-label">${isAr ? 'محاور المقارنة:' : 'In this comparison:'}</span>
        <a class="toc-pill" href="#s1">${isAr ? 'الجدول المقارن' : 'Comparison Table'}</a>
        <a class="toc-pill" href="#s2">${isAr ? 'أثر التحول على الفريق' : 'Impact by Role'}</a>
        <a class="toc-pill" href="#s3">${isAr ? 'خطوات الانتقال' : 'Transition Path'}</a>
        <a class="toc-pill" href="#faq">${faqTitle}</a>
      </nav>

      <div class="prose-card">
        ${renderQuickAnswer(lang, quick)}

        <section id="s1" class="prose-section">
          <h2>${isAr ? 'ما الفرق بين الدفاتر الورقية وبرنامج عيادة الأسنان السحابي؟' : 'How do paper charts compare with cloud dental software?'}</h2>
          <p>${isAr
            ? 'المقارنة التالية توضح الفارق العملي في سبع مهام متكررة يومياً داخل عيادة الأسنان:'
            : 'The table below compares paper administration against cloud dental software across seven recurring daily clinic tasks:'}</p>
          ${renderTable(compareTable)}
        </section>

        <section id="s2" class="prose-section">
          <h2>${isAr ? 'كيف يستفيد كل دور في العيادة من التحول الرقمي؟' : 'How does each clinic role benefit from going digital?'}</h2>
          <ul class="prose-list">
            <li><strong>${isAr ? 'الاستقبال:' : 'Reception:'}</strong> ${isAr ? 'يفتح ملف المريض سريعاً، يتابع قائمة الانتظار، ويعرف المبلغ المطلوب تحصيله فور خروج المريض من غرفة الكشف.' : 'Retrieves patient files quickly, manages the waiting queue, and sees exact balances to collect when a patient leaves the operatory.'}</li>
            <li><strong>${isAr ? 'طبيب الأسنان:' : 'Dentists:'}</strong> ${isAr ? 'يرى التنبيهات الطبية وصور الأشعة ومخطط الأسنان التفاعلي ويوثق الإجراءات وجلسات علاج الجذور في نفس الملف.' : 'Views medical alerts, attached X-rays, and the interactive dental chart while documenting procedures and endodontic sessions in one record.'}</li>
            <li><strong>${isAr ? 'إدارة العيادة:' : 'Clinic management:'}</strong> ${isAr ? 'تراجع التحصيلات حسب وسيلة الدفع، والمصروفات التشغيلية، وتكاليف المعامل، وحالات مواعيد اليوم من لوحة التحكم.' : 'Reviews revenue by payment method, operating expenses, dental lab costs, and daily appointment statuses from the dashboard.'}</li>
          </ul>
        </section>

        <section id="s3" class="prose-section">
          <h2>${isAr ? 'كيف تنتقل العيادة من الورق إلى Dentix؟' : 'How do you transition from paper folders to Dentix?'}</h2>
          <p>${isAr
            ? 'يمكن البدء تدريجياً بتسجيل مرضى اليوم الجدد والزيارات القادمة عبر <a href="/ar/dental-clinic-management-software">خطوات التحول الرقمي الأربع</a>، والاطلاع على <a href="/ar/appointments-finance">دليل المواعيد والحسابات</a> لتنظيم الفواتير وقائمة الانتظار.'
            : 'Clinics can start smoothly by onboarding active daily bookings using our <a href="/en/dental-clinic-management-software">four-step clinic modernization guide</a> and reviewing the <a href="/en/appointments-finance">Appointments & Finance guide</a>.'}</p>
        </section>

        ${renderFaqSection(faqTitle, faq)}
      </div>
      ${helpers.renderRelatedGuides(lang, slug)}
      ${helpers.renderCtaBand(lang)}`;

  const headline = isAr ? 'الدفاتر الورقية مقابل برنامج عيادة الأسنان السحابي' : 'Paper Charts vs Cloud Dental Clinic Software';
  const desc = isAr
    ? 'مقارنة عملية بين الدفاتر الورقية وملفات Excel مقابل برنامج إدارة عيادة الأسنان السحابي في ملفات المرضى، التنبيهات الطبية، المواعيد، والحسابات.'
    : 'Compare paper dental charts and spreadsheets against cloud dental clinic software across records, medical alerts, scheduling, charting, and clinic finances.';

  return helpers.renderSubpageLayout({
    lang,
    dir: isAr ? 'rtl' : 'ltr',
    canonicalUrl,
    hreflangAr: `${ORIGIN}/ar/${slug}`,
    hreflangEn: `${ORIGIN}/en/${slug}`,
    hreflangDefault: `${ORIGIN}/ar/${slug}`,
    targetLangUrl: `/${otherLang}/${slug}`,
    targetLangText: isAr ? 'English' : 'العربية',
    targetLangAria: isAr ? 'Switch to English Paper vs Cloud comparison' : 'التبديل إلى مقارنة الورق مقابل السحابة بالعربية',
    targetLangCode: otherLang,
    title: isAr ? 'Dentix — الورق مقابل برنامج العيادة السحابي' : 'Dentix — Paper Charts vs Cloud Dental Software',
    metaDescription: desc,
    activeNav: 'guides',
    kicker: isAr ? 'مقارنة عملية' : 'Practical Comparison',
    heroTitle: headline,
    heroLead: isAr
      ? 'مقارنة واضحة بين الإدارة الورقية التقليدية وبين النظام السحابي لعيادات الأسنان في المواعيد ومخطط الأسنان والحسابات والمعامل.'
      : 'A clear comparison between paper notebooks and spreadsheets versus cloud dental practice management across charting, queues, billing, and labs.',
    structuredData: baseArticleGraph({ canonicalUrl, headline, description: desc, lang }),
    breadcrumbName: isAr ? 'الورق مقابل السحابة' : 'Paper vs Cloud',
    datePublished: GEO_EXPANSION_DATE,
    dateModified: GEO_EXPANSION_DATE,
    extraStructuredNodes: [buildFaqNode({ id: `${canonicalUrl}#faq`, lang, items: faq })],
    contentHtml,
  });
}

function buildOdontogramGuide(lang, helpers) {
  const isAr = lang === 'ar';
  const slug = 'dental-odontogram-guide';
  const canonicalUrl = `${ORIGIN}/${lang}/${slug}`;
  const otherLang = isAr ? 'en' : 'ar';

  const quick = isAr
    ? 'مخطط الأسنان السريري (Odontogram) هو خريطة مرئية لكل سن في فم المريض يستخدمها طبيب الأسنان لتسجيل الحالات القائمة والعلاجات المقترحة على مستوى كل سطح من أسطح السن الخمسة، ومتابعة خطة العلاج عبر الزيارات.'
    : 'A dental odontogram is a visual tooth-by-tooth chart used by dentists to record pre-existing conditions and proposed treatments across individual tooth surfaces, keeping clinical history and phased treatment plans clear across visits.';

  const surfaceTable = isAr
    ? {
        caption: 'ما الذي يوثقه الطبيب على مخطط الأسنان في Dentix؟',
        headers: ['العنصر السريري', 'ما يُسجل في المخطط'],
        rows: [
          ['أسطح السن الخمسة', 'توثيق الحالة على كل سطح: Mesial، Distal، Occlusal، Buccal، وLingual'],
          ['الحالات القائمة', 'تمييز الحشوات السابقة، التيجان، الزراعات، والأسنان المفقودة'],
          ['خطة العلاج المقترحة', 'إدراج الإجراءات المستقبلية وتنظيمها على مراحل حسب الأولوية'],
          ['البالغون والأطفال', 'مخطط يغطي تشريح أسنان البالغين والأسنان اللبنية للأطفال'],
          ['جلسات علاج الجذور (Endodontics)', 'توثيق أطوال القنوات، مقاسات المبارد (MAF)، ونسبة الاستدقاق (Taper)'],
          ['الربط بالحساب المالي', 'كل إجراء مجدول أو مكتمل في المخطط يحدّث رصيد المريض تلقائياً'],
        ],
      }
    : {
        caption: 'What clinicians document on the Dentix odontogram',
        headers: ['Clinical element', 'What is recorded on the chart'],
        rows: [
          ['Five tooth surfaces', 'Surface-level notes for Mesial, Distal, Occlusal, Buccal, and Lingual'],
          ['Pre-existing conditions', 'Existing restorations, crowns, implants, and missing teeth separated from new work'],
          ['Phased treatment plans', 'Proposed procedures structured to match clinical urgency and patient budget'],
          ['Adult and pediatric anatomy', 'Visual dentition coverage for both adult permanent teeth and pediatric primary teeth'],
          ['Endodontic sessions', 'Canal working lengths, MAF file sizes, and taper measurements per canal'],
          ['Direct billing link', 'Scheduled or completed procedures update the patient financial ledger directly'],
        ],
      };

  const whoNote = isAr
    ? { lead: 'وفقاً لمنظمة الصحة العالمية، تصيب أمراض الفم والأسنان نحو 3.7 مليار شخص حول العالم، مما يجعل التوثيق السريري المنظم أساسياً عبر الزيارات المتكررة.', href: WHO_URL, label: 'منظمة الصحة العالمية، صحيفة وقائع صحة الفم (17 مارس 2025)' }
    : { lead: 'According to the World Health Organization, oral diseases affect nearly 3.7 billion people worldwide, making structured tooth-by-tooth documentation essential across recurring visits.', href: WHO_URL, label: 'WHO, Oral health fact sheet (17 March 2025)' };

  const adaNote = isAr
    ? { lead: 'يولد الأطفال بـ 20 سناً لبنية (أولية) مكتملة التكوين في الفكين، لذلك يحتاج مخطط الأسنان إلى دعم أسنان الأطفال والبالغين معاً.', href: ADA_URL, label: 'الجمعية الأمريكية لطب الأسنان (ADA)، MouthHealthy.org: أسنان الأطفال' }
    : { lead: 'Children are born with all 20 primary (baby) teeth already formed in their jaws, which is why clinical charting needs both pediatric and adult dentition layouts.', href: ADA_URL, label: 'American Dental Association, MouthHealthy.org: Baby teeth' };

  const faq = isAr
    ? [
        { question: 'ما هو مخطط الأسنان (Odontogram)؟', answer: 'هو مخطط مرئي لأسنان المريض يتيح لطبيب الأسنان توثيق الحالة التشخيصية والإجراءات القائمة والمقترحة على مستوى كل سن وأسطحه.' },
        { question: 'ما أسطح السن التي يدعمها مخطط الأسنان في Dentix؟', answer: 'يدعم مخطط Dentix تسجيل الحالات على الأسطح الخمسة للسن: Mesial وDistal وOcclusal وBuccal وLingual.' },
        { question: 'هل يدعم مخطط Dentix أسنان الأطفال إلى جانب البالغين؟', answer: 'نعم. يغطي مخطط الأسنان السريري في Dentix تشريح أسنان البالغين والأطفال.' },
        { question: 'هل يمكن توثيق قياسات علاج الجذور داخل مخطط الأسنان؟', answer: 'نعم. يتيح Dentix توثيق جلسات علاج الجذور (Endodontics) بما يشمل أطوال القنوات ومقاسات المبارد (MAF) ونسبة الاستدقاق (Taper) لكل قناة.' },
        { question: 'كيف يرتبط مخطط الأسنان بحساب المريض المالي؟', answer: 'كل إجراء سريري يتم جدولته أو إكماله في مخطط الأسنان يحدّث كشف حساب المريض المالي والرصيد المتبقي مباشرة لتسهيل التحصيل عند الاستقبال.' },
      ]
    : [
        { question: 'What is a dental odontogram?', answer: 'A dental odontogram is a visual chart of a patient’s teeth that lets dentists document existing conditions and proposed treatments per tooth and surface.' },
        { question: 'Which tooth surfaces can be recorded in Dentix?', answer: 'Dentix supports surface-level charting across Mesial, Distal, Occlusal, Buccal, and Lingual surfaces.' },
        { question: 'Does the Dentix odontogram support pediatric patients?', answer: 'Yes. The interactive clinical dental chart in Dentix covers both adult and pediatric dental anatomy.' },
        { question: 'Can dentists record root canal measurements in Dentix?', answer: 'Yes. Clinicians can document endodontic care sessions including working lengths, MAF file sizes, and taper measurements per canal.' },
        { question: 'How does dental charting connect to patient billing?', answer: 'Every clinical procedure scheduled or completed in the dental chart directly updates the patient financial ledger and remaining balance for reception.' },
      ];

  const faqTitle = isAr ? 'الأسئلة الشائعة' : 'Frequently asked questions';

  const contentHtml = `
      <nav class="toc-box" aria-label="${isAr ? 'محتويات الدليل' : 'Guide sections'}">
        <span class="toc-label">${isAr ? 'محاور الدليل:' : 'In this guide:'}</span>
        <a class="toc-pill" href="#s1">${isAr ? 'تعريف المخطط' : 'Definition & Surfaces'}</a>
        <a class="toc-pill" href="#s2">${isAr ? 'شاشة المخطط في Dentix' : 'Odontogram in Dentix'}</a>
        <a class="toc-pill" href="#s3">${isAr ? 'الربط بالملف والحساب' : 'Records & Billing Link'}</a>
        <a class="toc-pill" href="#faq">${faqTitle}</a>
      </nav>

      <div class="prose-card">
        ${renderQuickAnswer(lang, quick)}

        <section id="s1" class="prose-section">
          <h2>${isAr ? 'ما هو مخطط الأسنان (Odontogram) وماذا يوثق الطبيب فيه؟' : 'What is an odontogram and what does it document?'}</h2>
          <p>${isAr
            ? 'بدلاً من الاعتماد على نصوص متفرقة، يمنح مخطط الأسنان الإلكتروني الطبيب صورة موحدة لحالة الفم بالكامل في ثوانٍ قبل بدء الجلسة:'
            : 'Instead of scanning scattered text notes, a digital odontogram gives the dentist a single visual overview of every tooth before starting a session:'}</p>
          ${renderTable(surfaceTable)}
          ${renderSourceNote(lang, whoNote)}
        </section>

        <section id="s2" class="prose-section">
          <h2>${isAr ? 'كيف يظهر مخطط الأسنان السريري داخل Dentix؟' : 'How does the clinical dental chart look inside Dentix?'}</h2>
          <p>${isAr
            ? 'يعرض مخطط Dentix الأسنان بوضوح للبالغين والأطفال مع تمييز الحالات القائمة عن خطط العلاج الجديدة، وإمكانية الانتقال المباشر لتوثيق الإجراء أو جلسة علاج الجذور.'
            : 'Dentix displays adult and pediatric dentition clearly, distinguishing pre-existing work from proposed treatments while connecting straight to procedure and endodontic notes.'}</p>
          ${helpers.renderGuideFigure({
            src: isAr ? '/marketing/screens/chart-ar.webp' : '/marketing/screens/chart-en.webp',
            width: 1440,
            height: 1000,
            alt: isAr ? 'مخطط الأسنان السريري التفاعلي في برنامج Dentix' : 'Interactive clinical dental chart (odontogram) in Dentix',
            caption: isAr
              ? 'مخطط الأسنان السريري في Dentix — توثيق التشخيص والأسطح وخطط العلاج (بيانات توضيحية افتراضية).'
              : 'Dentix Odontogram — Visual surface-level charting and treatment planning (fictional demonstration data).',
          })}
          ${renderSourceNote(lang, adaNote)}
        </section>

        <section id="s3" class="prose-section">
          <h2>${isAr ? 'كيف يتكامل المخطط مع ملف المريض والمالية؟' : 'How does the chart integrate with records and billing?'}</h2>
          <p>${isAr
            ? 'يرتبط مخطط الأسنان مباشرة بالسجل الطبي والتنبيهات الدوائية وصور الأشعة في <a href="/ar/dental-patient-records">دليل ملفات المرضى</a>، وبكشف حساب المريض وسندات القبض في <a href="/ar/appointments-finance">دليل المواعيد والحسابات</a>.'
            : 'The odontogram connects directly to medical alerts and attached X-rays in the <a href="/en/dental-patient-records">Dental Patient Records guide</a>, and updates the ledger covered in our <a href="/en/appointments-finance">Appointments & Finance guide</a>.'}</p>
        </section>

        ${renderFaqSection(faqTitle, faq)}
      </div>
      ${helpers.renderRelatedGuides(lang, slug)}
      ${helpers.renderCtaBand(lang)}`;

  const headline = isAr ? 'ما هو مخطط الأسنان (Odontogram) وكيف يُستخدم؟' : 'What Is a Dental Odontogram and How Is It Used?';
  const desc = isAr
    ? 'تعرف على مخطط الأسنان السريري (Odontogram) وكيف يوثق الطبيب أسطح الأسنان وحالات البالغين والأطفال وجلسات علاج الجذور وربطها بحساب المريض في Dentix.'
    : 'Learn what a dental odontogram is, how tooth surfaces and adult or pediatric charts are documented, and how Dentix links charting to patient billing.';

  return helpers.renderSubpageLayout({
    lang,
    dir: isAr ? 'rtl' : 'ltr',
    canonicalUrl,
    hreflangAr: `${ORIGIN}/ar/${slug}`,
    hreflangEn: `${ORIGIN}/en/${slug}`,
    hreflangDefault: `${ORIGIN}/ar/${slug}`,
    targetLangUrl: `/${otherLang}/${slug}`,
    targetLangText: isAr ? 'English' : 'العربية',
    targetLangAria: isAr ? 'Switch to English Dental Odontogram guide' : 'التبديل إلى دليل مخطط الأسنان بالعربية',
    targetLangCode: otherLang,
    title: isAr ? 'Dentix — ما هو مخطط الأسنان (Odontogram)؟' : 'Dentix — What Is a Dental Odontogram?',
    metaDescription: desc,
    activeNav: 'guides',
    kicker: isAr ? 'دليل سريري' : 'Clinical Guide',
    heroTitle: headline,
    heroLead: isAr
      ? 'شرح واضح لمخطط الأسنان السريري التفاعلي: أسطح السن الخمسة، أسنان البالغين والأطفال، قياسات علاج الجذور، والربط المباشر بحساب المريض.'
      : 'A clear guide to interactive clinical dental charting: the five tooth surfaces, adult and pediatric teeth, endodontic measurements, and direct billing.',
    structuredData: baseArticleGraph({ canonicalUrl, headline, description: desc, lang }),
    breadcrumbName: isAr ? 'مخطط الأسنان (Odontogram)' : 'Dental Odontogram',
    datePublished: GEO_EXPANSION_DATE,
    dateModified: GEO_EXPANSION_DATE,
    extraStructuredNodes: [buildFaqNode({ id: `${canonicalUrl}#faq`, lang, items: faq })],
    contentHtml,
  });
}

function buildFaqHub(lang, helpers) {
  const isAr = lang === 'ar';
  const slug = 'faq';
  const canonicalUrl = `${ORIGIN}/${lang}/${slug}`;
  const otherLang = isAr ? 'en' : 'ar';

  const quick = isAr
    ? 'Dentix هو نظام سحابي لإدارة عيادات الأسنان بواجهة عربية وإنجليزية يعمل من المتصفح (ويمكن تثبيته كـ PWA) دون سيرفر محلي، ويجمع ملفات المرضى ومخطط الأسنان وجدول المواعيد والحسابات وتكاليف المعامل في مكان واحد.'
    : 'Dentix is cloud-based dental clinic management software with an Arabic and English interface that runs in the browser (installable as a PWA) with no local server, uniting patient records, dental charting, scheduling, billing, and lab tracking.';

  const groups = isAr
    ? [
        {
          id: 'platform',
          title: 'عن المنصة وطريقة التشغيل',
          items: [
            { question: 'ما هو برنامج Dentix؟', answer: 'Dentix نظام سحابي لإدارة عيادات الأسنان يساعد الأطباء والاستقبال والإدارة على تنظيم ملفات المرضى والمواعيد ومخطط الأسنان وحسابات العيادة من متصفح الإنترنت.' },
            { question: 'هل Dentix هو نفسه برنامج Dentrix؟', answer: 'لا. Dentix منتج مستقل تماماً وغير تابع لـ Dentrix (Henry Schein One).' },
            { question: 'هل أحتاج إلى سيرفر محلي أو تثبيت برنامج على كل جهاز؟', answer: 'لا. يعمل Dentix من متصفح الويب على أي كمبيوتر أو تابلت، ويمكن تثبيته كأيقونة تطبيق (PWA) في ثوانٍ دون سيرفر داخل العيادة.' },
            { question: 'هل يدعم Dentix العربية والإنجليزية في نفس العيادة؟', answer: 'نعم. يدعم Dentix العربية (RTL) والإنجليزية (LTR)، ويختار كل عضو في الفريق لغة واجهته داخل حسابه دون التأثير على الآخرين.' },
          ],
        },
        {
          id: 'clinical',
          title: 'ملفات المرضى ومخطط الأسنان',
          items: [
            { question: 'ما الذي يتضمنه ملف المريض الإلكتروني في Dentix؟', answer: 'يتضمن البيانات الشخصية، التنبيهات الصحية والأمراض المزمنة والحساسية الدوائية، تسلسل ملاحظات الزيارات، صور الأشعة المرفقة، مخطط الأسنان، وكشف الحساب المالي.' },
            { question: 'هل يغطي مخطط الأسنان (Odontogram) البالغين والأطفال وعلاج الجذور؟', answer: 'نعم. يدعم المخطط أسنان البالغين والأطفال على مستوى أسطح السن الخمسة، مع توثيق جلسات علاج الجذور بما يشمل أطوال القنوات ومقاسات المبارد ونسبة الاستدقاق.' },
            { question: 'هل لقطات الشاشة المعروضة على الموقع من البرنامج الفعلي؟', answer: 'نعم. جميع اللقطات مأخوذة من داخل Dentix باستخدام أسماء وأرقام تجريبية افتراضية بالكامل دون أي بيانات مرضى حقيقيين.' },
          ],
        },
        {
          id: 'operations',
          title: 'المواعيد والحسابات والمعامل',
          items: [
            { question: 'كيف ينظم Dentix المواعيد وقائمة الانتظار؟', answer: 'يتتبع جدول المواعيد حالات الحجز لحظياً (محجوز، تم التأكيد، حضر إلى الاستقبال، داخل غرفة العلاج، انتهت الزيارة، ملغي) مع قائمة انتظار سريعة وقائمة متابعة للجلسات القادمة.' },
            { question: 'هل يتتبع Dentix الفواتير وتكاليف المعامل ومصروفات العيادة؟', answer: 'نعم. يوفر Dentix فواتير إجراءات وسندات قبض (نقدي، بطاقة، تحويل بنكي)، وأرصدة المرضى المتبقية، وطلبات ومستحقات معامل الأسنان، وتسجيل المصروفات التشغيلية اليومية.' },
            { question: 'ما الأدوار التي يمكن تخصيصها لفريق العيادة؟', answer: 'يمكن إنشاء حسابات للموظفين بصلاحيات محددة حسب الدور مثل طبيب واستقبال وإدارة بحيث يرى كل دور ما يحتاجه فقط.' },
          ],
        },
        {
          id: 'subscriptions',
          title: 'الاشتراك والخصوصية والدعم',
          items: [
            { question: 'كيف أعرف تفاصيل الاشتراك والباقة المناسبة لعيادتي؟', answer: 'لا تُنشر الأسعار على الموقع؛ تواصل مع فريق Dentix عبر واتساب +201010285288 أو البريد support@dentixs.app لمعرفة الباقة المتاحة والتكلفة ومدة الاشتراك قبل التفعيل.' },
            { question: 'كيف يحافظ Dentix على سرية وعزل بيانات العيادة؟', answer: 'تخضع السجلات الطبية لعزل بيانات بين العيادات وتشفير حديث، ويمكن مراجعة تفاصيل حماية البيانات في صفحة سياسة الخصوصية.' },
          ],
        },
      ]
    : [
        {
          id: 'platform',
          title: 'Platform & Access',
          items: [
            { question: 'What is Dentix?', answer: 'Dentix is cloud-based dental clinic management software that helps dentists, receptionists, and clinic managers organize patient records, appointments, dental charting, and clinic finances from a web browser.' },
            { question: 'Is Dentix the same as Dentrix?', answer: 'No. Dentix is an independent product and is not affiliated with Dentrix (Henry Schein One).' },
            { question: 'Do I need a local server or desktop installation?', answer: 'No. Dentix runs directly in modern web browsers on computers and tablets and can be installed as a PWA in seconds with no on-premise server.' },
            { question: 'Can reception use Arabic while dentists use English?', answer: 'Yes. Dentix supports full Arabic (RTL) and English (LTR) interfaces, and each team member selects their preferred language inside their own account.' },
          ],
        },
        {
          id: 'clinical',
          title: 'Patient Records & Dental Charting',
          items: [
            { question: 'What does an electronic patient record in Dentix include?', answer: 'It holds personal details, chronic medical flags and drug or latex allergies, chronological visit notes, attached X-rays (periapical, panoramic, bitewing), the dental chart, and the payment ledger.' },
            { question: 'Does the odontogram support pediatric teeth and root canals?', answer: 'Yes. The visual odontogram covers adult and pediatric dental anatomy across five tooth surfaces and documents endodontic sessions including working lengths, MAF file sizes, and taper measurements.' },
            { question: 'Are the screenshots on this website from the real Dentix app?', answer: 'Yes. They are captured directly from inside Dentix using fictional demonstration names and numbers, with zero real patient records.' },
          ],
        },
        {
          id: 'operations',
          title: 'Appointments, Finances & Lab Orders',
          items: [
            { question: 'How does Dentix organize appointments and waiting queues?', answer: 'The schedule tracks live statuses (Scheduled, Confirmed, Arrived/Waiting, In Chair, Completed, Cancelled) alongside a front-desk waiting queue and multi-visit follow-up lists.' },
            { question: 'Does Dentix track invoices, dental lab orders, and clinic expenses?', answer: 'Yes. Dentix handles itemized procedure receipts (cash, card, bank transfer), outstanding patient balances, dental lab orders and technician dues, and daily clinic operating expenses.' },
            { question: 'Which staff roles can I configure in Dentix?', answer: 'Clinics can add staff accounts with scoped roles such as Doctor, Reception, and Admin so each team member sees only what their role requires.' },
          ],
        },
        {
          id: 'subscriptions',
          title: 'Subscriptions, Privacy & Support',
          items: [
            { question: 'How do Dentix subscription plans and pricing work?', answer: 'Prices are not published on this website. Message the Dentix team on WhatsApp +201010285288 or email support@dentixs.app to confirm available options, cost, and duration before activation.' },
            { question: 'How is each clinic’s patient data protected?', answer: 'All clinical records are safeguarded with strict tenant isolation between clinics and modern encryption. Details are published in the Privacy Policy.' },
          ],
        },
      ];

  const allFaqItems = groups.flatMap((g) => g.items);

  const contentHtml = `
      <nav class="toc-box" aria-label="${isAr ? 'أقسام الأسئلة' : 'FAQ categories'}">
        <span class="toc-label">${isAr ? 'الأقسام:' : 'Categories:'}</span>
        ${groups.map((g) => `<a class="toc-pill" href="#${g.id}">${g.title}</a>`).join('\n        ')}
      </nav>

      <div class="prose-card">
        ${renderQuickAnswer(lang, quick)}
        ${groups
          .map(
            (g) => `
        <section id="${g.id}" class="prose-section">
          <h2>${g.title}</h2>
${g.items.map(({ question, answer }) => `          <h3>${question}</h3>\n          <p>${answer}</p>`).join('\n')}
        </section>`,
          )
          .join('\n')}
      </div>
      ${helpers.renderRelatedGuides(lang, slug)}
      ${helpers.renderCtaBand(lang)}`;

  const desc = isAr
    ? 'إجابات مباشرة عن برنامج Dentix لإدارة عيادات الأسنان: العمل من المتصفح وPWA، الواجهة العربية والإنجليزية، مخطط الأسنان، المواعيد، الحسابات، والاشتراك.'
    : 'Direct answers about Dentix cloud dental clinic software: browser access, Arabic/English interface, odontogram charting, queues, billing, and subscriptions.';

  return helpers.renderSubpageLayout({
    lang,
    dir: isAr ? 'rtl' : 'ltr',
    canonicalUrl,
    hreflangAr: `${ORIGIN}/ar/${slug}`,
    hreflangEn: `${ORIGIN}/en/${slug}`,
    hreflangDefault: `${ORIGIN}/ar/${slug}`,
    targetLangUrl: `/${otherLang}/${slug}`,
    targetLangText: isAr ? 'English' : 'العربية',
    targetLangAria: isAr ? 'Switch to English FAQ' : 'التبديل إلى الأسئلة الشائعة بالعربية',
    targetLangCode: otherLang,
    title: isAr ? 'Dentix — الأسئلة الشائعة عن برنامج العيادات' : 'Dentix — Frequently Asked Questions (FAQ)',
    metaDescription: desc,
    activeNav: 'guides',
    kicker: isAr ? 'مركز الإجابات' : 'Answers Hub',
    heroTitle: isAr ? 'الأسئلة الشائعة عن Dentix' : 'Dentix Frequently Asked Questions',
    heroLead: isAr
      ? 'إجابات مباشرة ومختصرة عن تشغيل Dentix في عيادة الأسنان، واللغات، ومخطط الأسنان، والمواعيد، والحسابات، والاشتراكات.'
      : 'Direct, factual answers about running Dentix in a dental clinic — covering browser access, languages, odontogram charting, scheduling, finances, and plans.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': ORGANIZATION_ID,
          name: 'Dentix',
          url: ORIGIN,
          logo: `${ORIGIN}/logo.webp`,
        },
        {
          '@type': 'WebPage',
          '@id': `${canonicalUrl}#webpage`,
          url: canonicalUrl,
          name: isAr ? 'الأسئلة الشائعة عن Dentix' : 'Dentix Frequently Asked Questions',
          description: desc,
          inLanguage: lang,
          speakable: buildSpeakable(),
          isPartOf: {
            '@type': 'WebSite',
            '@id': WEBSITE_ID,
            url: ORIGIN,
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: isAr ? 'الأسئلة الشائعة' : 'FAQ',
    extraStructuredNodes: [buildFaqNode({ id: `${canonicalUrl}#faq`, lang, items: allFaqItems })],
    contentHtml,
  });
}

export function buildGeoStandalonePages(helpers) {
  return [
    { path: 'ar/how-to-choose-dental-clinic-software/index.html', html: buildChooseGuide('ar', helpers) },
    { path: 'en/how-to-choose-dental-clinic-software/index.html', html: buildChooseGuide('en', helpers) },
    { path: 'ar/paper-vs-cloud-dental-software/index.html', html: buildPaperVsCloudGuide('ar', helpers) },
    { path: 'en/paper-vs-cloud-dental-software/index.html', html: buildPaperVsCloudGuide('en', helpers) },
    { path: 'ar/dental-odontogram-guide/index.html', html: buildOdontogramGuide('ar', helpers) },
    { path: 'en/dental-odontogram-guide/index.html', html: buildOdontogramGuide('en', helpers) },
    { path: 'ar/faq/index.html', html: buildFaqHub('ar', helpers) },
    { path: 'en/faq/index.html', html: buildFaqHub('en', helpers) },
  ];
}
