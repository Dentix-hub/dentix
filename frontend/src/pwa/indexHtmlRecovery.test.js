import { readFileSync } from 'node:fs';
import path from 'node:path';
import { JSDOM } from 'jsdom';
import { afterEach, describe, expect, it, vi } from 'vitest';

const rawIndexHtml = readFileSync(path.resolve('index.html'), 'utf8');
// Strip the Vite source module entry so JSDOM executes only the inline recovery script.
const testableHtml = rawIndexHtml.replace(
    /<script\s+type=["']module["']\s+src=["']\/src\/main\.jsx["']\s*><\/script>/i,
    '',
);

const createdDoms = [];

afterEach(() => {
    while (createdDoms.length > 0) {
        createdDoms.pop().window.close();
    }
});

function createRecoveryEnv(options = {}) {
    const html = options.html ?? testableHtml;
    const swRegistration = { unregister: vi.fn().mockResolvedValue(true) };
    const serviceWorkerMock = {
        getRegistrations: vi.fn().mockResolvedValue([swRegistration]),
    };
    const cacheKeys = options.cacheKeys ?? [
        'dentix-precache-old12345',
        'dentix-runtime-assets-v2',
        'workbox-precache-v2-legacy',
        'unrelated-cache',
    ];
    const cachesMock = {
        keys: vi.fn().mockResolvedValue(cacheKeys),
        delete: vi.fn().mockResolvedValue(true),
    };
    const reloadMock = vi.fn();

    const dom = new JSDOM(html, {
        url: 'https://www.dentixs.app/login',
        runScripts: 'dangerously',
        beforeParse(win) {
            Object.defineProperty(win.navigator, 'serviceWorker', {
                configurable: true,
                value: serviceWorkerMock,
            });
            Object.defineProperty(win, 'caches', {
                configurable: true,
                value: cachesMock,
            });
            win.__dentixReload = reloadMock;
            if (options.initialStorageValue !== undefined) {
                win.sessionStorage.setItem('dentix:script-recovery', String(options.initialStorageValue));
            }
        },
    });
    createdDoms.push(dom);

    return {
        dom,
        win: dom.window,
        doc: dom.window.document,
        swRegistration,
        serviceWorkerMock,
        cachesMock,
        reloadMock,
    };
}

function dispatchAssetError(doc, win, tagName, attrs) {
    const el = doc.createElement(tagName);
    for (const [k, v] of Object.entries(attrs)) {
        el.setAttribute(k, v);
    }
    doc.head.appendChild(el);
    el.dispatchEvent(new win.Event('error', { bubbles: false }));
    return el;
}

describe('index.html stale PWA white-screen recovery', () => {
    it('places the recovery script in <head> and keeps #root free of inline <noscript>', () => {
        const dom = new JSDOM(rawIndexHtml);
        createdDoms.push(dom);
        const doc = dom.window.document;

        const headScripts = Array.from(doc.head.querySelectorAll('script'));
        expect(headScripts.some((s) => s.textContent.includes('__dentixRecoverReload'))).toBe(true);

        const root = doc.getElementById('root');
        expect(root).not.toBeNull();
        expect(root.querySelector('noscript')).toBeNull();
        expect(doc.body.querySelector('noscript')).not.toBeNull();
    });

    it('unregisters SWs, purges only dentix-/workbox- caches, records cooldown, and reloads once on stale script 404 (including when <noscript> is inside #root)', async () => {
        const env = createRecoveryEnv();
        dispatchAssetError(env.doc, env.win, 'script', { src: '/assets/index-stale.js' });

        await vi.waitFor(() => expect(env.reloadMock).toHaveBeenCalledTimes(1));

        expect(env.serviceWorkerMock.getRegistrations).toHaveBeenCalledTimes(1);
        expect(env.swRegistration.unregister).toHaveBeenCalledTimes(1);
        expect(env.cachesMock.delete).toHaveBeenCalledWith('dentix-precache-old12345');
        expect(env.cachesMock.delete).toHaveBeenCalledWith('dentix-runtime-assets-v2');
        expect(env.cachesMock.delete).toHaveBeenCalledWith('workbox-precache-v2-legacy');
        expect(env.cachesMock.delete).not.toHaveBeenCalledWith('unrelated-cache');

        const storedTs = Number(env.win.sessionStorage.getItem('dentix:script-recovery'));
        expect(Number.isFinite(storedTs)).toBe(true);
        expect(storedTs).toBeGreaterThan(0);

        // Sub-case: even if a <noscript> node is present inside #root, recovery still activates.
        const htmlWithNoscriptInRoot = testableHtml.replace(
            '<div id="root"></div>',
            '<div id="root"><noscript>Fallback</noscript></div>',
        );
        const envNoscript = createRecoveryEnv({ html: htmlWithNoscriptInRoot });
        dispatchAssetError(envNoscript.doc, envNoscript.win, 'script', { src: '/assets/index-stale.js' });

        await vi.waitFor(() => expect(envNoscript.reloadMock).toHaveBeenCalledTimes(1));
    });

    it('recovers once on failing CSS stylesheet and deduplicates simultaneous 404 events', async () => {
        const env = createRecoveryEnv();
        dispatchAssetError(env.doc, env.win, 'link', { rel: 'stylesheet', href: '/assets/index-stale.css' });
        dispatchAssetError(env.doc, env.win, 'script', { src: '/assets/index-stale.js' });
        dispatchAssetError(env.doc, env.win, 'link', { rel: 'modulepreload', href: '/assets/vendor-stale.js' });

        await vi.waitFor(() => expect(env.reloadMock).toHaveBeenCalledTimes(1));
        expect(env.serviceWorkerMock.getRegistrations).toHaveBeenCalledTimes(1);
    });

    it('ignores third-party resource errors such as Google Fonts', async () => {
        const env = createRecoveryEnv();
        dispatchAssetError(env.doc, env.win, 'link', {
            rel: 'stylesheet',
            href: 'https://fonts.googleapis.com/css2?family=Cairo',
        });

        await new Promise((resolve) => setTimeout(resolve, 20));
        expect(env.reloadMock).not.toHaveBeenCalled();
        expect(env.serviceWorkerMock.getRegistrations).not.toHaveBeenCalled();
        expect(env.win.sessionStorage.getItem('dentix:script-recovery')).toBeNull();
    });

    it('does not trigger recovery or clear #root once React has mounted', async () => {
        const env = createRecoveryEnv();
        const root = env.doc.getElementById('root');
        const appShell = env.doc.createElement('div');
        appShell.textContent = 'App';
        root.appendChild(appShell);

        dispatchAssetError(env.doc, env.win, 'script', { src: '/assets/lazy.js' });

        await new Promise((resolve) => setTimeout(resolve, 20));
        expect(env.reloadMock).not.toHaveBeenCalled();
        expect(root.textContent).toBe('App');
    });

    it('renders manual update fallback within 30s cooldown and resumes auto-reload after cooldown expires', async () => {
        const envWithinCooldown = createRecoveryEnv({ initialStorageValue: Date.now() - 5000 });
        dispatchAssetError(envWithinCooldown.doc, envWithinCooldown.win, 'script', { src: '/assets/index-stale.js' });

        await new Promise((resolve) => setTimeout(resolve, 20));
        expect(envWithinCooldown.reloadMock).not.toHaveBeenCalled();

        const root = envWithinCooldown.doc.getElementById('root');
        expect(root.textContent).toContain('يتوفر تحديث جديد للتطبيق');
        const button = root.querySelector('button');
        expect(button).not.toBeNull();

        button.click();
        await vi.waitFor(() => expect(envWithinCooldown.reloadMock).toHaveBeenCalledTimes(1));
        expect(envWithinCooldown.serviceWorkerMock.getRegistrations).toHaveBeenCalledTimes(1);
        expect(envWithinCooldown.cachesMock.delete).toHaveBeenCalledWith('dentix-precache-old12345');

        // Expired cooldown (>30s ago) triggers automatic recovery reload again.
        const envExpiredCooldown = createRecoveryEnv({ initialStorageValue: Date.now() - 60_000 });
        dispatchAssetError(envExpiredCooldown.doc, envExpiredCooldown.win, 'script', { src: '/assets/index-stale.js' });
        await vi.waitFor(() => expect(envExpiredCooldown.reloadMock).toHaveBeenCalledTimes(1));
    });
});
