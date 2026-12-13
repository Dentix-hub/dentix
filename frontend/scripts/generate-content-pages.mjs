#!/usr/bin/env node
/**
 * generate-content-pages.mjs
 * Generates static HTML pages for Trust & Content expansion in both Arabic and English:
 * - About Dentix (/ar/about, /en/about)
 * - Contact & Support (/ar/contact, /en/contact)
 * - Subscription Plans (/ar/plans, /en/plans)
 * - Dental Clinic Management Software Guide (/ar/dental-clinic-management-software, /en/dental-clinic-management-software)
 * - Dental Patient Records Guide (/ar/dental-patient-records, /en/dental-patient-records)
 * - Dental Appointments & Finance Guide (/ar/appointments-finance, /en/appointments-finance)
 *
 * Guarantees:
 * - Zero executable JavaScript.
 * - Accurate product features matching verified capabilities.
 * - Approved contact details: support@dentixs.app & WhatsApp +201010285288.
 * - Subscription inquiries only: active plan prices/entitlements are not verified.
 * - Omission of unverified limits and trial claims.
 * - Complete reciprocal hreflang clusters across all 6 bilingual page pairs.
 * - Valid Schema.org JSON-LD (AboutPage, ContactPage, WebPage, Article).
 * - Responsive Clinical Studio layout using marketing.css.
 */

import { writeFileSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  PAGE_DATES,
  buildHowToNode,
  enrichSubpageStructuredData,
  formatDisplayDate,
  isArticlePage,
} from './seo-shared.mjs';
import { guideBlocks } from './guide-content.mjs';
import { buildGeoStandalonePages } from './geo-standalone-pages.mjs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const frontendRoot = path.resolve(__dirname, '..');

