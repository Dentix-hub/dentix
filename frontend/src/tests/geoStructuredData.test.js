import { readFileSync } from 'node:fs';
import path from 'node:path';
import { JSDOM } from 'jsdom';
import { describe, expect, it } from 'vitest';
import {
    structuredDataErrors,
    validateLlmsTxt,
    validateMarketingHtml,
} from '../../scripts/verify-marketing-artifacts.mjs';
import { CURRENT_ACTIVE_INDEXABLE_ROUTES, publicPageOptions } from '../../scripts/routeInventory.mjs';
import { syncHomeStructuredData } from '../../scripts/sync-home-structured-data.mjs';
import {
    GEO_EXPANSION_DATE,
    PAGE_DATES,
    SAME_AS,
    buildOrganizationNode,
} from '../../scripts/seo-shared.mjs';

const pageFile = (canonical) =>
    path.resolve('public', new URL(canonical).pathname.slice(1), 'index.html');
const readPage = (canonical) => readFileSync(pageFile(canonical), 'utf8');

const parseGraph = (html) => {
    const match = html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/);
    return JSON.parse(match[1]);
};

describe('GEO / AI-visibility contract', () => {
    describe('Landing page structured data stays in sync with the visible page', () => {
        it('has JSON-LD generated from seo-shared and the visible FAQ (run sync-home-structured-data.mjs to fix)', () => {
            expect(syncHomeStructuredData({ check: true })).toEqual([]);
        });

        it.each(['ar', 'en'])('exposes a FAQPage on /%s that mirrors the visible FAQ', (lang) => {
            const html = readPage(`https://www.dentixs.app/${lang}`);
            const graph = parseGraph(html)['@graph'];
            const faq = graph.find((node) => node['@type'] === 'FAQPage');
            expect(faq).toBeTruthy();
            expect(faq.mainEntity.length).toBeGreaterThanOrEqual(3);
            const org = graph.find((node) => node['@type'] === 'Organization');
            expect(org).toEqual(buildOrganizationNode(lang));
            expect(org.sameAs).toEqual(SAME_AS);
        });
    });

    describe('Every public page', () => {
        it.each(CURRENT_ACTIVE_INDEXABLE_ROUTES)('passes marketing + structured-data validation: %s', (canonical) => {
            const errors = validateMarketingHtml(readPage(canonical), null, publicPageOptions(canonical));
            expect(errors).toEqual([]);
        });

        it.each(CURRENT_ACTIVE_INDEXABLE_ROUTES)('keeps title <= 60 and meta description <= 160 characters: %s', (canonical) => {
            const doc = new JSDOM(readPage(canonical)).window.document;
            const title = doc.querySelector('title').textContent.trim();
            const description = doc.querySelector('meta[name="description"]').getAttribute('content').trim();
            expect(title.length, `title "${title}"`).toBeLessThanOrEqual(60);
            expect(description.length, `description "${description}"`).toBeLessThanOrEqual(160);
        });

        it.each(CURRENT_ACTIVE_INDEXABLE_ROUTES.filter((url) => new URL(url).pathname.split('/').length > 2))(
            'exposes a BreadcrumbList that matches the visible breadcrumb: %s',
            (canonical) => {
                const html = readPage(canonical);
                const graph = parseGraph(html)['@graph'];
                const breadcrumb = graph.find((node) => node['@type'] === 'BreadcrumbList');
                expect(breadcrumb).toBeTruthy();
                expect(breadcrumb.itemListElement).toHaveLength(2);
                expect(breadcrumb.itemListElement[1].item).toBe(canonical);
                const visible = new JSDOM(html).window.document.querySelector('.page-hero nav.breadcrumbs [aria-current="page"]');
                expect(visible.textContent.trim()).toBe(breadcrumb.itemListElement[1].name);
            },
        );
    });

    describe('Guide articles', () => {
        const guides = ['dental-clinic-management-software', 'dental-patient-records', 'appointments-finance'].flatMap((slug) => [
            `https://www.dentixs.app/ar/${slug}`,
            `https://www.dentixs.app/en/${slug}`,
        ]);

        it.each(guides)('declares author, publisher, dates and speakable, with visible dates: %s', (canonical) => {
            const html = readPage(canonical);
            const article = parseGraph(html)['@graph'].find((node) => node['@type'] === 'Article');
            expect(article.author['@id']).toBe('https://www.dentixs.app/#organization');
            expect(article.publisher['@id']).toBe('https://www.dentixs.app/#organization');
            expect(article.datePublished).toBe(PAGE_DATES.published);
            expect(article.dateModified).toBe(PAGE_DATES.modified);
            expect(article.speakable.cssSelector.length).toBeGreaterThan(0);

            const doc = new JSDOM(html).window.document;
            for (const selector of article.speakable.cssSelector) {
                expect(doc.querySelector(selector), `speakable selector ${selector}`).toBeTruthy();
            }
            const times = Array.from(doc.querySelectorAll('.page-meta time')).map((el) => el.getAttribute('datetime'));
            expect(times).toEqual([PAGE_DATES.published, PAGE_DATES.modified]);
        });

        it.each(['ar', 'en'])('exposes a HowTo that mirrors the visible steps on the %s clinic software guide', (lang) => {
            const html = readPage(`https://www.dentixs.app/${lang}/dental-clinic-management-software`);
            const howTo = parseGraph(html)['@graph'].find((node) => node['@type'] === 'HowTo');
            expect(howTo.step).toHaveLength(4);
        });
    });

    describe('Answer-first content (phase 2)', () => {
        const docOf = (canonical) => new JSDOM(readPage(canonical)).window.document;
        const slugs = ['dental-clinic-management-software', 'dental-patient-records', 'appointments-finance'];
        const guideUrls = slugs.flatMap((slug) => [`https://www.dentixs.app/ar/${slug}`, `https://www.dentixs.app/en/${slug}`]);
        const supportUrls = ['about', 'plans'].flatMap((slug) => [`https://www.dentixs.app/ar/${slug}`, `https://www.dentixs.app/en/${slug}`]);

        it.each(guideUrls)('leads with a quick answer, a fact table and a FAQ, and uses question headings: %s', (canonical) => {
            const doc = docOf(canonical);
            expect(doc.querySelector('.prose-card > .quick-answer p:not(.quick-answer-label)').textContent.length).toBeGreaterThan(80);
            expect(doc.querySelectorAll('table.facts-table caption').length).toBeGreaterThan(0);
            for (const row of doc.querySelectorAll('table.facts-table tbody tr')) {
                expect(row.querySelector('th[scope="row"]')).toBeTruthy();
            }
            const questionHeadings = Array.from(doc.querySelectorAll('.prose-section > h2')).filter((h) => /[?؟]$/.test(h.textContent.trim()));
            expect(questionHeadings.length).toBeGreaterThanOrEqual(3);
            const faqItems = doc.querySelectorAll('#faq > h3');
            expect(faqItems.length).toBeGreaterThanOrEqual(5);
            const faq = parseGraph(readPage(canonical))['@graph'].find((node) => node['@type'] === 'FAQPage');
            expect(faq.mainEntity).toHaveLength(faqItems.length);
        });

        it.each(supportUrls)('exposes a visible FAQ mirrored by FAQPage schema: %s', (canonical) => {
            const doc = docOf(canonical);
            const items = doc.querySelectorAll('#faq > h3');
            expect(items.length).toBeGreaterThanOrEqual(4);
            const faq = parseGraph(readPage(canonical))['@graph'].find((node) => node['@type'] === 'FAQPage');
            expect(faq.mainEntity).toHaveLength(items.length);
        });

        it.each(['ar', 'en'])('cites named, linked sources for every external statistic on the /%s patient records guide', (lang) => {
            const doc = docOf(`https://www.dentixs.app/${lang}/dental-patient-records`);
            const notes = Array.from(doc.querySelectorAll('.source-note'));
            expect(notes).toHaveLength(2);
            const hrefs = notes.map((note) => note.querySelector('a').getAttribute('href'));
            expect(hrefs).toEqual([
                'https://www.who.int/news-room/fact-sheets/detail/oral-health',
                'https://www.mouthhealthy.org/all-topics-a-z/baby-teeth',
            ]);
            expect(notes[0].textContent).toContain('3.7');
            expect(notes[1].textContent).toContain('20');
        });

        it.each(['ar', 'en'])('answers "What is Dentix?" and the Dentrix disambiguation in the /%s landing FAQ', (lang) => {
            const questions = Array.from(docOf(`https://www.dentixs.app/${lang}`).querySelectorAll('#faq summary')).map((el) => el.textContent);
            expect(questions[0]).toMatch(lang === 'en' ? /What is Dentix\?/ : /إيه هو Dentix/);
            expect(questions[1]).toContain('Dentrix');
        });
    });

    describe('Dedicated GEO standalone pages (phase 2b)', () => {
        const docOf = (canonical) => new JSDOM(readPage(canonical)).window.document;
        const newGuideSlugs = [
            'how-to-choose-dental-clinic-software',
            'paper-vs-cloud-dental-software',
            'dental-odontogram-guide',
        ];
        const newGuideUrls = newGuideSlugs.flatMap((slug) => [
            `https://www.dentixs.app/ar/${slug}`,
            `https://www.dentixs.app/en/${slug}`,
        ]);

        it.each(newGuideUrls)('publishes answer-first Article with dates, table, question headings, and mirrored FAQPage: %s', (canonical) => {
            const html = readPage(canonical);
            const doc = docOf(canonical);
            const graph = parseGraph(html)['@graph'];
            const article = graph.find((node) => node['@type'] === 'Article');
            expect(article.datePublished).toBe(GEO_EXPANSION_DATE);
            expect(article.dateModified).toBe(GEO_EXPANSION_DATE);
            expect(article.speakable.cssSelector.length).toBeGreaterThan(0);

            expect(doc.querySelector('.prose-card > .quick-answer p:not(.quick-answer-label)').textContent.length).toBeGreaterThan(80);
            expect(doc.querySelectorAll('table.facts-table caption').length).toBeGreaterThan(0);
            const questionHeadings = Array.from(doc.querySelectorAll('.prose-section > h2')).filter((h) => /[?؟]$/.test(h.textContent.trim()));
            expect(questionHeadings.length).toBeGreaterThanOrEqual(3);
            const faqItems = doc.querySelectorAll('#faq > h3');
            expect(faqItems.length).toBeGreaterThanOrEqual(5);
            const faq = graph.find((node) => node['@type'] === 'FAQPage');
            expect(faq.mainEntity).toHaveLength(faqItems.length);
        });

        it.each(['ar', 'en'])('exposes a 4-step HowTo on /%s/how-to-choose-dental-clinic-software', (lang) => {
            const html = readPage(`https://www.dentixs.app/${lang}/how-to-choose-dental-clinic-software`);
            const howTo = parseGraph(html)['@graph'].find((node) => node['@type'] === 'HowTo');
            expect(howTo.step).toHaveLength(4);
        });

        it.each(['ar', 'en'])('exposes a 12-question FAQ hub on /%s/faq mirrored by FAQPage schema', (lang) => {
            const canonical = `https://www.dentixs.app/${lang}/faq`;
            const html = readPage(canonical);
            const doc = docOf(canonical);
            const graph = parseGraph(html)['@graph'];
            const faq = graph.find((node) => node['@type'] === 'FAQPage');
            const webPage = graph.find((node) => node['@type'] === 'WebPage');
            expect(doc.querySelectorAll('.prose-section > h3')).toHaveLength(12);
            expect(faq.mainEntity).toHaveLength(12);
            expect(webPage.speakable.cssSelector.length).toBeGreaterThan(0);
        });
    });

    describe('llms.txt', () => {
        it('ships a valid plain-Markdown llms.txt that only links to indexable routes', () => {
            const text = readFileSync(path.resolve('public/llms.txt'), 'utf8');
            expect(validateLlmsTxt(text)).toEqual([]);
            expect(text).toContain('not affiliated with Dentrix');
        });

        it('rejects the SPA HTML fallback', () => {
            expect(validateLlmsTxt('<!doctype html><html></html>').length).toBeGreaterThan(0);
        });

        it('rejects links outside the public route inventory', () => {
            const bad = '# Dentix\n\n> Summary\n\n- [a](https://www.dentixs.app/en)\n- [b](https://www.dentixs.app/en/about)\n- [c](https://www.dentixs.app/en/plans)\n- [d](https://www.dentixs.app/en/contact)\n- [e](https://www.dentixs.app/en/privacy)\n- [x](https://www.dentixs.app/login)\n';
            expect(validateLlmsTxt(bad).some((e) => e.includes('/login'))).toBe(true);
        });
    });

    describe('Sitemap freshness', () => {
        it('gives every URL a lastmod date', () => {
            const sitemap = readFileSync(path.resolve('public/sitemap.xml'), 'utf8');
            const urls = (sitemap.match(/<url>/g) || []).length;
            const lastmods = sitemap.match(/<lastmod>\d{4}-\d{2}-\d{2}<\/lastmod>/g) || [];
            expect(lastmods).toHaveLength(urls);
        });
    });

    describe('Negative proofs for structured-data validation', () => {
        const doc = (body) => new JSDOM(`<html><body>${body}</body></html>`).window.document;
        const org = buildOrganizationNode('en');

        it('rejects a FAQPage whose text is not on the page', () => {
            const data = {
                '@context': 'https://schema.org',
                '@graph': [org, { '@type': 'FAQPage', mainEntity: ['a', 'b', 'c'].map((q) => ({
                    '@type': 'Question', name: `Q ${q}`, acceptedAnswer: { '@type': 'Answer', text: `A ${q}` },
                })) }],
            };
            expect(structuredDataErrors(data, doc('<p>nothing here</p>'), 'test').some((e) => /FAQPage/.test(e))).toBe(true);
        });

        it('rejects fabricated ratings, prices, or offers', () => {
            for (const extra of [{ aggregateRating: { ratingValue: 5 } }, { priceRange: '$$' }, { offers: { price: 1 } }]) {
                const data = { '@graph': [{ ...org, ...extra }] };
                expect(structuredDataErrors(data, doc(''), 'test').some((e) => /unverified claim/.test(e))).toBe(true);
            }
        });

        it('rejects an Article without author, dates, or breadcrumb', () => {
            const data = { '@graph': [org, { '@type': 'Article', headline: 'x' }] };
            const errors = structuredDataErrors(data, doc(''), 'test');
            expect(errors.some((e) => /missing datePublished/.test(e))).toBe(true);
            expect(errors.some((e) => /BreadcrumbList/.test(e))).toBe(true);
        });

        it('rejects a missing Organization node', () => {
            expect(structuredDataErrors({ '@graph': [] }, doc(''), 'test').some((e) => /Organization/.test(e))).toBe(true);
        });
    });
});
