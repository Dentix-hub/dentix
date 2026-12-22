import { isRunningAsPWA } from '@/utils/pwa';

/**
 * Coarse client platform detection for PWA install UX.
 * The app never gates clinical behavior on this — install UI only.
 */
export function detectPlatform() {
    if (typeof navigator === 'undefined') return 'unknown';
    const ua = navigator.userAgent || '';
    const isIOS = /iPad|iPhone|iPod/.test(ua)
        || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    if (isIOS) return 'ios';
    if (/Android/.test(ua)) return 'android';
    return 'desktop';
}

export function isStandalone() {
    return isRunningAsPWA();
}

export function isIosInstallPlatform() {
    return detectPlatform() === 'ios';
}

export function detectIosBrowser() {
    if (detectPlatform() !== 'ios') return null;
    const ua = navigator.userAgent || '';
    if (/CriOS\//.test(ua)) return 'chrome';
    if (/EdgiOS\//.test(ua)) return 'edge';
    if (/FxiOS\//.test(ua)) return 'firefox';
    if (/Safari\//.test(ua) && !/CriOS|FxiOS|EdgiOS|OPiOS/.test(ua)) return 'safari';
    return 'other';
}

export function isInAppBrowser() {
    if (typeof navigator === 'undefined') return false;
    const ua = navigator.userAgent || '';
    if (/FBAN|FBAV|FB_IAB|Messenger|Instagram|WhatsApp|Line|Snapchat|Telegram|Twitter|LinkedInApp|BytedanceWebview|TikTok|GSA\//i.test(ua)) {
        return true;
    }
    return detectPlatform() === 'ios'
        && !isStandalone()
        && /AppleWebKit/.test(ua)
        && !/Safari\//.test(ua)
        && !/CriOS|FxiOS|EdgiOS|OPiOS/.test(ua);
}