export function escapeHtml(str) {
  if (!str) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

const ICONS = {
  menu: '<svg class="ico icon-menu" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="4" x2="20" y1="6" y2="6"/><line x1="4" x2="20" y1="12" y2="12"/><line x1="4" x2="20" y1="18" y2="18"/></svg>',
  close: '<svg class="ico icon-close" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>',
  arrow: '<svg class="ico icon-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></svg>',
  check: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>',
  mail: '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="20" height="16" x="2" y="4" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>',
  whatsapp: '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>',
  waSmall: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>',
};

export function renderGuideFigure({ src, width, height, alt, caption }) {
  return `
      <figure class="guide-figure">
        <div class="chrome-bar" aria-hidden="true">
          <span class="chrome-dots"><span></span><span></span><span></span></span>
          <span class="chrome-url" translate="no">dentixs.app</span>
          <span class="chrome-brand" translate="no">Dentix</span>
        </div>
        <img src="${src}" width="${width}" height="${height}" alt="${escapeHtml(alt)}" loading="lazy" decoding="async">
        <figcaption>${escapeHtml(caption)}</figcaption>
      </figure>`;
}

export function renderRelatedGuides(lang, currentSlug = '') {
  const isAr = lang === 'ar';
  const guides = isAr ? [
    {
      slug: 'dental-clinic-management-software',
      href: '/ar/dental-clinic-management-software',
      title: 'برنامج إدارة عيادات الأسنان',
      desc: 'نظرة شاملة على ربط الاستقبال بغرفة الكشف ولوحة التحكم اليومية.',
      cta: 'قراءة الدليل',
    },
    {
      slug: 'dental-patient-records',
      href: '/ar/dental-patient-records',
      title: 'ملفات المرضى ومخطط الأسنان',
      desc: 'التاريخ الطبي، التنبيهات الدوائية، وتوثيق الأسنان وسطوح العلاج بدقة.',
      cta: 'استعراض التوثيق',
    },
    {
      slug: 'appointments-finance',
      href: '/ar/appointments-finance',
      title: 'المواعيد والحسابات والمعامل',
      desc: 'تنظيم جدول الحجوزات، سندات القبض، ومتابعة تكاليف المعامل.',
      cta: 'عرض التفاصيل',
    },
    {
      slug: 'how-to-choose-dental-clinic-software',
      href: '/ar/how-to-choose-dental-clinic-software',
      title: 'كيف تختار برنامج عيادة أسنان؟',
      desc: 'قائمة فحص عملية لمعايير الاختيار قبل تفعيل أي نظام سحابي.',
      cta: 'قراءة الدليل',
    },
    {
      slug: 'paper-vs-cloud-dental-software',
      href: '/ar/paper-vs-cloud-dental-software',
      title: 'الورق مقابل النظام السحابي',
      desc: 'مقارنة عملية بين الدفاتر الورقية وExcel مقابل Dentix السحابي.',
      cta: 'استعراض المقارنة',
    },
    {
      slug: 'dental-odontogram-guide',
      href: '/ar/dental-odontogram-guide',
      title: 'ما هو مخطط الأسنان (Odontogram)؟',
      desc: 'شرح أسطح السن الخمسة، أسنان الأطفال، وربط المخطط بالحساب.',
      cta: 'قراءة الشرح',
    },
  ] : [
    {
      slug: 'dental-clinic-management-software',
      href: '/en/dental-clinic-management-software',
      title: 'Clinic Management Guide',
      desc: 'Connect reception desk workflows, doctor charting, and daily clinic reports.',
      cta: 'Read guide',
    },
    {
      slug: 'dental-patient-records',
      href: '/en/dental-patient-records',
      title: 'Patient Records & Odontogram',
      desc: 'Medical history flags, tooth-by-tooth diagnosis, and visit timelines.',
      cta: 'Explore charting',
    },
    {
      slug: 'appointments-finance',
      href: '/en/appointments-finance',
      title: 'Appointments & Clinic Finance',
      desc: 'Organize waiting queues, treatment billing, receipts, and lab expenses.',
      cta: 'See workflow',
    },
    {
      slug: 'how-to-choose-dental-clinic-software',
      href: '/en/how-to-choose-dental-clinic-software',
      title: 'How to Choose Clinic Software',
      desc: 'Practical 6-point checklist to evaluate cloud dental platforms.',
      cta: 'Read checklist',
    },
    {
      slug: 'paper-vs-cloud-dental-software',
      href: '/en/paper-vs-cloud-dental-software',
      title: 'Paper Charts vs Cloud Software',
      desc: 'Side-by-side comparison across seven daily dental clinic workflows.',
      cta: 'See comparison',
    },
    {
      slug: 'dental-odontogram-guide',
      href: '/en/dental-odontogram-guide',
      title: 'What Is a Dental Odontogram?',
      desc: 'Five tooth surfaces, adult and pediatric charts, and billing links.',
      cta: 'Read guide',
    },
  ];

  const items = guides.filter((g) => g.slug !== currentSlug);
  return `
      <section class="related-section" aria-label="${isAr ? 'أدلة مرتبطة' : 'Related guides'}">
        <h2>${isAr ? 'تعرّف أكثر على تشغيل العيادة مع Dentix' : 'Explore more Dentix workflows'}</h2>
        <div class="related-grid">
          ${items.map((item) => `
          <a class="related-card" href="${item.href}">
            <h3>${escapeHtml(item.title)}</h3>
            <p>${escapeHtml(item.desc)}</p>
            <span class="related-link">${escapeHtml(item.cta)} ${ICONS.arrow}</span>
          </a>`).join('')}
        </div>
      </section>`;
}

export function renderCtaBand(lang) {
  const isAr = lang === 'ar';
  return `
      <section class="cta-band" aria-label="${isAr ? 'ابدأ مع Dentix' : 'Get started with Dentix'}">
        <div class="cta-copy">
          <h2>${isAr ? 'جاهز لتنظيم عيادتك بشكل عملي؟' : 'Ready to bring clarity to your clinic?'}</h2>
          <p>${isAr ? 'أنشئ حساب عيادتك خلال دقائق، أو تواصل معنا مباشرة عبر واتساب للإجابة عن أي سؤال.' : 'Create your clinic account in minutes, or message us directly on WhatsApp with any question.'}</p>
        </div>
        <div class="cta-actions">
          <a class="btn btn-lg btn-white" href="/register">${isAr ? 'إنشاء حساب عيادة' : 'Create Clinic Account'} ${ICONS.arrow}</a>
          <a class="btn btn-lg btn-dark-whatsapp" href="https://wa.me/201010285288" target="_blank" rel="noopener">${ICONS.waSmall} ${isAr ? 'تواصل عبر واتساب' : 'Chat on WhatsApp'}</a>
          <a class="btn btn-lg btn-dark-outline" href="${isAr ? '/ar/plans' : '/en/plans'}">${isAr ? 'خيارات الاشتراك' : 'Subscription Plans'}</a>
        </div>
      </section>`;
}

export function renderSubpageLayout({
  lang,
  dir,
  canonicalUrl,
  hreflangAr,
  hreflangEn,
  hreflangDefault,
  targetLangUrl,
  targetLangText,
  targetLangAria,
  targetLangCode,
  title,
  metaDescription,
  structuredData,
  breadcrumbName,
  activeNav = '',
  kicker = '',
  heroTitle,
  heroLead,
  heroMeta = '',
  heroActionsHtml = '',
  contentHtml,
  isLegal = false,
  includeStickyBar = true,
  extraStructuredNodes = [],
  datePublished = PAGE_DATES.published,
  dateModified = PAGE_DATES.modified,
}) {
  const isAr = lang === 'ar';
  const enrichedStructuredData = enrichSubpageStructuredData(structuredData, {
    lang,
    canonicalUrl,
    breadcrumbName,
    extraNodes: extraStructuredNodes,
    datePublished,
    dateModified,
  });
  const bylineHtml = isArticlePage(structuredData)
    ? `<p class="page-meta">${isAr ? 'بواسطة فريق Dentix' : 'By the Dentix team'} · ${isAr ? 'نُشر في' : 'Published'} <time datetime="${datePublished}">${formatDisplayDate(datePublished, lang)}</time> · ${isAr ? 'آخر تحديث' : 'Last updated'} <time datetime="${dateModified}">${formatDisplayDate(dateModified, lang)}</time></p>`
    : '';
  const homeUrl = isAr ? '/ar' : '/en';
  const homeBreadcrumb = isAr ? 'الرئيسية' : 'Home';
  const fontPreload = isAr ? '/marketing/fonts/cairo-arabic.woff2' : '/marketing/fonts/cairo-latin.woff2';
  const navCurrent = (key) => (activeNav === key ? ' aria-current="page"' : '');
  const containerClass = isLegal ? 'container legal-container' : 'container content-stack';

  return `<!DOCTYPE html>
<html lang="${lang}" dir="${dir}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="theme-color" content="#f8fbfe">
  <title>${escapeHtml(title)}</title>
  <meta name="description" content="${escapeHtml(metaDescription)}">
  <link rel="canonical" href="${canonicalUrl}">
  <link rel="alternate" hreflang="ar" href="${hreflangAr}">
  <link rel="alternate" hreflang="en" href="${hreflangEn}">
  <link rel="alternate" hreflang="x-default" href="${hreflangDefault}">
  <meta property="og:title" content="${escapeHtml(title)}">
  <meta property="og:description" content="${escapeHtml(metaDescription)}">
  <meta property="og:url" content="${canonicalUrl}">
  <meta property="og:site_name" content="Dentix">
  <meta property="og:type" content="article">
  <meta property="og:locale" content="${isAr ? 'ar_EG' : 'en_US'}">
  <meta property="og:image" content="https://www.dentixs.app/logo.webp">
  <meta name="twitter:card" content="summary">
  <meta name="twitter:title" content="${escapeHtml(title)}">
  <meta name="twitter:description" content="${escapeHtml(metaDescription)}">
  <meta name="twitter:image" content="https://www.dentixs.app/logo.webp">
  <link rel="icon" type="image/png" sizes="192x192" href="/icons/icon-192.png">
  <link rel="apple-touch-icon" sizes="180x180" href="/icons/apple-touch-icon-180.png">
  <link rel="preload" href="${fontPreload}" as="font" type="font/woff2" crossorigin>
  <link rel="stylesheet" href="/marketing/marketing.css">
  <script type="application/ld+json">
${JSON.stringify(enrichedStructuredData, null, 2)}
  </script>
</head>
<body${includeStickyBar ? ' class="has-sticky-bar"' : ''}>
  <a class="skip-link" href="#main">${isAr ? 'انتقل للمحتوى' : 'Skip to content'}</a>

  <header class="site-header">
    <div class="container">
      <nav class="navbar" aria-label="${isAr ? 'التنقل الرئيسي' : 'Main navigation'}">
        <a class="brand-wrapper" href="${homeUrl}" aria-label="Dentix" translate="no">
          <img class="site-logo" src="/logo.webp" width="550" height="231" alt="Dentix — Smart Dental System">
        </a>
        <ul class="nav-links">
          <li><a href="${homeUrl}">${isAr ? 'الرئيسية' : 'Home'}</a></li>
          <li><a href="${isAr ? '/ar/about' : '/en/about'}"${navCurrent('about')}>${isAr ? 'عن Dentix' : 'About'}</a></li>
          <li><a href="${isAr ? '/ar/dental-clinic-management-software' : '/en/dental-clinic-management-software'}"${navCurrent('guides')}>${isAr ? 'الأدلة' : 'Guides'}</a></li>
          <li><a href="${isAr ? '/ar/plans' : '/en/plans'}"${navCurrent('plans')}>${isAr ? 'خيارات الاشتراك' : 'Plans'}</a></li>
          <li><a href="${isAr ? '/ar/contact' : '/en/contact'}"${navCurrent('contact')}>${isAr ? 'تواصل معنا' : 'Contact'}</a></li>
        </ul>
        <div class="nav-actions">
          <a class="btn-lang" href="${targetLangUrl}" hreflang="${targetLangCode}" lang="${targetLangCode}" aria-label="${targetLangAria}">${targetLangText}</a>
          <a class="nav-login" href="/login">${isAr ? 'تسجيل الدخول' : 'Log in'}</a>
          <a class="btn btn-primary" href="/register">${isAr ? 'إنشاء حساب عيادة' : 'Create Clinic Account'}</a>
          <details class="nav-drawer">
            <summary class="nav-menu-btn" aria-label="${isAr ? 'فتح القائمة' : 'Open menu'}">
              ${ICONS.menu}
              ${ICONS.close}
            </summary>
            <div class="nav-drawer-panel">
              <a href="${homeUrl}">${isAr ? 'الرئيسية' : 'Home'}</a>
              <a href="${isAr ? '/ar/about' : '/en/about'}"${navCurrent('about')}>${isAr ? 'عن Dentix' : 'About Dentix'}</a>
              <a href="${isAr ? '/ar/dental-clinic-management-software' : '/en/dental-clinic-management-software'}"${navCurrent('guides')}>${isAr ? 'أدلة تشغيل العيادة' : 'Clinic Guides'}</a>
              <a href="${isAr ? '/ar/plans' : '/en/plans'}"${navCurrent('plans')}>${isAr ? 'خيارات الاشتراك' : 'Plans'}</a>
              <a href="${isAr ? '/ar/contact' : '/en/contact'}"${navCurrent('contact')}>${isAr ? 'تواصل معنا' : 'Contact'}</a>
              <a href="${isAr ? '/ar/terms' : '/en/terms'}"${navCurrent('terms')}>${isAr ? 'الشروط والأحكام' : 'Terms of Service'}</a>
              <a href="${isAr ? '/ar/privacy' : '/en/privacy'}"${navCurrent('privacy')}>${isAr ? 'سياسة الخصوصية' : 'Privacy Policy'}</a>
              <div class="nav-drawer-divider" aria-hidden="true"></div>
              <a href="/login">${isAr ? 'تسجيل الدخول' : 'Log in'}</a>
              <a class="btn btn-primary" href="/register">${isAr ? 'إنشاء حساب عيادة' : 'Create Clinic Account'}</a>
            </div>
          </details>
        </div>
      </nav>
    </div>
  </header>

  <main id="main" class="${isLegal ? 'legal-main' : 'page-main'}">
    <section class="page-hero">
      <div class="${isLegal ? 'container legal-container' : 'container'}">
        <nav class="breadcrumbs" aria-label="${isAr ? 'مسار التنقل' : 'Breadcrumbs'}">
          <a href="${homeUrl}">${homeBreadcrumb}</a>
          <span class="crumb-sep" aria-hidden="true">&rsaquo;</span>
          <span aria-current="page">${escapeHtml(breadcrumbName)}</span>
        </nav>
        <div class="hero-inner">
          ${kicker ? `<div class="page-kicker">${escapeHtml(kicker)}</div>` : ''}
          <h1 class="page-title">${escapeHtml(heroTitle)}</h1>
          <p class="page-lead">${escapeHtml(heroLead)}</p>
          ${heroMeta ? `<p class="page-meta">${escapeHtml(heroMeta)}</p>` : bylineHtml}
          ${heroActionsHtml ? `<div class="page-actions">${heroActionsHtml}</div>` : ''}
        </div>
      </div>
    </section>

    <div class="page-body">
      <div class="${containerClass}">
${contentHtml}
      </div>
    </div>
  </main>

  <footer class="site-footer">
    <div class="container">
      <div class="footer-top">
        <a class="brand-wrapper" href="${homeUrl}" aria-label="Dentix" translate="no">
          <img class="site-logo" src="/logo.webp" width="550" height="231" alt="Dentix — Smart Dental System">
        </a>
        <nav class="footer-nav" aria-label="${isAr ? 'روابط التذييل' : 'Footer navigation'}">
          <a href="${homeUrl}">${isAr ? 'الرئيسية' : 'Home'}</a>
          <a href="${isAr ? '/ar/about' : '/en/about'}">${isAr ? 'عن Dentix' : 'About'}</a>
          <a href="${isAr ? '/ar/plans' : '/en/plans'}">${isAr ? 'خيارات الاشتراك' : 'Plans'}</a>
          <a href="${isAr ? '/ar/contact' : '/en/contact'}">${isAr ? 'تواصل معنا' : 'Contact'}</a>
          <a href="${isAr ? '/ar/dental-clinic-management-software' : '/en/dental-clinic-management-software'}">${isAr ? 'إدارة العيادات' : 'Clinic Guide'}</a>
          <a href="${isAr ? '/ar/dental-patient-records' : '/en/dental-patient-records'}">${isAr ? 'ملفات المرضى' : 'Patient Records'}</a>
          <a href="${isAr ? '/ar/appointments-finance' : '/en/appointments-finance'}">${isAr ? 'المواعيد والحسابات' : 'Appointments & Finance'}</a>
          <a href="${isAr ? '/ar/how-to-choose-dental-clinic-software' : '/en/how-to-choose-dental-clinic-software'}">${isAr ? 'اختيار البرنامج' : 'Choose Software'}</a>
          <a href="${isAr ? '/ar/paper-vs-cloud-dental-software' : '/en/paper-vs-cloud-dental-software'}">${isAr ? 'الورق مقابل السحابة' : 'Paper vs Cloud'}</a>
          <a href="${isAr ? '/ar/dental-odontogram-guide' : '/en/dental-odontogram-guide'}">${isAr ? 'دليل Odontogram' : 'Odontogram Guide'}</a>
          <a href="${isAr ? '/ar/faq' : '/en/faq'}">${isAr ? 'الأسئلة الشائعة' : 'FAQ'}</a>
          <a href="${isAr ? '/ar/terms' : '/en/terms'}">${isAr ? 'الشروط والأحكام' : 'Terms'}</a>
          <a href="${isAr ? '/ar/privacy' : '/en/privacy'}">${isAr ? 'سياسة الخصوصية' : 'Privacy'}</a>
          <a href="/login">${isAr ? 'تسجيل الدخول' : 'Log in'}</a>
          <a href="/register">${isAr ? 'تسجيل عيادة جديدة' : 'Create Clinic'}</a>
        </nav>
      </div>
      <div class="footer-bottom">
        <p>&copy; 2026 <span translate="no">Dentix</span>. ${isAr ? 'جميع الحقوق محفوظة.' : 'All rights reserved.'}</p>
      </div>
    </div>
  </footer>${includeStickyBar ? `

  <aside class="mobile-sticky-bar" aria-label="${isAr ? 'إجراءات سريعة' : 'Quick actions'}">
    <a class="btn btn-primary" href="/register">${isAr ? 'إنشاء حساب عيادة' : 'Create Clinic Account'}</a>
    <a class="btn btn-wa-soft" href="https://wa.me/201010285288" target="_blank" rel="noopener">${ICONS.waSmall}<span>${isAr ? 'واتساب' : 'WhatsApp'}</span></a>
  </aside>` : ''}
</body>
</html>
`;
}

// 1. ABOUT PAGES
function getAboutAr() {
  const B = guideBlocks('about', 'ar', 'https://www.dentixs.app/ar/about');
  const contentHtml = `
      <div class="prose-card">
        <section class="prose-section">
          <h2>ما هو برنامج Dentix؟</h2>
          <p>Dentix هو نظام سحابي لإدارة عيادات طب الأسنان، صُمم لمساعدة أطباء الأسنان وفرق عملهم على إدارة العيادة بكفاءة وسلاسة. يتيح النظام الوصول الآمن للبيانات السريرية والإدارية من أجهزة الكمبيوتر والأجهزة اللوحية دون الحاجة إلى تثبيت خوادم محلية معقدة.</p>
        </section>

        <section class="prose-section">
          <h2>من يستفيد من نظام Dentix؟</h2>
          <div class="audience-grid">
            <div class="feature-box">
              <h3>أطباء الأسنان والعيادات الفردية</h3>
              <p>لتوثيق الحالات السريرية، ومتابعة جلسات العلاج، والاطلاع الفوري على السجل الطبي لكل مريض.</p>
            </div>
            <div class="feature-box">
              <h3>المراكز والمجمعات السنية</h3>
              <p>لتنظيم المواعيد، وتوزيع المهام بين موظفي الاستقبال والأطباء، ومتابعة الإيرادات والمصروفات.</p>
            </div>
            <div class="feature-box">
              <h3>موظفو الاستقبال والإدارة</h3>
              <p>لإدارة قائمة الانتظار، وتسجيل المرضى الجدد، وتحصيل المدفوعات وإصدار الفواتير.</p>
            </div>
          </div>
        </section>

        <section class="prose-section">
          <h2>لماذا إدارة عيادة الأسنان إلكترونياً مع Dentix؟</h2>
          <p>تواجه عيادات الأسنان تحديات مستمرة عند الاعتماد على السجلات الورقية، مثل ضياع ملفات المرضى، وتضارب المواعيد، وصعوبة تتبع المبالغ المتبقية على المرضى وتكاليف معامل الأسنان. يحل Dentix هذه العقبات عبر:</p>
          <div class="pillars-grid">
            <div class="feature-box">
              <h3>ملف إلكتروني موحد لكل مريض</h3>
              <p>يشمل البيانات الشخصية، التاريخ الطبي، التحذيرات المرضية، وسجل الزيارات السابقة.</p>
            </div>
            <div class="feature-box">
              <h3>مخطط الأسنان السريري (Odontogram)</h3>
              <p>تدوين التشخيص والإجراءات العلاجية بدقة لكل سن وسطح.</p>
            </div>
            <div class="feature-box">
              <h3>جدول مواعيد مرن</h3>
              <p>رؤية واضحة لحالات الحجز (مؤكد، وصل العيادة، داخل غرفة الكشف، مكتمل).</p>
            </div>
            <div class="feature-box">
              <h3>انضباط مالي شامل</h3>
              <p>متابعة أسعار الخدمات، المبالغ المستلمة، الخصومات، والأرصدة المستحقة.</p>
            </div>
          </div>
        </section>

        <section class="prose-section">
          <h2>واجهة ثنائية اللغة وتوافق عالي</h2>
          <p>يدعم نظام Dentix اللغتين العربية والإنجليزية بشكل أصيل مع اتجاه قراءة كامل (RTL/LTR). يستطيع كل مستخدم في العيادة اختيار اللغة المفضلة لديه بشكل مستقل، مما يسهل العمل على مختلف أعضاء الفريق الطبي والإداري.</p>
        </section>

        <section class="prose-section">
          <h2>دورة العمل داخل العيادة باستخدام Dentix</h2>
          <p>تم تصميم دورة العمل في النظام لتطابق الروتين الفعلي للعيادة السنية:</p>
          <ol class="workflow-steps">
            <li class="step-card">
              <span class="step-badge">01</span>
              <h3>الاستقبال وتسجيل الوصول</h3>
              <p>تسجيل بيانات المريض الجديد أو استدعاء ملفه، وتأكيد موعد الزيارة ونقله إلى قائمة الانتظار.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">02</span>
              <h3>الفحص السريري</h3>
              <p>يفتح الطبيب مخطط الأسنان، ويسجل الملاحظات والإجراءات المقترحة في خطة العلاج.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">03</span>
              <h3>جلسة العلاج</h3>
              <p>توثيق خطوات الجلسة العلاجية، قياسات القنوات (في علاج الجذور)، والمواد المستخدمة.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">04</span>
              <h3>المحاسبة والمغادرة</h3>
              <p>تحصيل الرسوم المقررة، وتحديث رصيد المريض، وحجز موعد الجلسة القادمة.</p>
            </li>
          </ol>
        </section>

        <section class="prose-section">
          <h2>كيف تبدأ استخدام Dentix؟</h2>
          <p>يمكنك البدء فوراً بإنشاء حساب عيادتك عبر <a href="/register">صفحة إنشاء حساب عيادة</a>، أو تسجيل الدخول من <a href="/login">بوابة الدخول</a>. كما يمكنك الاطلاع على <a href="/ar/plans">خيارات الاشتراك</a> والتواصل مع فريق الدعم عبر <a href="/ar/contact">صفحة الاتصال والدعم</a>.</p>
        </section>

        ${B.faqSection}
      </div>
      ${renderRelatedGuides('ar')}
      ${renderCtaBand('ar')}`;

  return renderSubpageLayout({
    lang: 'ar',
    dir: 'rtl',
    canonicalUrl: 'https://www.dentixs.app/ar/about',
    hreflangAr: 'https://www.dentixs.app/ar/about',
    hreflangEn: 'https://www.dentixs.app/en/about',
    hreflangDefault: 'https://www.dentixs.app/ar/about',
    targetLangUrl: '/en/about',
    targetLangText: 'English',
    targetLangAria: 'Switch to English About page',
    targetLangCode: 'en',
    title: 'Dentix — عن البرنامج ومميزات إدارة عيادات الأسنان',
    metaDescription: 'تعرف على برنامج Dentix لإدارة عيادات الأسنان: ملفات المرضى، مخطط الأسنان السريري، المواعيد، وتقارير الحسابات في نظام سحابي ثنائي اللغة.',
    activeNav: 'about',
    kicker: 'عن النظام',
    heroTitle: 'عن Dentix — برنامج إدارة عيادات الأسنان',
    heroLead: 'نظام سحابي متكامل مصمم خصيصاً لتنظيم العمل اليومي في عيادات ومراكز طب الأسنان، يجمع الملفات الطبية والمواعيد ومخطط الأسنان والحسابات في منصة واحدة.',
    heroActionsHtml: `<a class="btn btn-lg btn-primary" href="/register">إنشاء حساب عيادة ${ICONS.arrow}</a><a class="btn btn-lg btn-secondary" href="/ar/dental-clinic-management-software">استعراض أدلة التشغيل</a>`,
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
        },
        {
          '@type': 'AboutPage',
          '@id': 'https://www.dentixs.app/ar/about#webpage',
          url: 'https://www.dentixs.app/ar/about',
          name: 'Dentix — عن البرنامج ومميزات إدارة عيادات الأسنان',
          inLanguage: 'ar',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'عن Dentix',
    extraStructuredNodes: [B.faqNode],
    contentHtml,
  });
}

function getAboutEn() {
  const B = guideBlocks('about', 'en', 'https://www.dentixs.app/en/about');
  const contentHtml = `
      <div class="prose-card">
        <section class="prose-section">
          <h2>What is Dentix?</h2>
          <p>Dentix is modern cloud-based dental practice management software created to help dentists and clinic staff manage administrative and clinical workflows seamlessly. The platform enables secure access from desktop computers and tablets without requiring on-premise local servers or complicated IT hardware.</p>
        </section>

        <section class="prose-section">
          <h2>Who is Dentix For?</h2>
          <div class="audience-grid">
            <div class="feature-box">
              <h3>Solo Dental Practices</h3>
              <p>Maintain digital patient records, monitor clinical treatments, and access treatment history at the operatory chair.</p>
            </div>
            <div class="feature-box">
              <h3>Dental Centers & Polyclinics</h3>
              <p>Organize appointment flows, coordinate receptionists with doctors, and manage operational clinic finances.</p>
            </div>
            <div class="feature-box">
              <h3>Receptionists & Managers</h3>
              <p>Track the waiting room queue, schedule recall visits, collect payments, and issue clear treatment invoices.</p>
            </div>
          </div>
        </section>

        <section class="prose-section">
          <h2>Why Choose Cloud Dental Management with Dentix?</h2>
          <p>Traditional dental practices frequently encounter lost paper folders, double-booked appointments, uncollected patient balances, and untracked dental laboratory costs. Dentix solves these bottlenecks through:</p>
          <div class="pillars-grid">
            <div class="feature-box">
              <h3>Unified Digital Patient Records</h3>
              <p>Personal information, comprehensive medical alerts, past visit notes, and attached documents in one place.</p>
            </div>
            <div class="feature-box">
              <h3>Interactive Clinical Dental Chart</h3>
              <p>Visual tooth-by-tooth diagnosis and surface-level procedure documentation (Odontogram).</p>
            </div>
            <div class="feature-box">
              <h3>Flexible Appointment Management</h3>
              <p>Real-time status progression from scheduled to arrived, in-chair, and completed.</p>
            </div>
            <div class="feature-box">
              <h3>Financial Clarity</h3>
              <p>Transparent billing per procedure, payment receipts, discounts, remaining patient balances, and clinic expense logging.</p>
            </div>
          </div>
        </section>

        <section class="prose-section">
          <h2>Bilingual Architecture (Arabic & English)</h2>
          <p>Dentix natively supports both Arabic and English with full bidirectional typography (RTL/LTR). Each staff member can configure their preferred interface language independently, fostering effective collaboration across clinical and administrative personnel.</p>
        </section>

        <section class="prose-section">
          <h2>Typical Daily Practice Workflow</h2>
          <ol class="workflow-steps">
            <li class="step-card">
              <span class="step-badge">01</span>
              <h3>Check-in & Reception</h3>
              <p>Register new patients or retrieve existing files, confirm appointments, and move patients to the waiting queue.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">02</span>
              <h3>Clinical Examination</h3>
              <p>The dentist reviews the dental chart, examines surfaces, and establishes a treatment plan.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">03</span>
              <h3>Care Documentation</h3>
              <p>Record procedure progress, endodontic canal measurements, materials, and clinical observations.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">04</span>
              <h3>Billing & Recall</h3>
              <p>Settle payment receipts, update outstanding ledger balances, and schedule the next follow-up visit.</p>
            </li>
          </ol>
        </section>

        <section class="prose-section">
          <h2>Getting Started with Dentix</h2>
          <p>You can begin today by opening your clinic account via the <a href="/register">Clinic Registration page</a>, or access your existing portal through <a href="/login">Login</a>. Explore our <a href="/en/plans">Subscription Inquiries</a> and get in touch with our team via the <a href="/en/contact">Contact & Support page</a>.</p>
        </section>

        ${B.faqSection}
      </div>
      ${renderRelatedGuides('en')}
      ${renderCtaBand('en')}`;

  return renderSubpageLayout({
    lang: 'en',
    dir: 'ltr',
    canonicalUrl: 'https://www.dentixs.app/en/about',
    hreflangAr: 'https://www.dentixs.app/ar/about',
    hreflangEn: 'https://www.dentixs.app/en/about',
    hreflangDefault: 'https://www.dentixs.app/ar/about',
    targetLangUrl: '/ar/about',
    targetLangText: 'العربية',
    targetLangAria: 'التبديل إلى صفحة عن Dentix باللغة العربية',
    targetLangCode: 'ar',
    title: 'Dentix — About Dentix Dental Clinic Management Software',
    metaDescription: 'Learn about Dentix: cloud dental practice management software for patient records, interactive dental charting, appointment scheduling, and clinic finances.',
    activeNav: 'about',
    kicker: 'About Platform',
    heroTitle: 'About Dentix — Dental Clinic Management Software',
    heroLead: 'Comprehensive cloud platform designed specifically for dental practitioners, clinics, and multi-provider centers—uniting digital patient records, dental charting, scheduling, and billing.',
    heroActionsHtml: `<a class="btn btn-lg btn-primary" href="/register">Create Clinic Account ${ICONS.arrow}</a><a class="btn btn-lg btn-secondary" href="/en/dental-clinic-management-software">Explore Practice Guides</a>`,
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
        },
        {
          '@type': 'AboutPage',
          '@id': 'https://www.dentixs.app/en/about#webpage',
          url: 'https://www.dentixs.app/en/about',
          name: 'Dentix — About Dentix Dental Clinic Management Software',
          inLanguage: 'en',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'About Dentix',
    extraStructuredNodes: [B.faqNode],
    contentHtml,
  });
}

// 2. CONTACT PAGES
function getContactAr() {
  const contentHtml = `
      <div class="contact-grid">
        <div class="contact-card">
          <div class="contact-icon contact-icon-wa" aria-hidden="true">${ICONS.whatsapp}</div>
          <h2>المحادثة الفورية عبر واتساب</h2>
          <p>تواصل مع فريق الدعم والمبيعات مباشرة عبر تطبيق واتساب لسرعة الرد والمساعدة في تفعيل أو تجديد اشتراك العيادة.</p>
          <a class="btn btn-lg btn-primary" href="https://wa.me/201010285288" target="_blank" rel="noopener"><bdi dir="ltr">+201010285288</bdi> ${ICONS.arrow}</a>
        </div>

        <div class="contact-card">
          <div class="contact-icon contact-icon-mail" aria-hidden="true">${ICONS.mail}</div>
          <h2>البريد الإلكتروني للدعم</h2>
          <p>أرسل لنا استفساراتك التقنية أو متطلبات عيادتك وسنقوم بالرد عليك مباشرة عبر البريد الرسمي.</p>
          <a class="btn btn-lg btn-secondary" href="mailto:support@dentixs.app"><span dir="ltr">support@dentixs.app</span></a>
        </div>
      </div>

      <div class="prose-card">
        <div class="prose-grid">
          <section class="prose-section">
            <h2>قنوات التواصل الرسمية لعيادات الأسنان</h2>
            <p>للاستفسارات المتعلقة بالبرنامج والاشتراك، يرجى استخدام القناتين الرسميتين المعتمدتين أعلاه (البريد الإلكتروني ورقم الواتساب الرسمي). يتم التعامل مع استفسارات التسجيل، تجديد الاشتراكات، وملاحظات الاستخدام التقنية مباشرة عبر هاتين القناتين.</p>
          </section>

          <section class="prose-section">
            <h2>الدعم الفني وتفعيل الاشتراكات</h2>
            <p>وفقاً لسياسة النظام المعتمدة، يتم تفعيل وتجديد اشتراكات العيادات من خلال التواصل المباشر مع فريق الدعم الفني. إذا كانت لديك عيادة مسجلة وترغب في ترقية باقتك، يمكنك مراسلتنا مباشرة عبر الواتساب مع ذكر اسم العيادة لتأكيد التفعيل، أو مراجعة <a href="/ar/plans">صفحة خيارات الاشتراك</a>.</p>
          </section>
        </div>

        <div class="prose-alert">
          نحرص على أمان وسرية بيانات عيادتكم. لا نطلب أبداً كلمات المرور الخاصة بحساباتكم السريرية عند التواصل مع الدعم.
        </div>
      </div>
      ${renderCtaBand('ar')}`;

  return renderSubpageLayout({
    lang: 'ar',
    dir: 'rtl',
    canonicalUrl: 'https://www.dentixs.app/ar/contact',
    hreflangAr: 'https://www.dentixs.app/ar/contact',
    hreflangEn: 'https://www.dentixs.app/en/contact',
    hreflangDefault: 'https://www.dentixs.app/ar/contact',
    targetLangUrl: '/en/contact',
    targetLangText: 'English',
    targetLangAria: 'Switch to English Contact page',
    targetLangCode: 'en',
    title: 'Dentix — تواصل مع فريق الدعم والمبيعات',
    metaDescription: 'تواصل مع فريق Dentix لإدارة عيادات الأسنان عبر البريد الإلكتروني support@dentixs.app أو الواتساب الرسمي +201010285288.',
    activeNav: 'contact',
    kicker: 'الدعم والمبيعات',
    heroTitle: 'تواصل مع فريق Dentix',
    heroLead: 'فريق الدعم الفني والمبيعات متاح عبر القنوات الرسمية لمساعدتكم في تفعيل حسابات العيادات، مناقشة خيارات الاشتراك، والإجابة عن أية استفسارات تقنية.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
          contactPoint: {
            '@type': 'ContactPoint',
            contactType: 'customer support',
            email: 'support@dentixs.app',
            telephone: '+201010285288',
            availableLanguage: ['Arabic', 'English'],
          },
        },
        {
          '@type': 'ContactPage',
          '@id': 'https://www.dentixs.app/ar/contact#webpage',
          url: 'https://www.dentixs.app/ar/contact',
          name: 'Dentix — تواصل مع فريق الدعم والمبيعات',
          inLanguage: 'ar',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'تواصل معنا',
    contentHtml,
  });
}

function getContactEn() {
  const contentHtml = `
      <div class="contact-grid">
        <div class="contact-card">
          <div class="contact-icon contact-icon-wa" aria-hidden="true">${ICONS.whatsapp}</div>
          <h2>Official WhatsApp Chat</h2>
          <p>Contact our support and onboarding team directly on WhatsApp for quick answers about clinic activation or renewals.</p>
          <a class="btn btn-lg btn-primary" href="https://wa.me/201010285288" target="_blank" rel="noopener"><bdi dir="ltr">+201010285288</bdi> ${ICONS.arrow}</a>
        </div>

        <div class="contact-card">
          <div class="contact-icon contact-icon-mail" aria-hidden="true">${ICONS.mail}</div>
          <h2>Support Email</h2>
          <p>Send us your technical inquiries or practice requirements for direct assistance via official email.</p>
          <a class="btn btn-lg btn-secondary" href="mailto:support@dentixs.app">support@dentixs.app</a>
        </div>
      </div>

      <div class="prose-card">
        <div class="prose-grid">
          <section class="prose-section">
            <h2>Official Channels for Dental Clinics</h2>
            <p>For product and subscription inquiries, please use the approved official channels above (official support email and WhatsApp number). All clinic onboarding requests, plan renewals, and technical inquiries are handled directly through these verified points of contact.</p>
          </section>

          <section class="prose-section">
            <h2>Subscription Activation & Assistance</h2>
            <p>Under our approved practice policy, clinic subscriptions and renewals are arranged directly through system administration and support. If you have registered a clinic and wish to activate or adjust your subscription, message our team with your clinic name or review <a href="/en/plans">Subscription Plans</a>.</p>
          </section>
        </div>

        <div class="prose-alert">
          We prioritize data confidentiality and clinical security. Dentix representatives will never ask for your private account passwords.
        </div>
      </div>
      ${renderCtaBand('en')}`;

  return renderSubpageLayout({
    lang: 'en',
    dir: 'ltr',
    canonicalUrl: 'https://www.dentixs.app/en/contact',
    hreflangAr: 'https://www.dentixs.app/ar/contact',
    hreflangEn: 'https://www.dentixs.app/en/contact',
    hreflangDefault: 'https://www.dentixs.app/ar/contact',
    targetLangUrl: '/ar/contact',
    targetLangText: 'العربية',
    targetLangAria: 'التبديل إلى صفحة التواصل باللغة العربية',
    targetLangCode: 'ar',
    title: 'Dentix — Contact Support & Sales',
    metaDescription: 'Contact Dentix dental clinic management software via support email support@dentixs.app or official WhatsApp at +201010285288.',
    activeNav: 'contact',
    kicker: 'Support & Onboarding',
    heroTitle: 'Contact Dentix Support & Sales',
    heroLead: 'The Dentix team is available through our official channels to support clinic onboarding, assist with subscription setup, and answer technical product questions.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
          contactPoint: {
            '@type': 'ContactPoint',
            contactType: 'customer support',
            email: 'support@dentixs.app',
            telephone: '+201010285288',
            availableLanguage: ['Arabic', 'English'],
          },
        },
        {
          '@type': 'ContactPage',
          '@id': 'https://www.dentixs.app/en/contact#webpage',
          url: 'https://www.dentixs.app/en/contact',
          name: 'Dentix — Contact Support & Sales',
          inLanguage: 'en',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'Contact & Support',
    contentHtml,
  });
}

// 3. SUBSCRIPTION INQUIRIES
// Active commercial records have not been supplied. Publish no price, tier
// entitlement, trial or service-level promise until that verification is complete.
function getPlans(lang) {
  const B = guideBlocks('plans', lang, `https://www.dentixs.app/${lang}/plans`);
  const isAr = lang === 'ar';
  const canonicalUrl = `https://www.dentixs.app/${lang}/plans`;
  const title = isAr ? 'Dentix — خيارات الاشتراك والباقات' : 'Dentix — Subscription Plans & Inquiries';
  const contentHtml = isAr ? `
      <div class="plans-split">
        <section class="info-card">
          <h2>ناقش احتياجات عيادتك</h2>
          <p>حدد طريقة عمل العيادة، وعدد أعضاء الفريق، والأدوات التي تحتاج إليها لإدارة ملفات المرضى والمواعيد والحسابات. يمكنك مراجعة <a href="/ar/dental-clinic-management-software">دليل إدارة عيادات الأسنان</a> للتعرف على سير العمل داخل Dentix.</p>
          <p>اسأل فريق الدعم عن تفاصيل الباقة المتاحة، والتكلفة، ومدة الاشتراك، والخصائص المشمولة قبل الاتفاق على التفعيل أو التجديد.</p>
          <ul class="checklist-grid">
            <li><span class="check-ico" aria-hidden="true">${ICONS.check}</span><span>تحديد عدد الأطباء وفريق الاستقبال والإدارة</span></li>
            <li><span class="check-ico" aria-hidden="true">${ICONS.check}</span><span>إدارة ملفات المرضى ومخطط الأسنان</span></li>
            <li><span class="check-ico" aria-hidden="true">${ICONS.check}</span><span>تنظيم المواعيد وقائمة الانتظار اليومية</span></li>
            <li><span class="check-ico" aria-hidden="true">${ICONS.check}</span><span>متابعة الحسابات والمصروفات وتكاليف المعامل</span></li>
          </ul>
          <div class="prose-alert">
            تواصل معنا مباشرة لتأكيد تفاصيل الباقة المناسبة، التكلفة، ومدة الاشتراك المعتمدة لعيادتك قبل التفعيل.
          </div>
        </section>

        <aside class="consult-card" aria-label="تواصل للاستفسار عن الاشتراك">
          <div>
            <span class="consult-badge">تفعيل واستفسار مباشر</span>
            <h2>تواصل للاستفسار عن الاشتراك</h2>
            <p>راسل فريقنا عبر القنوات الرسمية لمناقشة احتياجات عيادتك وتحديد الخيار الأنسب.</p>
            <ol class="consult-steps">
              <li><span class="consult-num">01</span><span>أرسل اسم العيادة وحجم الفريق عبر واتساب أو البريد.</span></li>
              <li><span class="consult-num">02</span><span>راجع مع فريق الدعم التفاصيل المتاحة والتكلفة ومدة الاشتراك.</span></li>
              <li><span class="consult-num">03</span><span>افتح حساب عيادتك من <a href="/register">صفحة التسجيل</a> وفعّل الباقة.</span></li>
            </ol>
          </div>
          <div class="consult-actions">
            <a class="btn btn-lg btn-white" href="https://wa.me/201010285288" target="_blank" rel="noopener">${ICONS.waSmall} <span>WhatsApp <bdi dir="ltr">+201010285288</bdi></span></a>
            <a class="btn btn-lg btn-dark-whatsapp" href="mailto:support@dentixs.app"><span dir="ltr">support@dentixs.app</span></a>
            <a class="btn btn-lg btn-dark-outline" href="/register">صفحة تسجيل عيادة جديدة ${ICONS.arrow}</a>
          </div>
          <div class="consult-links">
            <a href="/ar/contact">صفحة الاتصال والدعم</a>
            <a href="/login">تسجيل الدخول</a>
          </div>
        </aside>
      </div>
      ${B.faqCard}
      ${renderRelatedGuides('ar')}` : `
      <div class="plans-split">
        <section class="info-card">
          <h2>Discuss Your Clinic's Needs</h2>
          <p>Consider your daily workflow, team size, and the tools you need for patient records, appointments, and clinic accounts. Read our <a href="/en/dental-clinic-management-software">dental clinic management guide</a> to explore how Dentix fits into a clinic day.</p>
          <p>Ask our team about the available plan, cost, subscription duration, and included capabilities before agreeing to activation or renewal.</p>
          <ul class="checklist-grid">
            <li><span class="check-ico" aria-hidden="true">${ICONS.check}</span><span>Clarify doctor, reception, and manager seats</span></li>
            <li><span class="check-ico" aria-hidden="true">${ICONS.check}</span><span>Digital patient records and odontogram charting</span></li>
            <li><span class="check-ico" aria-hidden="true">${ICONS.check}</span><span>Daily appointment scheduling and waiting queues</span></li>
            <li><span class="check-ico" aria-hidden="true">${ICONS.check}</span><span>Procedure billing, expenses, and lab tracking</span></li>
          </ul>
          <div class="prose-alert">
            Contact our team directly to confirm available subscription details, pricing, and duration before activation or renewal.
          </div>
        </section>

        <aside class="consult-card" aria-label="Ask About a Subscription">
          <div>
            <span class="consult-badge">Direct Onboarding Inquiry</span>
            <h2>Ask About a Subscription</h2>
            <p>Message us on our official channels to discuss your clinic requirements and activation options.</p>
            <ol class="consult-steps">
              <li><span class="consult-num">01</span><span>Share your clinic name and workflow requirements via WhatsApp or email.</span></li>
              <li><span class="consult-num">02</span><span>Review available options, cost, and duration directly with support.</span></li>
              <li><span class="consult-num">03</span><span>Create your clinic workspace and confirm activation with our team.</span></li>
            </ol>
          </div>
          <div class="consult-actions">
            <a class="btn btn-lg btn-white" href="https://wa.me/201010285288" target="_blank" rel="noopener">${ICONS.waSmall} <span>WhatsApp <bdi dir="ltr">+201010285288</bdi></span></a>
            <a class="btn btn-lg btn-dark-whatsapp" href="mailto:support@dentixs.app">support@dentixs.app</a>
            <a class="btn btn-lg btn-dark-outline" href="/register">Clinic Registration ${ICONS.arrow}</a>
          </div>
          <div class="consult-links">
            <a href="/en/contact">Contact & Support</a>
            <a href="/login">Log in</a>
          </div>
        </aside>
      </div>
      ${B.faqCard}
      ${renderRelatedGuides('en')}`;

  return renderSubpageLayout({
    lang,
    dir: isAr ? 'rtl' : 'ltr',
    canonicalUrl,
    hreflangAr: 'https://www.dentixs.app/ar/plans',
    hreflangEn: 'https://www.dentixs.app/en/plans',
    hreflangDefault: 'https://www.dentixs.app/ar/plans',
    targetLangUrl: isAr ? '/en/plans' : '/ar/plans',
    targetLangText: isAr ? 'English' : 'العربية',
    targetLangAria: isAr ? 'Subscription plans in English' : 'خيارات الاشتراك باللغة العربية',
    targetLangCode: isAr ? 'en' : 'ar',
    title,
    metaDescription: isAr ? 'تواصل مع فريق Dentix لمناقشة خيارات الاشتراك واحتياجات عيادتك من إدارة ملفات المرضى والمواعيد والحسابات.' : 'Discuss Dentix subscription options with our team and explore patient records, appointment management, and clinic accounts for your practice.',
    breadcrumbName: isAr ? 'خيارات الاشتراك' : 'Subscription Plans',
    activeNav: 'plans',
    kicker: isAr ? 'الباقات والاشتراك' : 'Subscription Inquiries',
    heroTitle: isAr ? 'خيارات الاشتراك في Dentix' : 'Dentix Subscription Plans',
    heroLead: isAr ? 'تواصل مع فريق Dentix للتعرف على خيارات الاشتراك المناسبة لعيادتك، ومناقشة احتياجات فريق العمل قبل اختيار الباقة.' : 'Contact the Dentix team to discuss subscription options for your clinic and your team\'s needs before choosing a plan.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        { '@type': 'Organization', '@id': 'https://www.dentixs.app/#organization', name: 'Dentix', url: 'https://www.dentixs.app/ar', logo: 'https://www.dentixs.app/logo.webp' },
        { '@type': 'WebPage', '@id': `${canonicalUrl}#webpage`, url: canonicalUrl, name: title, inLanguage: lang },
      ],
    },
    extraStructuredNodes: [B.faqNode],
    contentHtml,
  });
}

