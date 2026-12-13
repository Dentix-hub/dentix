#!/usr/bin/env node
/**
 * generate-legal-pages.mjs
 * Generates static HTML pages for Privacy Policy and Terms of Service in both
 * Arabic and English directly from the authoritative translation source:
 * frontend/src/locales/{ar,en}/translation.json.
 *
 * Guarantees:
 * - Single source of truth (zero duplicate manual legal text).
 * - Exact wording and structure preserved.
 * - Semantic HTML, accessible headings, responsive Clinical Studio layout.
 * - Proper HTML lang/dir, canonical, reciprocal hreflang, structured data.
 * - Zero executable JavaScript.
 */

import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { escapeHtml, renderSubpageLayout } from './generate-content-pages.mjs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const frontendRoot = path.resolve(__dirname, '..');

function loadLocales() {
  const arPath = path.join(frontendRoot, 'src/locales/ar/translation.json');
  const enPath = path.join(frontendRoot, 'src/locales/en/translation.json');

  const ar = JSON.parse(readFileSync(arPath, 'utf8'));
  const en = JSON.parse(readFileSync(enPath, 'utf8'));

  return { ar, en };
}

function renderLegalToc(sections, isAr) {
  const sortedKeys = Object.keys(sections || {}).sort((a, b) => Number(a) - Number(b));
  const links = sortedKeys
    .filter((key) => sections[key]?.title)
    .map((key) => `<a class="toc-pill" href="#section-${key}">${escapeHtml(sections[key].title)}</a>`)
    .join('\n        ');
  if (!links) return '';
  return `      <nav class="toc-box" aria-label="${isAr ? 'أقسام الوثيقة' : 'Document sections'}">
        <span class="toc-label">${isAr ? 'أقسام الوثيقة:' : 'Sections:'}</span>
        ${links}
      </nav>\n`;
}

function renderPrivacyBody(data) {
  const sections = data.sections || {};
  let html = '';

  const sortedKeys = Object.keys(sections).sort((a, b) => Number(a) - Number(b));

  for (const key of sortedKeys) {
    const s = sections[key];
    html += `      <section class="prose-section" id="section-${key}">\n`;
    if (s.title) {
      html += `        <h2>${escapeHtml(s.title)}</h2>\n`;
    }
    if (s.intro) {
      html += `        <p>${escapeHtml(s.intro)}</p>\n`;
    }
    if (s.clinic) {
      html += `        <div class="prose-subblock">\n`;
      html += `          <h3>${escapeHtml(s.clinic.title)}</h3>\n`;
      if (Array.isArray(s.clinic.items)) {
        html += `          <ul class="prose-list">\n`;
        for (const item of s.clinic.items) {
          html += `            <li>${escapeHtml(item)}</li>\n`;
        }
        html += `          </ul>\n`;
      }
      html += `        </div>\n`;
    }
    if (s.users) {
      html += `        <div class="prose-subblock">\n`;
      html += `          <h3>${escapeHtml(s.users.title)}</h3>\n`;
      if (Array.isArray(s.users.items)) {
        html += `          <ul class="prose-list">\n`;
        for (const item of s.users.items) {
          html += `            <li>${escapeHtml(item)}</li>\n`;
        }
        html += `          </ul>\n`;
      }
      html += `        </div>\n`;
    }
    if (s.patients) {
      html += `        <div class="prose-subblock">\n`;
      html += `          <h3>${escapeHtml(s.patients.title)}</h3>\n`;
      if (Array.isArray(s.patients.items)) {
        html += `          <ul class="prose-list">\n`;
        for (const item of s.patients.items) {
          html += `            <li>${escapeHtml(item)}</li>\n`;
        }
        html += `          </ul>\n`;
      }
      html += `        </div>\n`;
    }
    if (Array.isArray(s.items)) {
      html += `        <ul class="prose-list">\n`;
      for (const item of s.items) {
        html += `          <li>${escapeHtml(item)}</li>\n`;
      }
      html += `        </ul>\n`;
    }
    if (s.content) {
      html += `        <p>${escapeHtml(s.content)}</p>\n`;
    }
    if (s.alert) {
      html += `        <div class="prose-alert">${escapeHtml(s.alert)}</div>\n`;
    }
    if (s.outro) {
      html += `        <p>${escapeHtml(s.outro)}</p>\n`;
    }
    html += `      </section>\n`;
  }

  return html;
}

