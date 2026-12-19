import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => `translated:${key}`,
    }),
}));

vi.mock('@/api/push', () => ({
    registerPushSubscription: vi.fn().mockResolvedValue({ data: {} }),
    listMyPushSubscriptions: vi.fn().mockResolvedValue({ data: [] }),
    revokePushSubscription: vi.fn().mockResolvedValue({ data: {} }),
    refreshPushSubscription: vi.fn(),
    revokeAllPushSubscriptions: vi.fn(),
}));

import PwaInstallSection from './PwaInstallSection';
import PwaPushSection from './PwaPushSection';
import { useInstallStore } from '@/pwa/installState';

const originalNavigator = window.navigator;
const originalMatchMedia = window.matchMedia;

function setIosEnvironment({ userAgent, standalone = false, omitPushApis = false }) {
    Object.defineProperty(window, 'navigator', {
        value: {
            ...originalNavigator,
            userAgent,
            platform: 'iPhone',
            maxTouchPoints: 5,
            standalone,
            serviceWorker: {
                getRegistration: vi.fn().mockResolvedValue(undefined),
            },
        },
        configurable: true,
    });
    if (omitPushApis) {
        delete window.Notification;
        delete window.PushManager;
    } else {
        window.Notification = { permission: 'default', requestPermission: vi.fn().mockResolvedValue('default') };
        window.PushManager = function PushManager() {};
    }
    window.matchMedia = vi.fn().mockImplementation((query) => ({
        matches: standalone && query === '(display-mode: standalone)',
        media: query,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
    }));
}

beforeEach(() => {
    window.localStorage.clear();
    useInstallStore.getState().resetForTests();
    vi.stubEnv('VITE_VAPID_PUBLIC_KEY', 'BTestPublicKeyTestPublicKeyTestPublicKeyTest');
});

afterEach(() => {
    Object.defineProperty(window, 'navigator', { value: originalNavigator, configurable: true });
    window.matchMedia = originalMatchMedia;
    delete window.Notification;
    delete window.PushManager;
    vi.unstubAllEnvs();
});

describe('PWA settings sections on iOS', () => {
    it('shows the REQUIRES_INSTALL hint in PwaPushSection on iOS Safari tabs without Notification/PushManager', async () => {
        setIosEnvironment({
            userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 Version/17.4 Mobile/15E148 Safari/604.1',
            standalone: false,
            omitPushApis: true,
        });

        render(<PwaPushSection />);

        expect(await screen.findByText('translated:settings.push.state_requires_install')).toBeInTheDocument();
        expect(screen.getByText('translated:settings.push.install_hint')).toBeInTheDocument();
    });

    it('renders the in-app browser warning in PwaInstallSection on iOS WKWebView', () => {
        setIosEnvironment({
            userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148',
            standalone: false,
        });

        render(<PwaInstallSection />);

        expect(screen.getByText('translated:pwa.in_app.title')).toBeInTheDocument();
        expect(screen.getByText('translated:pwa.in_app.description')).toBeInTheDocument();
    });

    it('renders step-by-step Add to Home Screen instructions in PwaInstallSection on iOS Safari', () => {
        setIosEnvironment({
            userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 Version/17.4 Mobile/15E148 Safari/604.1',
            standalone: false,
        });

        render(<PwaInstallSection />);

        expect(screen.getByText('translated:settings.pwa.install_title')).toBeInTheDocument();
        expect(screen.getByText('translated:pwa.install.ios.step1')).toBeInTheDocument();
        expect(screen.getByText('translated:pwa.install.ios.step2')).toBeInTheDocument();
        expect(screen.getByText('translated:pwa.install.ios.step3')).toBeInTheDocument();
        expect(screen.getByText('translated:pwa.install.ios.step4')).toBeInTheDocument();
    });
});