// 4. CONTENT PAGE 1: DENTAL CLINIC MANAGEMENT SOFTWARE
function getClinicSoftwareAr() {
  const B = guideBlocks('clinic', 'ar', 'https://www.dentixs.app/ar/dental-clinic-management-software');
  const contentHtml = `
      <nav class="toc-box" aria-label="محتويات الدليل">
        <span class="toc-label">محاور الدليل:</span>
        <a class="toc-pill" href="#s1">تحديات الإدارة الورقية</a>
        <a class="toc-pill" href="#s2">أركان النظام الأربعة</a>
        <a class="toc-pill" href="#s3">لوحة المعلومات</a>
        <a class="toc-pill" href="#s4">خطوات التحول الرقمي</a>
        ${B.faqPill}
      </nav>

      <div class="prose-card">
        ${B.quick}

        <section id="s1" class="prose-section">
          <h2>ما مشكلات الإدارة الورقية في عيادة الأسنان؟</h2>
          <p>تعتمد العديد من عيادات الأسنان على الدفاتر الورقية أو ملفات Excel المتفرقة، مما يؤدي إلى عقبات يومية تؤثر على جودة الرعاية السريرية وربحية العيادة:</p>
          <ul class="prose-list">
            <li><strong>تلف أو ضياع السجلات السريرية:</strong> صعوبة العثور على تاريخ المريض عند حضوره المفاجئ، أو نسيان التحسسات الدوائية السابقة.</li>
            <li><strong>تضارب المواعيد والانتظار الطويل:</strong> حجز مواعيد متعددة في نفس الوقت أو عدم وضوح أولوية الدخول إلى غرفة الكشف.</li>
            <li><strong>صعوبة توثيق خطط العلاج:</strong> غياب مخطط مرئي للأسنان يبين حالة كل سن قبل وبعد العلاج.</li>
            <li><strong>تسرب الإيرادات وعدم انضباط الحسابات:</strong> تراكم الديون غير المحصلة وصعوبة مطابقة تكاليف المعامل والمواد المستهلكة.</li>
          </ul>
          ${B.compareTable}
        </section>

        <section id="s2" class="prose-section">
          <h2>ما الذي يغطيه برنامج إدارة عيادة الأسنان السحابي؟</h2>
          <p>يقوم نظام Dentix على أربعة أركان أساسية تغطي كافة جوانب عمل العيادة:</p>
          <ol class="workflow-steps">
            <li class="step-card">
              <span class="step-badge">01</span>
              <h3>إدارة المرضى والسجل الطبي</h3>
              <p>ملف إلكتروني متكامل يحتوي على التاريخ المرضي، التنبيهات الصحية (مثل السكري أو ضغط الدم)، وصور الأشعة والمرفقات السريرية.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">02</span>
              <h3>جدول المواعيد وقائمة الانتظار</h3>
              <p>متابعة مواعيد اليوم لحظة بلحظة، وتحديث حالة المريض من وصوله وحتى خروجه.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">03</span>
              <h3>مخطط الأسنان وجلسات العلاج</h3>
              <p>تسجيل كل إجراء على السن وسطحه بدقة، مع توثيق تفاصيل حشوات الجذور والتركيبات.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">04</span>
              <h3>الإدارة المالية الدقيقة</h3>
              <p>إصدار فواتير وسندات سداد فورية، وتتبع حسابات المعامل والمصروفات التشغيلية.</p>
            </li>
          </ol>
        </section>

        <section id="s3" class="prose-section">
          <h2>كيف أتابع يوم العيادة من لوحة التحكم؟</h2>
          ${renderGuideFigure({
            src: '/marketing/screens/dashboard-ar.webp',
            width: 1440,
            height: 620,
            alt: 'لوحة معلومات وإحصائيات عيادة الأسنان في Dentix',
            caption: 'لوحة معلومات Dentix — شاشة حقيقية توضح إحصائيات المواعيد، الإيرادات، وحركة العيادة اليومية (بيانات توضيحية افتراضية).',
          })}
        </section>

        <section id="s4" class="prose-section">
          <h2>كيف أنقل عيادتي إلى Dentix؟</h2>
          <p>لا يتطلب التحول الرقمي مع Dentix سوى خطوات بسيطة ومباشرة:</p>
          <ul class="prose-list">
            <li><strong>الخطوة الأولى:</strong> إنشاء حساب عيادتك عبر <a href="/register">صفحة التسجيل</a>.</li>
            <li><strong>الخطوة الثانية:</strong> إعداد قائمة أسعار الخدمات والإجراءات السريرية المتبعة في عيادتك.</li>
            <li><strong>الخطوة الثالثة:</strong> إضافة موظفي العيادة وتحديد صلاحية كل مستخدم (طبيب، استقبال، إدارة).</li>
            <li><strong>الخطوة الرابعة:</strong> البدء في تسجيل المرضى والمواعيد مباشرة من أي متصفح إنترنت.</li>
          </ul>
          <p>اكتشف كيف يساعدك Dentix في تنظيم عيادتك عبر استعراض <a href="/ar/plans">خيارات الاشتراك</a>، أو راجع <a href="/ar/dental-patient-records">دليل إدارة ملفات المرضى إلكترونياً</a> لمعرفة تفاصيل التوثيق السريري ومخطط الأسنان.</p>
        </section>
        ${B.glanceSection}

        ${B.faqSection}
      </div>
      ${renderRelatedGuides('ar', 'dental-clinic-management-software')}
      ${renderCtaBand('ar')}`;

  return renderSubpageLayout({
    lang: 'ar',
    dir: 'rtl',
    canonicalUrl: 'https://www.dentixs.app/ar/dental-clinic-management-software',
    hreflangAr: 'https://www.dentixs.app/ar/dental-clinic-management-software',
    hreflangEn: 'https://www.dentixs.app/en/dental-clinic-management-software',
    hreflangDefault: 'https://www.dentixs.app/ar/dental-clinic-management-software',
    targetLangUrl: '/en/dental-clinic-management-software',
    targetLangText: 'English',
    targetLangAria: 'Switch to English Dental Clinic Management Software guide',
    targetLangCode: 'en',
    title: 'Dentix — دليل برنامج إدارة عيادات الأسنان',
    metaDescription: 'دليل شامل حول برنامج إدارة عيادات الأسنان Dentix: تنظيم ملفات المرضى، جدول المواعيد، مخطط الأسنان السريري، وحسابات العيادة بدقة وكفاءة.',
    activeNav: 'guides',
    kicker: 'دليل تشغيل العيادة',
    heroTitle: 'برنامج إدارة عيادات الأسنان: دليلك لتنظيم العمل السريري والإداري',
    heroLead: 'تتطلب عيادة الأسنان الحديثة تنظيماً دقيقاً يربط بين موظف الاستقبال، المساعد، وطبيب الأسنان في غرفة الكشف. يقدم Dentix حلاً سحابياً شاملاً يُنهي فوضى السجلات الورقية ويوحد إدارة العيادة بالكامل.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
        },
        {
          '@type': 'Article',
          '@id': 'https://www.dentixs.app/ar/dental-clinic-management-software#webpage',
          url: 'https://www.dentixs.app/ar/dental-clinic-management-software',
          headline: 'برنامج إدارة عيادات الأسنان: دليلك لتنظيم العمل السريري والإداري',
          description: 'دليل شامل حول برنامج إدارة عيادات الأسنان Dentix وكيفية تنظيم المواعيد والملفات والحسابات.',
          inLanguage: 'ar',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'إدارة عيادات الأسنان',
    extraStructuredNodes: [
      B.faqNode,
      buildHowToNode({
        id: 'https://www.dentixs.app/ar/dental-clinic-management-software#howto',
        lang: 'ar',
        name: 'خطوات التحول الرقمي في عيادتك',
        steps: [
          'إنشاء حساب عيادتك عبر صفحة التسجيل.',
          'إعداد قائمة أسعار الخدمات والإجراءات السريرية المتبعة في عيادتك.',
          'إضافة موظفي العيادة وتحديد صلاحية كل مستخدم (طبيب، استقبال، إدارة).',
          'البدء في تسجيل المرضى والمواعيد مباشرة من أي متصفح إنترنت.',
        ],
      }),
    ],
    contentHtml,
  });
}