function renderTermsBody(data) {
  const sections = data.sections || {};
  let html = '';

  const sortedKeys = Object.keys(sections).sort((a, b) => Number(a) - Number(b));

  for (const key of sortedKeys) {
    const s = sections[key];
    html += `      <section class="prose-section" id="section-${key}">\n`;
    if (s.title) {
      html += `        <h2>${escapeHtml(s.title)}</h2>\n`;
    }
    if (s.intro) {
      html += `        <p>${escapeHtml(s.intro)}</p>\n`;
    }
    if (s.content) {
      html += `        <p>${escapeHtml(s.content)}</p>\n`;
    }
    if (Array.isArray(s.items)) {
      html += `        <ul class="prose-list">\n`;
      for (const item of s.items) {
        html += `          <li>${escapeHtml(item)}</li>\n`;
      }
      html += `        </ul>\n`;
    }
    if (s.outro) {
      html += `        <p>${escapeHtml(s.outro)}</p>\n`;
    }
    html += `      </section>\n`;
  }

  return html;
}

function generateLegalHtml({
  lang,
  dir,
  pageType, // 'privacy' | 'terms'
  data,
  pageTitle,
  metaDescription,
  canonicalUrl,
  hreflangAr,
  hreflangEn,
  hreflangDefault,
  targetLangUrl,
  targetLangText,
  targetLangAria,
  targetLangCode,
}) {
  const isAr = lang === 'ar';
  const homeUrl = isAr ? '/ar' : '/en';
  const breadcrumbName = isAr
    ? (pageType === 'privacy' ? 'سياسة الخصوصية' : 'الشروط والأحكام')
    : (pageType === 'privacy' ? 'Privacy Policy' : 'Terms of Service');
  const homeBreadcrumb = isAr ? 'الرئيسية' : 'Home';

  const bodyContent = pageType === 'privacy'
    ? renderPrivacyBody(data)
    : renderTermsBody(data);

  const tocHtml = renderLegalToc(data.sections, isAr);
  const contentHtml = `${tocHtml}      <article class="legal-article">\n${bodyContent}      </article>`;

  const structuredData = {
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
        '@type': 'WebPage',
        '@id': `${canonicalUrl}#webpage`,
        url: canonicalUrl,
        name: pageTitle,
        inLanguage: lang,
        isPartOf: {
          '@type': 'WebSite',
          '@id': 'https://www.dentixs.app/#website',
          url: 'https://www.dentixs.app',
          name: 'Dentix',
        },
        breadcrumb: {
          '@type': 'BreadcrumbList',
          itemListElement: [
            {
              '@type': 'ListItem',
              position: 1,
              name: homeBreadcrumb,
              item: `https://www.dentixs.app${homeUrl}`,
            },
            {
              '@type': 'ListItem',
              position: 2,
              name: breadcrumbName,
              item: canonicalUrl,
            },
          ],
        },
      },
    ],
  };

  return renderSubpageLayout({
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
    title: pageTitle,
    metaDescription,
    structuredData,
    breadcrumbName,
    activeNav: pageType,
    kicker: isAr ? 'وثيقة قانونية' : 'Legal Document',
    heroTitle: data.title,
    heroLead: data.intro,
    heroMeta: data.last_updated,
    contentHtml,
    isLegal: true,
    includeStickyBar: false,
  });
}

