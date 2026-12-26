/**
 * guide-content.mjs
 * Answer-first content blocks (quick answer, fact tables, FAQ) for the public
 * guide pages, in Arabic and English.
 *
 * Content rules (see docs / GEO report):
 * - Every statement restates a capability already published on the page or
 *   verified in docs/product/CURRENT_STATE.md. No invented features, numbers,
 *   reviews, prices, trials, authors or certifications.
 * - External statistics carry a named source and link, and were checked at the
 *   source before inclusion (WHO oral health fact sheet, ADA MouthHealthy).
 * - FAQ answers are plain text so the FAQPage JSON-LD mirrors the visible text
 *   exactly (enforced by verify-marketing-artifacts.mjs).
 */
import { buildFaqNode } from './seo-shared.mjs';

const esc = (value) =>
  String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');

const WHO_URL = 'https://www.who.int/news-room/fact-sheets/detail/oral-health';
const ADA_URL = 'https://www.mouthhealthy.org/all-topics-a-z/baby-teeth';

// Same monthly prices, active logins and daily AI requests as the home cards.
export const planRows = {
  ar: [['الأساسية', '200', '2', '2'], ['الاحترافية', '400', '5', '10'], ['الأعمال', '1000', '15', '30']],
  en: [['Essential', '200', '2', '2'], ['Professional', '400', '5', '10'], ['Business', '1000', '15', '30']],
};

export const pricingAnswer = {
  ar: planRows.ar.map(([name, cost]) => `${name} ${cost} ج.م`).join('، ') + ' شهريًا. جرّب الباقة الاحترافية مجانًا لمدة 14 يومًا بدون بطاقة بنكية.',
  en: planRows.en.map(([name, cost]) => `${name} EGP ${cost}`).join(', ') + ' per month. Try Professional free for 14 days. No card required.',
};

export function renderQuickAnswer(lang, text) {
  const label = lang === 'ar' ? 'الإجابة المختصرة' : 'Quick answer';
  return `<div class="quick-answer">
          <p class="quick-answer-label">${label}</p>
          <p>${esc(text)}</p>
        </div>`;
}

export function renderTable({ caption, headers, rows }) {
  const head = headers.map((h) => `<th scope="col">${esc(h)}</th>`).join('');
  const body = rows
    .map(([first, ...rest]) => `<tr><th scope="row">${esc(first)}</th>${rest.map((cell) => `<td>${esc(cell)}</td>`).join('')}</tr>`)
    .join('\n              ');
  return `<div class="table-scroll" role="region" aria-label="${esc(caption)}" tabindex="0">
            <table class="facts-table">
              <caption>${esc(caption)}</caption>
              <thead><tr>${head}</tr></thead>
              <tbody>
              ${body}
              </tbody>
            </table>
          </div>`;
}

export function renderSourceNote(lang, { lead, href, label }) {
  const sourceWord = lang === 'ar' ? 'المصدر' : 'Source';
  return `<p class="source-note">${esc(lead)} ${sourceWord}: <a href="${href}" rel="noopener">${esc(label)}</a>.</p>`;
}

function renderFaqBody(title, items) {
  return `<h2>${esc(title)}</h2>
${items.map(({ question, answer }) => `          <h3>${esc(question)}</h3>\n          <p>${esc(answer)}</p>`).join('\n')}`;
}

export function renderFaqSection(title, items) {
  return `<section id="faq" class="prose-section">
          ${renderFaqBody(title, items)}
        </section>`;
}

export function renderFaqCard(title, items) {
  return `<div class="prose-card">
        <section id="faq" class="prose-section">
          ${renderFaqBody(title, items)}
        </section>
      </div>`;
}

const FAQ_TITLE = { en: 'Frequently asked questions', ar: 'الأسئلة الشائعة' };