function getClinicSoftwareEn() {
  const B = guideBlocks('clinic', 'en', 'https://www.dentixs.app/en/dental-clinic-management-software');
  const contentHtml = `
      <nav class="toc-box" aria-label="Guide sections">
        <span class="toc-label">In this guide:</span>
        <a class="toc-pill" href="#s1">Paper Challenges</a>
        <a class="toc-pill" href="#s2">Core Pillars</a>
        <a class="toc-pill" href="#s3">Dashboard View</a>
        <a class="toc-pill" href="#s4">Onboarding Steps</a>
        ${B.faqPill}
      </nav>

      <div class="prose-card">
        ${B.quick}

        <section id="s1" class="prose-section">
          <h2>What problems does paper-based dental administration cause?</h2>
          <p>Relying on physical paper charts or disconnected spreadsheets creates recurring friction that affects patient retention and practice profitability:</p>
          <ul class="prose-list">
            <li><strong>Misplaced Clinical Folders:</strong> Searching for paper charts when a patient arrives without notice, risking missed medical alerts.</li>
            <li><strong>Scheduling Conflicts & Waiting Room Chaos:</strong> Overlapping bookings, unknown patient arrival times, and delayed doctor handoffs.</li>
            <li><strong>Incomplete Treatment Documentation:</strong> Missing visual tooth charts that clearly delineate existing conditions from proposed procedures.</li>
            <li><strong>Uncollected Balances & Untracked Lab Expenses:</strong> Accumulated patient debts and difficult reconciliation with dental laboratories.</li>
          </ul>
          ${B.compareTable}
        </section>

        <section id="s2" class="prose-section">
          <h2>What does cloud dental clinic software cover?</h2>
          <p>Dentix structures practice workflows across four connected architectural components:</p>
          <ol class="workflow-steps">
            <li class="step-card">
              <span class="step-badge">01</span>
              <h3>Digital Patient Health Records</h3>
              <p>Centralized histories, chronic medical flags, allergies, attachments, and visit timelines.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">02</span>
              <h3>Appointment Queue</h3>
              <p>Real-time operatory schedules tracking booked, arrived, seated, and finished visits.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">03</span>
              <h3>Clinical Dental Charting</h3>
              <p>Visual surface-level diagnostic notes and endodontic canal measurement documentation.</p>
            </li>
            <li class="step-card">
              <span class="step-badge">04</span>
              <h3>Practice Accounting</h3>
              <p>Itemized procedure billing, partial payments, lab debt tracking, and operational overhead logging.</p>
            </li>
          </ol>
        </section>

        <section id="s3" class="prose-section">
          <h2>How can a clinic owner see the day at a glance?</h2>
          ${renderGuideFigure({
            src: '/marketing/screens/dashboard-en.webp',
            width: 1440,
            height: 620,
            alt: 'Dentix dental clinic dashboard showing real operational statistics',
            caption: 'Dentix Dashboard — Real interface screen illustrating appointment queues, revenue statistics, and clinic performance (fictional demonstration data).',
          })}
        </section>

        <section id="s4" class="prose-section">
          <h2>How do I move my clinic to Dentix?</h2>
          <p>Adopting Dentix requires straightforward, non-disruptive steps:</p>
          <ul class="prose-list">
            <li><strong>Step 1:</strong> Create your clinic account on the <a href="/register">Registration page</a>.</li>
            <li><strong>Step 2:</strong> Configure your clinic service price list and procedure catalog.</li>
            <li><strong>Step 3:</strong> Add staff accounts with designated roles (Doctor, Reception, Admin).</li>
            <li><strong>Step 4:</strong> Manage patient check-ins and appointments from any web browser or tablet.</li>
          </ul>
          <p>Explore our options on the <a href="/en/plans">Subscription Plans page</a>, or discover our dedicated guide on <a href="/en/dental-patient-records">Digital Dental Patient Records</a> for in-depth charting details.</p>
        </section>
        ${B.glanceSection}

        ${B.faqSection}
      </div>
      ${renderRelatedGuides('en', 'dental-clinic-management-software')}
      ${renderCtaBand('en')}`;

  return renderSubpageLayout({
    lang: 'en',
    dir: 'ltr',
    canonicalUrl: 'https://www.dentixs.app/en/dental-clinic-management-software',
    hreflangAr: 'https://www.dentixs.app/ar/dental-clinic-management-software',
    hreflangEn: 'https://www.dentixs.app/en/dental-clinic-management-software',
    hreflangDefault: 'https://www.dentixs.app/ar/dental-clinic-management-software',
    targetLangUrl: '/ar/dental-clinic-management-software',
    targetLangText: 'العربية',
    targetLangAria: 'التبديل إلى دليل برنامج إدارة عيادات الأسنان باللغة العربية',
    targetLangCode: 'ar',
    title: 'Dentix — Dental Clinic Management Software Guide',
    metaDescription: 'Complete guide to dental clinic management software: organize patient charts, appointment queues, interactive odontograms, and practice billing with Dentix.',
    activeNav: 'guides',
    kicker: 'Practice Operations Guide',
    heroTitle: 'Dental Clinic Management Software: Complete Practice Workflow Guide',
    heroLead: 'Modern dental practices require seamless coordination between the reception desk, dental assistants, and dentists at the chair. Dentix delivers a unified cloud solution that replaces fragmented paper systems and centralizes clinic operations.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
        },
        {
          '@type': 'Article',
          '@id': 'https://www.dentixs.app/en/dental-clinic-management-software#webpage',
          url: 'https://www.dentixs.app/en/dental-clinic-management-software',
          headline: 'Dental Clinic Management Software: Complete Practice Workflow Guide',
          description: 'Comprehensive guide on cloud dental clinic management software, patient records, charting, and appointments.',
          inLanguage: 'en',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'Dental Clinic Management',
    extraStructuredNodes: [
      B.faqNode,
      buildHowToNode({
        id: 'https://www.dentixs.app/en/dental-clinic-management-software#howto',
        lang: 'en',
        name: 'Steps to Digital Practice Modernization',
        steps: [
          'Create your clinic account on the Registration page.',
          'Configure your clinic service price list and procedure catalog.',
          'Add staff accounts with designated roles (Doctor, Reception, Admin).',
          'Manage patient check-ins and appointments from any web browser or tablet.',
        ],
      }),
    ],
    contentHtml,
  });
}

