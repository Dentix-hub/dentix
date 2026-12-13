/**
 * seo-shared.mjs
 * Single source of truth for Dentix public-page structured data (JSON-LD)
 * used by the static page generators and verified against the hand-written
 * landing pages (public/ar/index.html, public/en/index.html) by tests.
 *
 * Guarantees (see src/tests/marketingStatic.test.js):
 * - Only verified facts: no aggregateRating, offers, priceRange, legalName.
 * - sameAs lists only profiles that are confirmed to exist.
 * - Article author/publisher is the Dentix organization (no invented people).
 */

export const ORIGIN = 'https://www.dentixs.app';
export const ORGANIZATION_ID = `${ORIGIN}/#organization`;
export const WEBSITE_ID = `${ORIGIN}/#website`;
export const LOGO_URL = `${ORIGIN}/logo.webp`;

export const SUPPORT_EMAIL = 'support@dentixs.app';
export const SUPPORT_PHONE = '+201010285288';

// Only confirmed, existing profiles. Add new profiles here once they are live.
export const SAME_AS = [
  'https://www.facebook.com/profile.php?id=61586735714862',
  'https://www.instagram.com/dentix_eg/',
  'https://www.youtube.com/playlist?list=PLZuw61AKifXQ',
];

// Real publication history (first commit of the public guide pages) and the
// date of the latest substantive change. Bump `modified` when guide content,
// not just markup, changes. Also used for sitemap <lastmod>.
export const PAGE_DATES = {
  published: '2026-11-03',
  modified: '2026-12-10',
};

export const GEO_EXPANSION_DATE = '2026-12-13';

const ORG_COPY = {
  en: {
    description:
      'Dentix is cloud-based dental clinic management software with Arabic and English support: patient records, appointments, dental charting and clinic finances.',
    disambiguatingDescription:
      'Dentix is an independent product and is not affiliated with Dentrix (Henry Schein One).',
    homeName: 'Home',
  },
  ar: {
    description:
      'Dentix نظام سحابي لإدارة عيادات الأسنان بالعربية والإنجليزية: ملفات المرضى، المواعيد، مخطط الأسنان، وحسابات العيادة.',
    disambiguatingDescription:
      'Dentix منتج مستقل وغير تابع لـ Dentrix (Henry Schein One).',
    homeName: 'الرئيسية',
  },
};

export function buildOrganizationNode(lang = 'en') {
  const copy = ORG_COPY[lang] || ORG_COPY.en;
  return {
    '@type': 'Organization',
    '@id': ORGANIZATION_ID,
    name: 'Dentix',
    alternateName: 'Dentix Dental Clinic Management Software',
    url: ORIGIN,
    logo: LOGO_URL,
    description: copy.description,
    disambiguatingDescription: copy.disambiguatingDescription,
    contactPoint: {
      '@type': 'ContactPoint',
      contactType: 'customer support',
      email: SUPPORT_EMAIL,
      telephone: SUPPORT_PHONE,
      availableLanguage: ['ar', 'en'],
    },
    sameAs: [...SAME_AS],
  };
}

export function buildOrganizationReference() {
  return { '@type': 'Organization', '@id': ORGANIZATION_ID, name: 'Dentix' };
}

export function buildBreadcrumbNode({ lang, canonicalUrl, breadcrumbName }) {
  const copy = ORG_COPY[lang] || ORG_COPY.en;
  return {
    '@type': 'BreadcrumbList',
    '@id': `${canonicalUrl}#breadcrumb`,
    itemListElement: [
      { '@type': 'ListItem', position: 1, name: copy.homeName, item: `${ORIGIN}/${lang}` },
      { '@type': 'ListItem', position: 2, name: breadcrumbName, item: canonicalUrl },
    ],
  };
}

export function buildSpeakable() {
  return {
    '@type': 'SpeakableSpecification',
    cssSelector: ['h1.page-title', 'p.page-lead'],
  };
}

export function buildFaqNode({ id, lang, items }) {
  return {
    '@type': 'FAQPage',
    '@id': id,
    inLanguage: lang,
    mainEntity: items.map(({ question, answer }) => ({
      '@type': 'Question',
      name: question,
      acceptedAnswer: { '@type': 'Answer', text: answer },
    })),
  };
}

export function buildHowToNode({ id, lang, name, steps }) {
  return {
    '@type': 'HowTo',
    '@id': id,
    inLanguage: lang,
    name,
    step: steps.map((text, index) => ({
      '@type': 'HowToStep',
      position: index + 1,
      name: text,
      text,
    })),
  };
}

export function formatDisplayDate(isoDate, lang) {
  const locale = lang === 'ar' ? 'ar-EG-u-nu-latn' : 'en-US';
  return new Intl.DateTimeFormat(locale, {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(`${isoDate}T00:00:00Z`));
}

export function isArticlePage(structuredData) {
  return (structuredData?.['@graph'] || []).some((node) => node['@type'] === 'Article');
}

/**
 * Normalises a generated sub-page graph:
 * - swaps the minimal Organization for the canonical full one
 * - enriches Article nodes with author, publisher, dates and speakable
 * - appends BreadcrumbList and any page-specific nodes (FAQPage, HowTo)
 */
export function enrichSubpageStructuredData(
  structuredData,
  { lang, canonicalUrl, breadcrumbName, extraNodes = [], datePublished = PAGE_DATES.published, dateModified = PAGE_DATES.modified },
) {
  const graph = (structuredData?.['@graph'] || []).map((node) => {
    if (node['@type'] === 'Organization') return buildOrganizationNode(lang);
    if (node['@type'] === 'Article') {
      return {
        ...node,
        author: buildOrganizationReference(),
        publisher: buildOrganizationReference(),
        datePublished,
        dateModified,
        mainEntityOfPage: canonicalUrl,
        speakable: buildSpeakable(),
      };
    }
    return node;
  });

  if (!graph.some((node) => node['@type'] === 'Organization')) {
    graph.unshift(buildOrganizationNode(lang));
  }
  graph.push(buildBreadcrumbNode({ lang, canonicalUrl, breadcrumbName }));
  graph.push(...extraNodes);

  return { ...structuredData, '@graph': graph };
}
