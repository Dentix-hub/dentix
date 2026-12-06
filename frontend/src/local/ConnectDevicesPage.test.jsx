import { describe, expect, it, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

const mockGet = vi.fn();
const mockPost = vi.fn();

vi.mock('@/api', () => ({
    api: {
        get: (...args) => mockGet(...args),
        post: (...args) => mockPost(...args),
    },
}));

import ConnectDevicesPage from '@/local/ConnectDevicesPage';

describe('L5 ConnectDevicesPage', () => {
    beforeEach(() => {
        mockGet.mockReset();
        mockPost.mockReset();
        Object.assign(navigator, {
            clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
        });
    });

    it('renders live LAN URLs, offline SVG QR, IP change alert, acknowledge button, and Arabic checklist', async () => {
        mockGet.mockResolvedValueOnce({
            data: {
                data: {
                    hostname: 'CLINIC-SERVER',
                    port: 8080,
                    primary_url: 'http://192.168.1.77:8080',
                    hostname_url: 'http://CLINIC-SERVER:8080',
                    ip_changed: true,
                    previous_ip: '192.168.1.50',
                    current_ip: '192.168.1.77',
                    urls: [
                        {
                            ip: '192.168.1.77',
                            interface: 'Ethernet',
                            is_private: true,
                            url: 'http://192.168.1.77:8080',
                            qr_svg: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                        },
                    ],
                },
            },
        });
        mockPost.mockResolvedValueOnce({
            data: {
                data: {
                    hostname: 'CLINIC-SERVER',
                    port: 8080,
                    primary_url: 'http://192.168.1.77:8080',
                    ip_changed: false,
                    urls: [
                        {
                            ip: '192.168.1.77',
                            interface: 'Ethernet',
                            is_private: true,
                            url: 'http://192.168.1.77:8080',
                            qr_svg: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                        },
                    ],
                },
            },
        });

        render(<ConnectDevicesPage />);

        expect(await screen.findByText('http://192.168.1.77:8080')).toBeInTheDocument();
        const qrImg = screen.getByAltText('QR http://192.168.1.77:8080');
        expect(qrImg.getAttribute('src')).toMatch(/^data:image\/svg\+xml;base64,/);

        // Checklist assertions
        expect(screen.getByText(/توصيل جهاز السيرفر بكابل شبكة/)).toBeInTheDocument();
        expect(screen.getByText(/إيقاف وضع السكون/)).toBeInTheDocument();
        expect(screen.getByText(/DHCP Reservation/)).toBeInTheDocument();
        expect(screen.getByText(/Windows Firewall/)).toBeInTheDocument();

        // Copy URL button
        fireEvent.click(screen.getByRole('button', { name: /نسخ الرابط/ }));
        expect(navigator.clipboard.writeText).toHaveBeenCalledWith('http://192.168.1.77:8080');

        // IP change alert & acknowledge
        expect(screen.getByText(/تغيّر عنوان الشبكة المحلية/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /تأكيد العنوان الجديد/ }));
        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledWith('/api/v1/local/network/acknowledge-ip', {
                ip: '192.168.1.77',
            });
        });
        expect(screen.queryByText(/تغيّر عنوان الشبكة المحلية/)).not.toBeInTheDocument();
    });
});