const CONTENT = {
  clinic: {
    en: {
      quick:
        "Dental clinic management software keeps a clinic's patient records, appointment schedule, dental charts and finances in one place. Dentix is cloud-based: it runs in a web browser on a computer or tablet, so a clinic needs no local server.",
      compareTable: {
        caption: 'Paper notebooks versus Dentix',
        headers: ['Clinic task', 'Paper and spreadsheets', 'Dentix'],
        rows: [
          ["Finding a patient's history", 'Searching for a physical folder; allergy notes can be missed', 'Medical alerts and allergy flags appear when the chart opens'],
          ['Booking and the waiting room', 'Overlapping bookings and unclear arrival order', 'Live appointment statuses and a front-desk waiting queue'],
          ['Documenting treatment', "No visual record of each tooth's condition", 'A dental chart that records conditions per tooth surface'],
          ['Collecting payments', 'Unpaid balances are hard to track', 'A ledger with itemized receipts and remaining balances'],
          ['Dental lab costs', 'Hard to reconcile with the laboratory', 'Lab orders and technician dues tracked in one place'],
        ],
      },
      glanceTitle: "What are Dentix's key facts?",
      glanceTable: {
        caption: 'Dentix at a glance',
        headers: ['Feature', 'Detail'],
        rows: [
          ['Interface languages', 'Arabic and English; each user chooses their own'],
          ['Access', 'Web browser on a computer or tablet, installable as an app (PWA); no local server'],
          ['Staff roles named in setup', 'Doctor, Reception, Admin'],
          ['Appointment statuses', 'Scheduled, Confirmed, Arrived/Waiting, In Chair, Completed, Cancelled'],
          ['Payment methods in reports', 'Cash, card, bank transfer'],
          ['Setup steps', '4 (account, price list, staff, daily use)'],
        ],
      },
      faq: [
        { question: 'What is dental clinic management software?', answer: "It is a system that keeps a dental clinic's patient records, appointments, dental charts and finances in one place, replacing paper folders and scattered spreadsheets." },
        { question: 'Does Dentix need a local server or installation?', answer: 'No. Dentix runs in a web browser on any computer or tablet, so no on-premise server or complicated IT hardware is needed. You can also pin it like an app (PWA).' },
        { question: 'Can reception use Arabic while the dentist uses English?', answer: 'Yes. Each staff member chooses their own interface language without affecting anyone else on the team.' },
        { question: 'Which roles can I set up for clinic staff?', answer: 'When you add staff accounts you assign each person a role such as Doctor, Reception or Admin, so every role sees what it needs.' },
        { question: 'How do I start using Dentix?', answer: 'Create your clinic account on the registration page, set up your service price list and procedure catalog, add staff accounts with roles, then manage patient check-ins and appointments from any browser. For subscription details, contact the Dentix team.' },
      ],
    },
    ar: {
      quick:
        'برنامج إدارة عيادة الأسنان هو نظام يجمع ملفات المرضى وجدول المواعيد ومخطط الأسنان وحسابات العيادة في مكان واحد. Dentix نظام سحابي يعمل من متصفح الإنترنت على الكمبيوتر أو التابلت، فلا تحتاج العيادة إلى سيرفر محلي.',
      compareTable: {
        caption: 'الدفاتر الورقية مقابل Dentix',
        headers: ['مهمة العيادة', 'الورق وملفات Excel', 'Dentix'],
        rows: [
          ['العثور على تاريخ المريض', 'البحث عن ملف ورقي، وقد تُنسى التحسسات الدوائية', 'تظهر التنبيهات الصحية والحساسية فور فتح الملف'],
          ['الحجز وصالة الانتظار', 'تضارب في المواعيد وعدم وضوح ترتيب الدخول', 'حالات حجز حية وقائمة انتظار عند الاستقبال'],
          ['توثيق العلاج', 'لا يوجد مخطط مرئي لحالة كل سن', 'مخطط أسنان يسجل الحالة على مستوى سطح السن'],
          ['تحصيل المدفوعات', 'صعوبة تتبع الديون غير المحصلة', 'كشف حساب بسندات قبض مفصلة والمتبقي على المريض'],
          ['تكاليف المعامل', 'صعوبة المطابقة مع المعمل', 'طلبات المعامل ومستحقات الفنيين في مكان واحد'],
        ],
      },
      glanceTitle: 'ما أهم حقائق Dentix؟',
      glanceTable: {
        caption: 'Dentix في سطور',
        headers: ['العنصر', 'التفاصيل'],
        rows: [
          ['لغات الواجهة', 'العربية والإنجليزية، ويختار كل مستخدم لغته'],
          ['طريقة الاستخدام', 'من متصفح الإنترنت على الكمبيوتر أو التابلت، ويمكن تثبيته كتطبيق (PWA) دون سيرفر محلي'],
          ['الأدوار المذكورة عند الإعداد', 'طبيب، استقبال، إدارة'],
          ['حالات الحجز', 'محجوز، تم التأكيد، حضر إلى الاستقبال، داخل غرفة العلاج، انتهت الزيارة، ملغي'],
          ['وسائل الدفع في التقارير', 'نقدي، بطاقة، تحويل بنكي'],
          ['خطوات البدء', '4 خطوات (الحساب، قائمة الأسعار، الموظفون، الاستخدام اليومي)'],
        ],
      },
      faq: [
        { question: 'ما هو برنامج إدارة عيادة الأسنان؟', answer: 'هو نظام يجمع ملفات المرضى والمواعيد ومخطط الأسنان وحسابات العيادة في مكان واحد بدلاً من الملفات الورقية وجداول Excel المتفرقة.' },
        { question: 'هل يحتاج Dentix إلى سيرفر محلي أو تثبيت؟', answer: 'لا. يعمل Dentix من متصفح الإنترنت على أي كمبيوتر أو تابلت دون سيرفر داخل العيادة أو أجهزة معقدة، ويمكن تثبيته كتطبيق (PWA).' },
        { question: 'هل يمكن للاستقبال استخدام العربية والطبيب الإنجليزية؟', answer: 'نعم. يختار كل مستخدم لغة واجهته من حسابه دون التأثير على بقية الفريق.' },
        { question: 'ما الأدوار التي يمكن إعدادها لموظفي العيادة؟', answer: 'عند إضافة الموظفين تحدد دور كل مستخدم مثل طبيب أو استقبال أو إدارة، فيرى كل دور ما يحتاجه.' },
        { question: 'كيف أبدأ استخدام Dentix؟', answer: 'أنشئ حساب عيادتك من صفحة التسجيل، ثم أعد قائمة أسعار الخدمات والإجراءات، وأضف الموظفين وحدد أدوارهم، وابدأ تسجيل المرضى والمواعيد من أي متصفح. لتفاصيل الاشتراك تواصل مع فريق Dentix.' },
      ],
    },
  },

  records: {
    en: {
      quick:
        "A dental patient record is a clinic's file for one patient: personal details, medical alerts and allergies, visit notes, attached X-rays, the dental chart and the payment ledger. Dentix keeps all of these in one electronic file that opens from patient search.",
      fileTable: {
        caption: 'What a Dentix patient file holds',
        headers: ['Part of the file', 'What it contains'],
        rows: [
          ['Medical alerts', 'Chronic conditions (cardiovascular issues, diabetes, hypertension) and drug or latex allergies'],
          ['Visit notes', 'Procedures, practitioner notes and visit timestamps'],
          ['Documents', 'Attached periapical, panoramic and bitewing X-rays'],
          ['Dental chart', 'Adult and pediatric teeth, with conditions recorded per surface'],
          ['Treatment plan', 'Phased plans matched to patient urgency and finances'],
          ['Ledger', 'Plan totals, discounts, payments and remaining balance'],
        ],
      },
      whoNote: {
        lead: 'Oral disease is widespread: the World Health Organization estimates that oral diseases affect nearly 3.7 billion people worldwide.',
        href: WHO_URL,
        label: 'WHO, Oral health fact sheet (17 March 2025)',
      },
      adaNote: {
        lead: 'Children have 20 primary (baby) teeth, all already formed in the jaw at birth, so a dental chart needs to cover children as well as adults.',
        href: ADA_URL,
        label: 'American Dental Association, MouthHealthy.org: Baby teeth',
      },
      faq: [
        { question: 'What is an odontogram?', answer: 'An odontogram is a visual dental chart showing every tooth. In Dentix the dentist records conditions on individual tooth surfaces (Mesial, Distal, Occlusal, Buccal, Lingual) and separates existing restorations, crowns, implants and missing teeth from proposed treatments.' },
        { question: "Does the Dentix chart support children's teeth?", answer: 'Yes. The odontogram covers adult and pediatric dental anatomy.' },
        { question: "Can I attach X-rays to a patient's file?", answer: 'Yes. Periapical, panoramic and bitewing X-rays can be attached directly to the patient profile.' },
        { question: 'Can Dentix record root canal treatment details?', answer: 'Yes. Endodontic care sessions can be documented with working lengths, MAF file sizes and taper measurements per canal.' },
        { question: "How does treatment update the patient's balance?", answer: "Every procedure scheduled or completed in the dental chart updates the patient's financial balance, including plan totals, discounts, settled payments and the remaining amount. Receipts support cash, card and bank transfer." },
        { question: "Is each clinic's patient data kept separate?", answer: "Yes. Dentix applies strict tenant isolation, so each clinic's records are separated from other clinics. Details are in the Privacy Policy." },
      ],
    },
    ar: {
      quick:
        'ملف المريض في عيادة الأسنان هو السجل الخاص بمريض واحد: بياناته والتنبيهات الصحية والحساسية وملاحظات الزيارات وصور الأشعة المرفقة ومخطط الأسنان وسجل المدفوعات. يجمع Dentix كل ذلك في ملف إلكتروني واحد يُفتح من البحث عن المريض.',
      fileTable: {
        caption: 'ماذا يحتوي ملف المريض في Dentix؟',
        headers: ['جزء الملف', 'ما يحتويه'],
        rows: [
          ['التنبيهات الصحية', 'الأمراض المزمنة (القلب، السكري، ضغط الدم) والحساسية تجاه الأدوية والمخدر الموضعي'],
          ['ملاحظات الزيارات', 'ملاحظات الطبيب في كل جلسة مع التاريخ والوقت واسم الطبيب المعالج'],
          ['المرفقات', 'صور الأشعة السينية (Periapical / Panoramic) المرتبطة بملف المريض'],
          ['مخطط الأسنان', 'أسنان البالغين والأطفال، وحالة كل سن وأسطحه'],
          ['خطة العلاج', 'خطط علاج مستقبلية بأولويات تناسب رغبة المريض والميزانية'],
          ['الحساب المالي', 'تكلفة الخطة والخصومات والمسدد والمتبقي'],
        ],
      },
      whoNote: {
        lead: 'أمراض الفم والأسنان منتشرة: تقدّر منظمة الصحة العالمية أنها تصيب نحو 3.7 مليار شخص حول العالم.',
        href: WHO_URL,
        label: 'منظمة الصحة العالمية، صحيفة وقائع صحة الفم (17 مارس 2025)',
      },
      adaNote: {
        lead: 'للطفل 20 سناً لبنية (أولية) تكون مكتملة التكوين في الفكين منذ الولادة، ولذلك يحتاج مخطط الأسنان إلى تغطية الأطفال إلى جانب البالغين.',
        href: ADA_URL,
        label: 'الجمعية الأمريكية لطب الأسنان (ADA)، MouthHealthy.org: أسنان الأطفال',
      },
      faq: [
        { question: 'ما هو مخطط الأسنان (Odontogram)؟', answer: 'هو مخطط مرئي لأسنان المريض. في Dentix يسجل الطبيب حالة كل سن وأسطحه (Mesial وDistal وOcclusal وBuccal وLingual) ويميز الإجراءات السابقة مثل الحشوات القائمة والتيجان والأسنان المفقودة عن العلاجات المقترحة.' },
        { question: 'هل يدعم المخطط أسنان الأطفال؟', answer: 'نعم. يغطي المخطط تشريح أسنان البالغين والأطفال.' },
        { question: 'هل يمكن حفظ صور الأشعة في ملف المريض؟', answer: 'نعم. يمكن ربط الأشعة السينية (Periapical / Panoramic) بملف المريض للرجوع إليها في أي وقت.' },
        { question: 'هل يوثق Dentix جلسات علاج الجذور؟', answer: 'نعم. يمكن متابعة جلسات علاج الجذور (Endodontics) وتوثيق أطوال القنوات وحجم المبارد ونسبة الاستدقاق (Taper).' },
        { question: 'كيف يتأثر حساب المريض بالعلاج؟', answer: 'يرتبط كل إجراء يُوثق في المخطط بالحساب المالي للمريض، ويعرض كشف الحساب إجمالي خطة العلاج والخصومات والمبالغ المسددة والمتبقي.' },
        { question: 'هل تُعزل بيانات كل عيادة عن غيرها؟', answer: 'نعم. تخضع السجلات الطبية في Dentix لعزل بيانات بين العيادات. للتفاصيل راجع سياسة الخصوصية.' },
      ],
    },
  },

  appointments: {
    en: {
      quick:
        'Dentix manages the clinic day with two connected parts: an appointment book with a front-desk waiting queue, and a finance module for invoices, receipts, patient balances, lab costs and clinic expenses.',
      financeTable: {
        caption: 'What Dentix tracks financially',
        headers: ['Need', 'How Dentix handles it'],
        rows: [
          ['Treatment charges', 'Itemized procedure invoices and payment receipts'],
          ['Unpaid balances', "A ledger of each patient's remaining balance, visible at every visit"],
          ['Dental laboratory work', 'Lab orders (crowns, bridges, prosthetics) and technician dues'],
          ['Running costs', 'An expense log for disposables, sterilization materials, rent and utilities'],
          ['Management summaries', 'Revenue by payment method, net income after expenses and technician costs, and daily appointment lists'],
        ],
      },
      faq: [
        { question: 'What appointment statuses does Dentix track?', answer: 'Scheduled, Confirmed, Arrived/Waiting, In Chair, Completed and Cancelled.' },
        { question: 'How does the waiting queue work?', answer: 'The front-desk waiting queue gives direct visibility of seated patients, so patients move through in an orderly, timely way.' },
        { question: 'Can I follow up patients who need more than one visit?', answer: 'Yes. Recall and multi-visit follow-up queues list follow-up requests and let you schedule the next visit for treatments that need more than one session.' },
        { question: 'Can Dentix track dental lab costs?', answer: 'Yes. You can record laboratory orders such as crowns, bridges and prosthetics and log technician dues, which helps prevent financial discrepancies.' },
        { question: 'Which payment methods and reports are supported?', answer: 'Receipts and reports cover cash, card and bank transfer. Management summaries include revenue by payment method, net income after clinic expenses and technician costs, and daily appointment lists.' },
      ],
    },
    ar: {
      quick:
        'يدير Dentix يوم العيادة عبر جزأين مترابطين: جدول مواعيد مع قائمة انتظار عند الاستقبال، ووحدة مالية للفواتير وسندات القبض وأرصدة المرضى وتكاليف المعامل ومصروفات العيادة.',
      financeTable: {
        caption: 'ماذا يتتبع Dentix مالياً؟',
        headers: ['الاحتياج', 'كيف يتعامل معه Dentix'],
        rows: [
          ['تكاليف العلاج', 'فواتير علاج مفصلة وسندات قبض'],
          ['المديونيات', 'معرفة المتبقي على كل مريض لتحصيله في كل زيارة'],
          ['أعمال المعامل', 'تسجيل طلبات المعامل (التركيبات، التيجان، التقويم) وحساب ديون المعامل'],
          ['المصروفات التشغيلية', 'بنود الصرف اليومية (مواد الحشو، التعقيم، الإيجار، الفواتير)'],
          ['ملخصات الإدارة', 'الإيرادات حسب وسيلة الدفع، وصافي الدخل بعد المصروفات ومستحقات المعامل، وقوائم المواعيد اليومية'],
        ],
      },
      faq: [
        { question: 'ما حالات الحجز التي يتتبعها Dentix؟', answer: 'محجوز، تم التأكيد، حضر إلى الاستقبال، داخل غرفة العلاج، انتهت الزيارة، أو ملغي.' },
        { question: 'كيف تعمل قائمة الانتظار؟', answer: 'تنظم قائمة الانتظار السريعة ترتيب دخول المرضى إلى العيادة وتمنع تكدس صالة الاستقبال.' },
        { question: 'هل يمكن متابعة المرضى الذين يحتاجون أكثر من زيارة؟', answer: 'نعم. تحصر قائمة المتابعة والجلسات القادمة المرضى الذين يحتاجون جلسات تالية وتتيح إعادة جدولتهم بسهولة.' },
        { question: 'هل يتتبع Dentix تكاليف معامل الأسنان؟', answer: 'نعم. يمكن تسجيل طلبات المعامل (التركيبات، التيجان، التقويم) وتكاليفها وحساب ديون المعامل بدقة.' },
        { question: 'ما وسائل الدفع والتقارير المتاحة؟', answer: 'تغطي التقارير الإيرادات المحصلة حسب وسيلة الدفع (نقدي، تحويل، بطاقة)، وصافي الدخل بعد خصم المصروفات التشغيلية ومستحقات المعامل، وقوائم المواعيد اليومية وحالة كل زيارة.' },
      ],
    },
  },

  about: {
    en: {
      faq: [
        { question: 'What is Dentix?', answer: 'Dentix is cloud-based dental practice management software that helps dentists and clinic staff manage administrative and clinical work, with secure access from desktop computers and tablets and no on-premise server.' },
        { question: 'Who is Dentix for?', answer: 'Solo dental practices, dental centers and polyclinics, and the receptionists and managers who run them.' },
        { question: 'Is Dentix the same as Dentrix?', answer: 'No. Dentix is an independent product and is not affiliated with Dentrix (Henry Schein One).' },
        { question: 'Which languages does Dentix support?', answer: 'Arabic and English, with full right-to-left and left-to-right layouts. Each staff member sets their own interface language.' },
        { question: 'How can I contact the Dentix team?', answer: 'Email support@dentixs.app or message the official WhatsApp number +201010285288.' },
      ],
    },
    ar: {
      faq: [
        { question: 'ما هو Dentix؟', answer: 'Dentix نظام سحابي لإدارة عيادات الأسنان يساعد الأطباء وموظفي العيادة على إدارة العمل الإداري والسريري، ويمكن الوصول إليه من الكمبيوتر أو التابلت دون سيرفر محلي.' },
        { question: 'لمن صُمم Dentix؟', answer: 'للعيادات الفردية ومراكز الأسنان والمجمعات الطبية، ولموظفي الاستقبال ومديري العيادات.' },
        { question: 'هل Dentix هو نفسه Dentrix؟', answer: 'لا. Dentix منتج مستقل وغير تابع لـ Dentrix (Henry Schein One).' },
        { question: 'ما اللغات التي يدعمها Dentix؟', answer: 'العربية والإنجليزية بواجهة تدعم الاتجاهين من اليمين لليسار ومن اليسار لليمين، ويحدد كل موظف لغة واجهته.' },
        { question: 'كيف أتواصل مع فريق Dentix؟', answer: 'راسل support@dentixs.app أو تواصل عبر واتساب الرسمي +201010285288.' },
      ],
    },
  },

  plans: {
    en: {
      faq: [
        { question: 'How much does Dentix cost?', answer: pricingAnswer.en },
        { question: 'How do I ask about a subscription?', answer: 'Message the team on WhatsApp +201010285288 or email support@dentixs.app with your clinic name and workflow requirements, review the available options with support, then create your clinic workspace and confirm activation.' },
        { question: 'What should I prepare before choosing a plan?', answer: 'Think about your team size (doctor, reception and manager seats) and the tools you need: patient records and odontogram charting, appointment scheduling and waiting queues, and procedure billing, expenses and lab tracking.' },
        { question: 'Where do I create a clinic account?', answer: 'Use the clinic registration page. If you already have an account, log in.' },
      ],
    },
    ar: {
      faq: [
        { question: 'كم تكلفة Dentix؟', answer: pricingAnswer.ar },
        { question: 'كيف أستفسر عن الاشتراك؟', answer: 'أرسل اسم العيادة وحجم الفريق عبر واتساب +201010285288 أو البريد support@dentixs.app، وراجع مع فريق الدعم التفاصيل المتاحة والتكلفة ومدة الاشتراك، ثم افتح حساب عيادتك وفعّل الباقة.' },
        { question: 'ما الذي أجهزه قبل اختيار الباقة؟', answer: 'حدد حجم فريقك (الأطباء والاستقبال والإدارة) والأدوات التي تحتاجها: ملفات المرضى ومخطط الأسنان، وجدول المواعيد وقوائم الانتظار، والحسابات والمصروفات وتكاليف المعامل.' },
        { question: 'أين أنشئ حساب عيادتي؟', answer: 'من صفحة تسجيل عيادة جديدة، أو سجّل الدخول إن كان لديك حساب.' },
      ],
    },
  },
};

