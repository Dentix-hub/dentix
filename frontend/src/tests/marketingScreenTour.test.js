import { runInContext } from 'node:vm';
import { readFileSync } from 'node:fs';
import { JSDOM } from 'jsdom';
import { describe, expect, it } from 'vitest';
import { planRows, pricingAnswer } from '../../scripts/guide-content.mjs';

const script = readFileSync('public/marketing/landing.js', 'utf8');
const page = path => readFileSync(`public/${path}/index.html`, 'utf8');

describe.each(['ar', 'en'])('Interactive product screens (%s)', lang => {
    it('uses identical prices and quotas on the home, plans and FAQ pages', () => {
        const { document } = new JSDOM(page(lang)).window;
        const cards = Array.from(document.querySelectorAll('[data-plan]'));
        expect(cards.map(({ dataset: d }) => [d.priceEgp, d.maxUsers, d.aiDailyLimit]))
            .toEqual(planRows[lang].map(row => row.slice(1)));
        for (const slug of ['plans', 'faq']) {
            const doc = new JSDOM(page(`${lang}/${slug}`)).window.document;
            expect(doc.body.textContent).toContain(pricingAnswer[lang]);
            const schema = Array.from(doc.querySelectorAll('script[type="application/ld+json"]'));
            expect(schema.some(node => node.textContent.includes(pricingAnswer[lang]))).toBe(true);
        }
    });

    it('zooms every annotated screen, restores the overview and matches both quotas', () => {
        const dom = new JSDOM(page(lang), { runScripts: 'outside-only', url: `https://www.dentixs.app/${lang}` });
        const { window } = dom;
        const get = selector => window.document.querySelector(selector);
        window.matchMedia = () => ({ matches: false });
        window.requestAnimationFrame = () => 0;
        runInContext(script, dom.getInternalVMContext());
        expect(get('#tour').hidden).toBe(false);
        expect(get('.hero-reel-wrap').hidden).toBe(true);
        const buttons = window.document.querySelectorAll('[data-screen]');
        expect(buttons.length).toBe(4);
        for (const tab of buttons) {
            tab.click();
            const panel = get(`#${tab.getAttribute('aria-controls')}`);
            expect(panel.hidden).toBe(false);
            expect(panel.querySelector('img').src).toContain(`/screens/${tab.dataset.screen}-${lang}.webp`);
            const pins = panel.querySelectorAll('.tour-point');
            expect(pins.length).toBe(3);
            for (const pin of pins) {
                pin.click();
                expect(get('#tour-detail p').textContent).toBe(pin.dataset.note);
                expect(panel.querySelector('img').style.transform).toContain('scale(3)');
                expect(pin.getAttribute('aria-pressed')).toBe('true');
            }
            get('.tour-back').click();
            expect(panel.querySelector('img').style.transform).toBe('');
            pins[0].click();
            pins[0].dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
            expect(get('.tour-back').hidden).toBe(true);
        }
        const picker = get('.plan-picker');
        for (let team = 0; team < 4; team++) {
            for (let usage = 0; usage < 4; usage++) {
                get('#team-size').selectedIndex = team;
                get('#ai-usage').selectedIndex = usage;
                picker.dispatchEvent(new window.Event('change'));
                const expected = ['essential', 'professional', 'business'][Math.max(team, usage)];
                expect(get('.pricing-card.is-match')?.dataset.plan).toBe(expected);
                expect(picker.querySelector('a').hidden).toBe(Boolean(expected));
            }
        }
        dom.window.close();
    });
});