// 5. CONTENT PAGE 2: DENTAL PATIENT RECORDS MANAGEMENT
function getPatientRecordsAr() {
  const B = guideBlocks('records', 'ar', 'https://www.dentixs.app/ar/dental-patient-records');
  const contentHtml = `
      <nav class="toc-box" aria-label="محتويات الدليل">
        <span class="toc-label">محاور الدليل:</span>
        <a class="toc-pill" href="#s1">السجل الطبي الإلكتروني</a>
        <a class="toc-pill" href="#s2">مخطط الأسنان (Odontogram)</a>
        <a class="toc-pill" href="#s3">حسابات المريض والمدفوعات</a>
        <a class="toc-pill" href="#s4">الخصوصية وعزل البيانات</a>
        ${B.faqPill}
      </nav>

      <div class="prose-card">
        ${B.quick}

        <section id="s1" class="prose-section">
          <h2>ماذا يتضمن السجل الطبي الإلكتروني لمريض الأسنان؟</h2>
          <p>يتطلب علاج الأسنان دقة متناهية وتتبعاً دقيقاً لتاريخ العلاجات السابقة لكل سن. يحقق الملف الإلكتروني في Dentix أعلى معايير الجودة السريرية من خلال:</p>
          <ul class="prose-list">
            <li><strong>التنبيهات الصحية والتاريخ الطبي:</strong> تسجيل الأمراض المزمنة (القلب، السكري، ضغط الدم) وأية حساسية تجاه الأدوية والمخدر الموضعي لتنبيه الطبيب فور فتح الملف.</li>
            <li><strong>توثيق تسلسل الزيارات:</strong> تدوين ملاحظات الطبيب في كل جلسة مع تسجيل التاريخ والوقت واسم الطبيب المعالج.</li>
            <li><strong>حفظ صور الأشعة والمرفقات:</strong> ربط الأشعة السينية (Periapical / Panoramic) بملف المريض للرجوع إليها في أي وقت.</li>
          </ul>
          ${B.fileTable}
          ${B.whoNote}
        </section>

        <section id="s2" class="prose-section">
          <h2>كيف يعمل مخطط الأسنان (Odontogram) في Dentix؟</h2>
          <p>يقدم Dentix مخططاً بيانياً تفاعلياً لأسنان البالغين والأطفال، يتيح لطبيب الأسنان:</p>
          <ul class="prose-list">
            <li>فحص وتحديد حالة كل سن وأسطحه المختلفة (Mesial, Distal, Occlusal, Buccal, Lingual).</li>
            <li>تمييز الإجراءات السابقة (مثل الحشوات القائمة، التيجان، الأسنان المفقودة).</li>
            <li>إدراج خطط العلاج المستقبلية وتحديد أولوياتها وفق رغبة المريض والميزانية المحددة.</li>
            <li>متابعة جلسات علاج الجذور (Endodontics) وتوثيق قياسات أطوال القنوات وحجم المبارد ونسبة الاستدقاق (Taper).</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/chart-ar.webp',
            width: 1440,
            height: 1000,
            alt: 'مخطط الأسنان السريري التفاعلي في برنامج Dentix',
            caption: 'مخطط الأسنان السريري في Dentix — تسجيل التشخيص وحالة الأسنان لكل سطح بدقة متناهية (بيانات توضيحية افتراضية).',
          })}
          ${B.adaNote}
        </section>

        <section id="s3" class="prose-section">
          <h2>كيف يتتبع Dentix حساب المريض ومدفوعاته؟</h2>
          <p>يرتبط كل إجراء يتم توثيقه في المخطط مباشرة بالحساب المالي للمريض، مما يمنع نسيان إضافة أية تكلفة علاجية:</p>
          <ul class="prose-list">
            <li><strong>كشف حساب تفصيلي:</strong> عرض إجمالي تكلفة خطة العلاج، الخصومات الممنوحة، المبالغ المسددة، والمتبقي.</li>
            <li><strong>سندات قبض فورية:</strong> توثيق طرق الدفع (نقدي، تحويل بنكي، إلكتروني) وطباعة إيصال السداد للمريض.</li>
            <li><strong>تكامل سلس مع الاستقبال:</strong> يتيح لموظف الاستقبال معرفة المبلغ المطلوب تحصيله بدقة بمجرد خروج المريض من غرفة الكشف.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/patients-ar.webp',
            width: 1440,
            height: 1000,
            alt: 'قائمة وسجلات ملفات المرضى في Dentix',
            caption: 'سجل ملفات المرضى في Dentix — بحث سريع والوصول الفوري للملف الشامل والمواعيد السابقة (بيانات توضيحية افتراضية).',
          })}
        </section>

        <section id="s4" class="prose-section">
          <h2>كيف تُحفظ سرية بيانات المرضى؟</h2>
          <p>تخضع كافة السجلات الطبية في Dentix لحماية مشددة وفق أفضل معايير الأمان وعزل البيانات بين العيادات. للاطلاع على تدابير الأمان التفصيلية، يمكنك قراءة <a href="/ar/privacy">سياسة الخصوصية وأمن البيانات</a> أو استعراض <a href="/ar/appointments-finance">دليل تنظيم المواعيد وحسابات العيادة</a>.</p>
        </section>
        ${B.faqSection}
      </div>
      ${renderRelatedGuides('ar', 'dental-patient-records')}
      ${renderCtaBand('ar')}`;

  return renderSubpageLayout({
    lang: 'ar',
    dir: 'rtl',
    canonicalUrl: 'https://www.dentixs.app/ar/dental-patient-records',
    hreflangAr: 'https://www.dentixs.app/ar/dental-patient-records',
    hreflangEn: 'https://www.dentixs.app/en/dental-patient-records',
    hreflangDefault: 'https://www.dentixs.app/ar/dental-patient-records',
    targetLangUrl: '/en/dental-patient-records',
    targetLangText: 'English',
    targetLangAria: 'Switch to English Dental Patient Records guide',
    targetLangCode: 'en',
    title: 'Dentix — إدارة ملفات مرضى الأسنان إلكترونيًا وسجلات العلاج',
    metaDescription: 'دليل شامل حول إدارة ملفات مرضى الأسنان إلكترونياً في Dentix: السجل الطبي، مخطط الأسنان السريري، جلسات علاج الجذور، وحسابات المريض.',
    activeNav: 'guides',
    kicker: 'التوثيق السريري',
    heroTitle: 'إدارة ملفات مرضى الأسنان إلكترونيًا وسجلات العلاج',
    heroLead: 'يمثل ملف المريض قلب العمل الإكلينيكي في عيادة الأسنان. يوفر Dentix ملفاً طبياً إلكترونياً شاملاً يجمع بين التاريخ الصحي للمريض، مخطط الأسنان التفاعلي (Odontogram)، وتوثيق كل جلسة علاجية بدقة متناهية.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
        },
        {
          '@type': 'Article',
          '@id': 'https://www.dentixs.app/ar/dental-patient-records#webpage',
          url: 'https://www.dentixs.app/ar/dental-patient-records',
          headline: 'إدارة ملفات مرضى الأسنان إلكترونيًا وسجلات العلاج',
          description: 'دليل إدارة ملفات مرضى الأسنان والسجلات الطبية ومخطط الأسنان السريري مع Dentix.',
          inLanguage: 'ar',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'ملفات المرضى ومخطط الأسنان',
    extraStructuredNodes: [B.faqNode],
    contentHtml,
  });
}

