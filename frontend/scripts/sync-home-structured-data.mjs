#!/usr/bin/env node
/**
 * sync-home-structured-data.mjs
 * Keeps the JSON-LD block of the hand-written landing pages
 * (public/ar/index.html, public/en/index.html) in sync with:
 *  - the canonical Organization node from seo-shared.mjs
 *  - the FAQ that is visibly rendered on the page (FAQPage must mirror visible text)
 *
 * Usage:
 *   node scripts/sync-home-structured-data.mjs          # rewrite files
 *   node scripts/sync-home-structured-data.mjs --check  # exit 1 if out of sync
 */
import { readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { JSDOM } from 'jsdom';
import {
  ORGANIZATION_ID,
  WEBSITE_ID,
  buildFaqNode,
  buildOrganizationNode,
  buildOrganizationReference,
} from './seo-shared.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, '..');

const JSON_LD_RE = /(<script type="application\/ld\+json">)([\s\S]*?)(<\/script>)/;

export function extractVisibleFaq(html) {
  const doc = new JSDOM(html).window.document;
  return Array.from(doc.querySelectorAll('#faq details.faq-item')).map((item) => {
    const summary = item.querySelector('summary.faq-question');
    const answer = item.querySelector('.faq-answer');
    // The "+" toggle lives in an aria-hidden span; drop it from the question text.
    summary.querySelectorAll('[aria-hidden="true"]').forEach((el) => el.remove());
    return {
      question: summary.textContent.replace(/\s+/g, ' ').trim(),
      answer: answer.textContent.replace(/\s+/g, ' ').trim(),
    };
  });
}

export function buildHomeStructuredData(html, lang) {
  const current = JSON.parse(html.match(JSON_LD_RE)[2]);
  const software = current['@graph'].find((node) => node['@type'] === 'SoftwareApplication');
  const website = current['@graph'].find((node) => node['@type'] === 'WebSite');
  const org = buildOrganizationNode(lang);
  const faqItems = extractVisibleFaq(html);
  if (faqItems.length < 3) {
    throw new Error(`Expected at least 3 visible FAQ items on /${lang}, found ${faqItems.length}`);
  }

  return {
    '@context': 'https://schema.org',
    '@graph': [
      org,
      {
        ...website,
        '@id': WEBSITE_ID,
        description: org.description,
        publisher: { '@id': ORGANIZATION_ID },
      },
      {
        ...software,
        inLanguage: ['ar', 'en'],
        publisher: buildOrganizationReference(),
      },
      buildFaqNode({ id: `https://www.dentixs.app/${lang}#faq`, lang, items: faqItems }),
    ],
  };
}

function renderBlock(data) {
  const body = JSON.stringify(data, null, 2)
    .split('\n')
    .map((line) => `  ${line}`)
    .join('\n');
  return `\n${body}\n  `;
}

export function syncHomeStructuredData({ baseDir = path.join(frontendRoot, 'public'), check = false } = {}) {
  const outOfSync = [];
  for (const lang of ['ar', 'en']) {
    const file = path.join(baseDir, lang, 'index.html');
    const html = readFileSync(file, 'utf8');
    const next = html.replace(JSON_LD_RE, (_, open, __, close) => `${open}${renderBlock(buildHomeStructuredData(html, lang))}${close}`);
    if (next !== html) {
      if (check) outOfSync.push(`${lang}/index.html`);
      else writeFileSync(file, next, 'utf8');
    }
  }
  return outOfSync;
}

const isCli = process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1]);
if (isCli) {
  const check = process.argv.includes('--check');
  const outOfSync = syncHomeStructuredData({ check });
  if (check && outOfSync.length > 0) {
    console.error(`[sync-home-structured-data] Out of sync: ${outOfSync.join(', ')}. Run: node scripts/sync-home-structured-data.mjs`);
    process.exit(1);
  }
  console.log(check ? '[sync-home-structured-data] OK' : '[sync-home-structured-data] Updated landing page JSON-LD');
}
