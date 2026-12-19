import { afterEach, describe, expect, it } from 'vitest';
import { detectIosBrowser, detectPlatform, isInAppBrowser } from './platform';

const originalUserAgent = window.navigator.userAgent;
const originalStandalone = window.navigator.standalone;
const originalMatchMedia = window.matchMedia;

function setUserAgent(ua) {
    Object.defineProperty(window.navigator, 'userAgent', { value: ua, configurable: true });
}

function setStandalone(value) {
    Object.defineProperty(window.navigator, 'standalone', { value, configurable: true });
}

afterEach(() => {
    setUserAgent(originalUserAgent);
    // Remove own-property overrides so prototype getters apply again.
    Reflect.deleteProperty(window.navigator, 'platform');
    Reflect.deleteProperty(window.navigator, 'maxTouchPoints');
    if (originalStandalone === undefined) {
        Reflect.deleteProperty(window.navigator, 'standalone');
    } else {
        setStandalone(originalStandalone);
    }
    window.matchMedia = originalMatchMedia;
});

describe('PWA platform detection', () => {
    it('detects iPhone as ios', () => {
        setUserAgent('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile Safari/604.1');
        expect(detectPlatform()).toBe('ios');
    });

    it('detects iPadOS 13+ desktop-mode Safari (MacIntel + touch) as ios', () => {
        setUserAgent('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/17.0 Safari/605.1.15');
        Object.defineProperty(window.navigator, 'platform', { value: 'MacIntel', configurable: true });
        Object.defineProperty(window.navigator, 'maxTouchPoints', { value: 5, configurable: true });
        expect(detectPlatform()).toBe('ios');
    });

    it('detects Android as android', () => {
        setUserAgent('Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36');
        expect(detectPlatform()).toBe('android');
    });

    it('detects desktop browsers as desktop', () => {
        setUserAgent('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36');
        expect(detectPlatform()).toBe('desktop');
    });

    it('detects generic iOS WKWebView as in-app browser when not standalone', () => {
        setUserAgent('Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148');
        setStandalone(false);
        expect(isInAppBrowser()).toBe(true);
    });

    it('does not flag a launched iOS standalone PWA as an in-app browser', () => {
        setUserAgent('Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148');
        setStandalone(true);
        expect(isInAppBrowser()).toBe(false);
    });

    it('detects iOS browser families accurately', () => {
        setUserAgent('Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 Version/17.4 Mobile/15E148 Safari/604.1');
        expect(detectIosBrowser()).toBe('safari');

        setUserAgent('Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 CriOS/122.0 Mobile/15E148 Safari/604.1');
        expect(detectIosBrowser()).toBe('chrome');

        setUserAgent('Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 EdgiOS/122.0 Mobile/15E148 Safari/604.1');
        expect(detectIosBrowser()).toBe('edge');

        setUserAgent('Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 FxiOS/124.0 Mobile/15E148 Safari/605.1.15');
        expect(detectIosBrowser()).toBe('firefox');

        setUserAgent('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36');
        expect(detectIosBrowser()).toBeNull();
    });
});