function getPatientRecordsEn() {
  const B = guideBlocks('records', 'en', 'https://www.dentixs.app/en/dental-patient-records');
  const contentHtml = `
      <nav class="toc-box" aria-label="Guide sections">
        <span class="toc-label">In this guide:</span>
        <a class="toc-pill" href="#s1">Electronic Records</a>
        <a class="toc-pill" href="#s2">Dental Charting</a>
        <a class="toc-pill" href="#s3">Patient Ledger</a>
        <a class="toc-pill" href="#s4">Data Security</a>
        ${B.faqPill}
      </nav>

      <div class="prose-card">
        ${B.quick}

        <section id="s1" class="prose-section">
          <h2>What does an electronic dental record include?</h2>
          <p>Dental treatments require millimeter-level precision and reliable historical documentation across multi-visit treatment plans. Dentix elevates clinical care standards by providing:</p>
          <ul class="prose-list">
            <li><strong>Medical Alert & Allergy Flags:</strong> Instant visibility of chronic conditions (cardiovascular issues, diabetes, hypertension) and drug/latex allergies upon opening any chart.</li>
            <li><strong>Chronological Clinical Visit Notes:</strong> Systematic documentation of clinical procedures, practitioner notes, and visit timestamps.</li>
            <li><strong>Diagnostic Radiograph & Document Storage:</strong> Direct attachment of periapical, panoramic, and bitewing X-rays alongside patient profiles.</li>
          </ul>
          ${B.fileTable}
          ${B.whoNote}
        </section>

        <section id="s2" class="prose-section">
          <h2>How does dental charting (odontogram) work in Dentix?</h2>
          <p>Dentix features an intuitive visual odontogram covering adult and pediatric dental anatomy, empowering clinicians to:</p>
          <ul class="prose-list">
            <li>Examine and record conditions across individual tooth surfaces (Mesial, Distal, Occlusal, Buccal, Lingual).</li>
            <li>Differentiate pre-existing restorations, crowns, implants, and missing teeth from proposed treatments.</li>
            <li>Structure phased treatment plans matching patient urgency and financial capabilities.</li>
            <li>Document complex endodontic care sessions including working lengths, MAF file sizes, and taper measurements per canal.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/chart-en.webp',
            width: 1440,
            height: 1000,
            alt: 'Interactive dental chart and odontogram in Dentix software',
            caption: 'Dentix Odontogram — Visual surface-level diagnostic charting and procedure planning (fictional demonstration data).',
          })}
          ${B.adaNote}
        </section>

        <section id="s3" class="prose-section">
          <h2>How does the patient ledger track payments?</h2>
          <p>Every clinical procedure scheduled or completed in the dental chart directly updates the patient's financial balance:</p>
          <ul class="prose-list">
            <li><strong>Transparent Ledger Balances:</strong> Real-time overview of treatment plan totals, discounts, settled payments, and remaining credit/debit balances.</li>
            <li><strong>Itemized Payment Receipts:</strong> Immediate generation of receipts with multiple payment methods (cash, card, bank transfer).</li>
            <li><strong>Reception Desk Alignment:</strong> Front-desk staff immediately see what to collect when the patient leaves the operatory room.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/patients-en.webp',
            width: 1440,
            height: 1000,
            alt: 'Patient records search and profile in Dentix',
            caption: 'Dentix Patient Directory — Instant search, profile access, and comprehensive visit history (fictional demonstration data).',
          })}
        </section>

        <section id="s4" class="prose-section">
          <h2>How is patient data kept confidential?</h2>
          <p>All clinical records in Dentix are safeguarded with strict tenant isolation and modern encryption. For detailed technical protections, read our <a href="/en/privacy">Privacy & Data Security Policy</a>, or review our guide on <a href="/en/appointments-finance">Appointment Scheduling & Clinic Finance</a>.</p>
        </section>
        ${B.faqSection}
      </div>
      ${renderRelatedGuides('en', 'dental-patient-records')}
      ${renderCtaBand('en')}`;

  return renderSubpageLayout({
    lang: 'en',
    dir: 'ltr',
    canonicalUrl: 'https://www.dentixs.app/en/dental-patient-records',
    hreflangAr: 'https://www.dentixs.app/ar/dental-patient-records',
    hreflangEn: 'https://www.dentixs.app/en/dental-patient-records',
    hreflangDefault: 'https://www.dentixs.app/ar/dental-patient-records',
    targetLangUrl: '/ar/dental-patient-records',
    targetLangText: 'العربية',
    targetLangAria: 'التبديل إلى دليل ملفات مرضى الأسنان باللغة العربية',
    targetLangCode: 'ar',
    title: 'Dentix — Dental Patient Records & Charting Guide',
    metaDescription: 'Complete guide to digital dental patient records: secure medical history, interactive odontogram charting, endodontic sessions, and patient ledger balances.',
    activeNav: 'guides',
    kicker: 'Clinical Documentation',
    heroTitle: 'Dental Patient Records Management: Secure Digital Charts & History',
    heroLead: 'The patient health record is the clinical core of every dental practice. Dentix delivers a secure electronic dental record (EDR) that integrates comprehensive medical histories, interactive odontograms, and detailed session progress into a single streamlined system.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
        },
        {
          '@type': 'Article',
          '@id': 'https://www.dentixs.app/en/dental-patient-records#webpage',
          url: 'https://www.dentixs.app/en/dental-patient-records',
          headline: 'Dental Patient Records Management: Secure Digital Charts & History',
          description: 'Comprehensive guide on managing digital dental patient records, charts, and medical history with Dentix.',
          inLanguage: 'en',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'Patient Records & Charting',
    extraStructuredNodes: [B.faqNode],
    contentHtml,
  });
}