export function generateAllLegalPages(outputBaseDir = null) {
  const { ar, en } = loadLocales();
  const baseDir = outputBaseDir || path.join(frontendRoot, 'public');

  const pages = [
    // 1. Arabic Privacy
    {
      filePath: path.join(baseDir, 'ar/privacy/index.html'),
      lang: 'ar',
      dir: 'rtl',
      pageType: 'privacy',
      data: ar.static.privacy,
      pageTitle: 'Dentix — سياسة الخصوصية',
      metaDescription: ar.static.privacy.intro.slice(0, 160),
      canonicalUrl: 'https://www.dentixs.app/ar/privacy',
      hreflangAr: 'https://www.dentixs.app/ar/privacy',
      hreflangEn: 'https://www.dentixs.app/en/privacy',
      hreflangDefault: 'https://www.dentixs.app/ar/privacy',
      targetLangUrl: '/en/privacy',
      targetLangText: 'English',
      targetLangAria: 'Switch to English Privacy Policy',
      targetLangCode: 'en',
    },
    // 2. English Privacy
    {
      filePath: path.join(baseDir, 'en/privacy/index.html'),
      lang: 'en',
      dir: 'ltr',
      pageType: 'privacy',
      data: en.static.privacy,
      pageTitle: 'Dentix — Privacy Policy',
      metaDescription: en.static.privacy.intro.slice(0, 160),
      canonicalUrl: 'https://www.dentixs.app/en/privacy',
      hreflangAr: 'https://www.dentixs.app/ar/privacy',
      hreflangEn: 'https://www.dentixs.app/en/privacy',
      hreflangDefault: 'https://www.dentixs.app/ar/privacy',
      targetLangUrl: '/ar/privacy',
      targetLangText: 'العربية',
      targetLangAria: 'التبديل إلى سياسة الخصوصية باللغة العربية',
      targetLangCode: 'ar',
    },
    // 3. Arabic Terms
    {
      filePath: path.join(baseDir, 'ar/terms/index.html'),
      lang: 'ar',
      dir: 'rtl',
      pageType: 'terms',
      data: ar.static.terms,
      pageTitle: 'Dentix — الشروط والأحكام',
      metaDescription: ar.static.terms.intro.slice(0, 160),
      canonicalUrl: 'https://www.dentixs.app/ar/terms',
      hreflangAr: 'https://www.dentixs.app/ar/terms',
      hreflangEn: 'https://www.dentixs.app/en/terms',
      hreflangDefault: 'https://www.dentixs.app/ar/terms',
      targetLangUrl: '/en/terms',
      targetLangText: 'English',
      targetLangAria: 'Switch to English Terms of Service',
      targetLangCode: 'en',
    },
    // 4. English Terms
    {
      filePath: path.join(baseDir, 'en/terms/index.html'),
      lang: 'en',
      dir: 'ltr',
      pageType: 'terms',
      data: en.static.terms,
      pageTitle: 'Dentix — Terms of Service',
      metaDescription: en.static.terms.intro.slice(0, 160),
      canonicalUrl: 'https://www.dentixs.app/en/terms',
      hreflangAr: 'https://www.dentixs.app/ar/terms',
      hreflangEn: 'https://www.dentixs.app/en/terms',
      hreflangDefault: 'https://www.dentixs.app/ar/terms',
      targetLangUrl: '/ar/terms',
      targetLangText: 'العربية',
      targetLangAria: 'التبديل إلى الشروط والأحكام باللغة العربية',
      targetLangCode: 'ar',
    },
  ];

  for (const page of pages) {
    const dirName = path.dirname(page.filePath);
    mkdirSync(dirName, { recursive: true });
    const html = generateLegalHtml(page);
    writeFileSync(page.filePath, html.replace(/[ \t]+$/gm, ''), 'utf8');
    console.log(`[generate-legal-pages] Wrote ${path.relative(frontendRoot, page.filePath)}`);
  }
}

// Run directly if CLI
const isCli = process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1]);
if (isCli) {
  generateAllLegalPages(process.argv[2]);
}