/**
 * Returns ready-to-embed HTML blocks (and the FAQPage node) for one guide page.
 */
export function guideBlocks(key, lang, canonicalUrl) {
  const data = CONTENT[key][lang];
  const faqTitle = FAQ_TITLE[lang];
  return {
    quick: data.quick ? renderQuickAnswer(lang, data.quick) : '',
    compareTable: data.compareTable ? renderTable(data.compareTable) : '',
    glanceSection: data.glanceTable
      ? `<section id="glance" class="prose-section">
          <h2>${esc(data.glanceTitle)}</h2>
          ${renderTable(data.glanceTable)}
        </section>`
      : '',
    fileTable: data.fileTable ? renderTable(data.fileTable) : '',
    financeTable: data.financeTable ? renderTable(data.financeTable) : '',
    whoNote: data.whoNote ? renderSourceNote(lang, data.whoNote) : '',
    adaNote: data.adaNote ? renderSourceNote(lang, data.adaNote) : '',
    faqSection: renderFaqSection(faqTitle, data.faq),
    faqCard: renderFaqCard(faqTitle, data.faq),
    faqPill: `<a class="toc-pill" href="#faq">${esc(faqTitle)}</a>`,
    faqNode: buildFaqNode({ id: `${canonicalUrl}#faq`, lang, items: data.faq }),
  };
}