// 6. CONTENT PAGE 3: APPOINTMENTS & CLINIC FINANCE
function getAppointmentsFinanceAr() {
  const B = guideBlocks('appointments', 'ar', 'https://www.dentixs.app/ar/appointments-finance');
  const contentHtml = `
      <nav class="toc-box" aria-label="محتويات الدليل">
        <span class="toc-label">محاور الدليل:</span>
        <a class="toc-pill" href="#s1">جدول المواعيد والانتظار</a>
        <a class="toc-pill" href="#s2">الإدارة المالية والمعامل</a>
        <a class="toc-pill" href="#s3">لوحة التقارير</a>
        <a class="toc-pill" href="#s4">البدء مع Dentix</a>
        ${B.faqPill}
      </nav>

      <div class="prose-card">
        ${B.quick}

        <section id="s1" class="prose-section">
          <h2>كيف يدير Dentix المواعيد وقائمة الانتظار؟</h2>
          <p>يساعد جدول مواعيد Dentix على تقليل أوقات الانتظار ومنع التضارب بين غرف الكشف وأطباء العيادة:</p>
          <ul class="prose-list">
            <li><strong>تتبع حالات الحجز الحية:</strong> يوضح الجدول حالة كل مريض (محجوز، تم التأكيد، حضر إلى الاستقبال، داخل غرفة العلاج، انتهت الزيارة، أو ملغي).</li>
            <li><strong>قائمة الانتظار السريعة:</strong> تنظيم ترتيب دخول المرضى إلى العيادة ومنع تكدس صالة الاستقبال.</li>
            <li><strong>قائمة المتابعة والجلسات القادمة:</strong> حصر المرضى الذين يحتاجون إلى جلسات تالية لحشو العصب أو مقاسات التركيبات وإعادة جدولتها بسهولة.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/appointments-ar.webp',
            width: 1440,
            height: 1000,
            alt: 'جدول المواعيد الأسبوعي وقائمة الانتظار في Dentix',
            caption: 'جدول المواعيد في Dentix — متابعة الحجوزات وتحديث حالة المريض لحظياً بين الاستقبال وغرفة الكشف (بيانات توضيحية افتراضية).',
          })}
        </section>

        <section id="s2" class="prose-section">
          <h2>كيف يدير Dentix مالية العيادة وتكاليف المعامل؟</h2>
          <p>تختلف مالية عيادات الأسنان عن الأنشطة الأخرى لاشتمالها على فترات علاج طويلة وتكاليف معامل خارجية ومواد باهظة الثمن. يوفر Dentix رقابة مالية دقيقة من خلال:</p>
          <ul class="prose-list">
            <li><strong>فواتير العلاج وسندات القبض:</strong> إصدار فواتير واضحة تبين تفاصيل الخدمات الطبية المقدمة والمبالغ المدفوعة.</li>
            <li><strong>أرصدة المرضى والمديونيات:</strong> معرفة المبالغ المتبقية على المرضى بدقة، مما يساعد الاستقبال على تحصيل المستحقات في كل زيارة.</li>
            <li><strong>متابعة تكاليف ومعامل الأسنان:</strong> تسجيل طلبات المعامل (التركيبات، التيجان، التقويم) وتكاليفها وحساب ديون المعامل بدقة لمنع التداخل المالي.</li>
            <li><strong>مصروفات العيادة التشغيلية:</strong> تدوين بنود الصرف اليومية (مواد الحشو، التعقيم، الإيجار، الفواتير) لمقارنة الإيرادات بالمصروفات.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/finance-ar.webp',
            width: 1440,
            height: 1000,
            alt: 'شاشة الإدارة المالية وتحصيلات العيادة ونسب الأطباء في Dentix',
            caption: 'الإدارة المالية في Dentix — متابعة التحصيلات، المصروفات، ومستحقات كل طبيب بالأرقام الفعلية (بيانات توضيحية افتراضية).',
          })}
          ${B.financeTable}
        </section>

        <section id="s3" class="prose-section">
          <h2>ما التقارير التي يوفرها Dentix؟</h2>
          <p>يوفر النظام تقارير تلخص أداء العيادة، بما في ذلك:</p>
          <ul class="prose-list">
            <li>إجمالي الإيرادات المحصلة حسب وسيلة الدفع (نقدي، تحويل، بطاقة).</li>
            <li>صافي الدخل بعد خصم المصروفات التشغيلية ومستحقات المعامل.</li>
            <li>قوائم المواعيد اليومية وحالة كل زيارة.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/dashboard-ar.webp',
            width: 1440,
            height: 620,
            alt: 'لوحة تقارير المواعيد والإيرادات المالية في Dentix',
            caption: 'Dentix — متابعة الإيرادات وحالات المواعيد اليومية بوضوح تام لاتخاذ القرارات الإدارية المناسبة (بيانات توضيحية افتراضية).',
          })}
        </section>

        <section id="s4" class="prose-section">
          <h2>ابدأ بتنظيم مواعيد وحسابات عيادتك</h2>
          <p>انضم إلى عيادات الأسنان التي تنظم عملياتها اليومية مع Dentix. يمكنك البدء عبر <a href="/register">إنشاء حساب عيادة</a>، أو الاطلاع على <a href="/ar/plans">خيارات الاشتراك</a>، أو التواصل معنا عبر <a href="/ar/contact">صفحة الدعم والمبيعات</a>.</p>
        </section>
        ${B.faqSection}
      </div>
      ${renderRelatedGuides('ar', 'appointments-finance')}
      ${renderCtaBand('ar')}`;

  return renderSubpageLayout({
    lang: 'ar',
    dir: 'rtl',
    canonicalUrl: 'https://www.dentixs.app/ar/appointments-finance',
    hreflangAr: 'https://www.dentixs.app/ar/appointments-finance',
    hreflangEn: 'https://www.dentixs.app/en/appointments-finance',
    hreflangDefault: 'https://www.dentixs.app/ar/appointments-finance',
    targetLangUrl: '/en/appointments-finance',
    targetLangText: 'English',
    targetLangAria: 'Switch to English Appointments & Finance guide',
    targetLangCode: 'en',
    title: 'Dentix — تنظيم مواعيد عيادة الأسنان وإدارة حساباتها',
    metaDescription: 'دليل عملي حول تنظيم جدول مواعيد عيادات الأسنان، إدارة قائمة الانتظار، تحصيل الفواتير، ومتابعة مصاريف المعامل مع Dentix.',
    activeNav: 'guides',
    kicker: 'الجدول والمالية',
    heroTitle: 'تنظيم مواعيد عيادة الأسنان وإدارة حساباتها ومصاريفها',
    heroLead: 'يعتمد نجاح عيادة الأسنان على التوازن بين الانضباط السريري والكفاءة التشغيلية والمالية. يقدم Dentix أدوات متكاملة لإدارة جدول المواعيد اليومي، وقوائم المتابعة، والتقارير المالية الدقيقة التي تبين صافي حركة العيادة.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
        },
        {
          '@type': 'Article',
          '@id': 'https://www.dentixs.app/ar/appointments-finance#webpage',
          url: 'https://www.dentixs.app/ar/appointments-finance',
          headline: 'تنظيم مواعيد عيادة الأسنان وإدارة حساباتها ومصاريفها',
          description: 'دليل إدارة مواعيد عيادة الأسنان، قائمة الانتظار، فواتير العلاج، وتكاليف المعامل مع Dentix.',
          inLanguage: 'ar',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'المواعيد والحسابات',
    extraStructuredNodes: [B.faqNode],
    contentHtml,
  });
}

