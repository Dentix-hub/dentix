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