function getAppointmentsFinanceEn() {
  const B = guideBlocks('appointments', 'en', 'https://www.dentixs.app/en/appointments-finance');
  const contentHtml = `
      <nav class="toc-box" aria-label="Guide sections">
        <span class="toc-label">In this guide:</span>
        <a class="toc-pill" href="#s1">Appointment Book</a>
        <a class="toc-pill" href="#s2">Financial Controls</a>
        <a class="toc-pill" href="#s3">Summary Reports</a>
        <a class="toc-pill" href="#s4">Get Started</a>
        ${B.faqPill}
      </nav>

      <div class="prose-card">
        ${B.quick}

        <section id="s1" class="prose-section">
          <h2>How does Dentix manage appointments and the waiting queue?</h2>
          <p>Dentix appointment scheduling reduces patient wait times and helps coordinate appointments between the reception desk and dentists:</p>
          <ul class="prose-list">
            <li><strong>Live Appointment Statuses:</strong> Track each visit status in real time (Scheduled, Confirmed, Arrived/Waiting, In Chair, Completed, Cancelled).</li>
            <li><strong>Front-Desk Waiting Queue:</strong> Direct visibility of seated patients to maintain orderly, timely patient transitions.</li>
            <li><strong>Recall & Multi-Visit Follow-Up Queues:</strong> Review follow-up requests and schedule the next visit for treatments that need more than one session.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/appointments-en.webp',
            width: 1440,
            height: 1000,
            alt: 'Dentix weekly appointment calendar and waiting queue',
            caption: 'Dentix Appointments — Coordinate reception check-ins and operatory schedules in real time (fictional demonstration data).',
          })}
        </section>

        <section id="s2" class="prose-section">
          <h2>How does Dentix handle clinic finances and lab costs?</h2>
          <p>Dental finances require specialized accounting to handle multi-stage clinical treatments, external lab fees, and consumable material costs:</p>
          <ul class="prose-list">
            <li><strong>Procedure Invoicing & Payment Receipts:</strong> Immediate generation of itemized receipts detailing treatments rendered and amounts received.</li>
            <li><strong>Outstanding Patient Balances:</strong> Accurate ledger tracking of remaining patient debt, facilitating prompt collection upon each visit.</li>
            <li><strong>Dental Lab Order & Cost Reconciliation:</strong> Track laboratory orders (crowns, bridges, prosthetics) and log technician dues to prevent financial discrepancies.</li>
            <li><strong>Clinic Operational Overhead Logging:</strong> Document daily expenses (disposables, sterilization materials, rent, utilities) for transparent net margin calculations.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/finance-en.webp',
            width: 1440,
            height: 1000,
            alt: 'Dentix finance billing, expenses, and doctor commissions view',
            caption: 'Dentix Finance & Billing — Monitor collected payments, outstanding balances, and clinic expenses (fictional demonstration data).',
          })}
          ${B.financeTable}
        </section>

        <section id="s3" class="prose-section">
          <h2>What reports does Dentix provide?</h2>
          <p>The platform compiles regular management summaries, including:</p>
          <ul class="prose-list">
            <li>Total revenue collections categorized by payment method (cash, card, bank transfer).</li>
            <li>Net practice income after deducting clinic operating expenses and technician costs.</li>
            <li>Daily appointment lists and the current status of each visit.</li>
          </ul>
          ${renderGuideFigure({
            src: '/marketing/screens/dashboard-en.webp',
            width: 1440,
            height: 620,
            alt: 'Dentix financial reporting and appointment dashboard',
            caption: 'Dentix Management Dashboard — Track revenue streams, appointment volumes, and clinic expenses with ease (fictional demonstration data).',
          })}
        </section>

        <section id="s4" class="prose-section">
          <h2>Take Control of Your Clinic Today</h2>
          <p>Join dental practices organizing their workflows with Dentix. Start immediately by <a href="/register">Creating a Clinic Account</a>, review our <a href="/en/plans">Subscription Plans</a>, or reach out on our <a href="/en/contact">Contact & Support page</a>.</p>
        </section>
        ${B.faqSection}
      </div>
      ${renderRelatedGuides('en', 'appointments-finance')}
      ${renderCtaBand('en')}`;

  return renderSubpageLayout({
    lang: 'en',
    dir: 'ltr',
    canonicalUrl: 'https://www.dentixs.app/en/appointments-finance',
    hreflangAr: 'https://www.dentixs.app/ar/appointments-finance',
    hreflangEn: 'https://www.dentixs.app/en/appointments-finance',
    hreflangDefault: 'https://www.dentixs.app/ar/appointments-finance',
    targetLangUrl: '/ar/appointments-finance',
    targetLangText: 'العربية',
    targetLangAria: 'التبديل إلى دليل المواعيد والحسابات باللغة العربية',
    targetLangCode: 'ar',
    title: 'Dentix — Dental Appointments & Clinic Finance Guide',
    metaDescription: 'Practical guide to managing dental clinic appointments, waiting queues, procedure billing, and lab expenses with Dentix cloud software.',
    activeNav: 'guides',
    kicker: 'Scheduling & Finance',
    heroTitle: 'Dental Appointments & Clinic Financial Management',
    heroLead: 'Practice success depends on clinical excellence paired with reliable operational efficiency and clear financial tracking. Dentix provides comprehensive tools to manage daily bookings, recall workflows, patient invoices, and clinic expense ledgers.',
    structuredData: {
      '@context': 'https://schema.org',
      '@graph': [
        {
          '@type': 'Organization',
          '@id': 'https://www.dentixs.app/#organization',
          name: 'Dentix',
          url: 'https://www.dentixs.app',
          logo: 'https://www.dentixs.app/logo.webp',
        },
        {
          '@type': 'Article',
          '@id': 'https://www.dentixs.app/en/appointments-finance#webpage',
          url: 'https://www.dentixs.app/en/appointments-finance',
          headline: 'Dental Appointments & Clinic Financial Management',
          description: 'Comprehensive guide on dental clinic appointments, queues, invoices, and lab expense tracking.',
          inLanguage: 'en',
          isPartOf: {
            '@type': 'WebSite',
            '@id': 'https://www.dentixs.app/#website',
            url: 'https://www.dentixs.app',
            name: 'Dentix',
          },
        },
      ],
    },
    breadcrumbName: 'Appointments & Finance',
    extraStructuredNodes: [B.faqNode],
    contentHtml,
  });
}

export const renderBaseLayout = renderSubpageLayout;

export function generateAllContentPages(outputBaseDir = null) {
  const baseDir = outputBaseDir || path.join(frontendRoot, 'public');

  const pages = [
    { path: 'ar/about/index.html', html: getAboutAr() },
    { path: 'en/about/index.html', html: getAboutEn() },
    { path: 'ar/contact/index.html', html: getContactAr() },
    { path: 'en/contact/index.html', html: getContactEn() },
    { path: 'ar/plans/index.html', html: getPlans('ar') },
    { path: 'en/plans/index.html', html: getPlans('en') },
    { path: 'ar/dental-clinic-management-software/index.html', html: getClinicSoftwareAr() },
    { path: 'en/dental-clinic-management-software/index.html', html: getClinicSoftwareEn() },
    { path: 'ar/dental-patient-records/index.html', html: getPatientRecordsAr() },
    { path: 'en/dental-patient-records/index.html', html: getPatientRecordsEn() },
    { path: 'ar/appointments-finance/index.html', html: getAppointmentsFinanceAr() },
    { path: 'en/appointments-finance/index.html', html: getAppointmentsFinanceEn() },
    ...buildGeoStandalonePages({
      renderSubpageLayout,
      renderGuideFigure,
      renderRelatedGuides,
      renderCtaBand,
    }),
  ];

  for (const p of pages) {
    const fullPath = path.join(baseDir, p.path);
    mkdirSync(path.dirname(fullPath), { recursive: true });
    writeFileSync(fullPath, p.html.replace(/[ \t]+$/gm, ''), 'utf8');
    console.log(`[generate-content-pages] Wrote ${p.path}`);
  }
}

const isCli = process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1]);
if (isCli) {
  generateAllContentPages(process.argv[2]);
}
