import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import SuperAdminCommandPalette from './SuperAdminCommandPalette';
import { api } from '@/api';

const mockNavigate = vi.fn();
vi.mock('react-router-dom', async () => {
    const actual = await vi.importActual('react-router-dom');
    return {
        ...actual,
        useNavigate: () => mockNavigate,
    };
});

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => fallback || key,
        i18n: { language: 'ar' },
    }),
}));

vi.mock('@/api', () => ({
    api: {
        get: vi.fn(),
    },
}));

describe('SuperAdminCommandPalette MS-28', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders quick suggestions when query is empty and navigates on click', () => {
        const handleClose = vi.fn();
        render(
            <MemoryRouter>
                <SuperAdminCommandPalette isOpen={true} onClose={handleClose} />
            </MemoryRouter>
        );

        expect(screen.getByPlaceholderText('ابحث عن عيادة، مستخدم، أو صفحة إدارية...')).toBeInTheDocument();
        expect(screen.getByText('اقتراحات سريعة')).toBeInTheDocument();

        const clinicsBtn = screen.getByRole('button', { name: 'إدارة العيادات' });
        fireEvent.click(clinicsBtn);

        expect(mockNavigate).toHaveBeenCalledWith('/admin/tenants');
        expect(handleClose).toHaveBeenCalled();
    });

    it('searches static actions, clinics, and users via global search endpoint', async () => {
        api.get.mockResolvedValue({
            data: [
                {
                    type: 'tenant',
                    id: 101,
                    title: 'عيادة النور',
                    subtitle: 'alnoor.dentix.com • خطة enterprise',
                    url: '/admin/tenants?id=101',
                    icon: 'Building2',
                },
                {
                    type: 'user',
                    id: 55,
                    title: 'alnoor_admin',
                    subtitle: 'admin • عيادة النور • admin@alnoor.com',
                    url: '/admin/users?search=alnoor_admin',
                    icon: 'User',
                },
            ],
        });

        const handleClose = vi.fn();
        render(
            <MemoryRouter>
                <SuperAdminCommandPalette isOpen={true} onClose={handleClose} />
            </MemoryRouter>
        );

        const input = screen.getByPlaceholderText('ابحث عن عيادة، مستخدم، أو صفحة إدارية...');
        fireEvent.change(input, { target: { value: 'النور' } });

        await waitFor(() => {
            expect(api.get).toHaveBeenCalledWith('/api/v1/admin/system/search', {
                params: { q: 'النور' },
            });
            expect(screen.getByText('عيادة النور')).toBeInTheDocument();
            expect(screen.getByText('alnoor_admin')).toBeInTheDocument();
        });

        fireEvent.click(screen.getByText('عيادة النور'));
        expect(mockNavigate).toHaveBeenCalledWith('/admin/tenants?id=101');
        expect(handleClose).toHaveBeenCalled();

        fireEvent.change(input, { target: { value: 'alnoor' } });
        await waitFor(() => {
            expect(screen.getByText('alnoor_admin')).toBeInTheDocument();
        });
        fireEvent.click(screen.getByText('alnoor_admin'));
        expect(mockNavigate).toHaveBeenCalledWith('/admin/users?search=alnoor_admin');
    });

    it('closes on escape key press', () => {
        const handleClose = vi.fn();
        render(
            <MemoryRouter>
                <SuperAdminCommandPalette isOpen={true} onClose={handleClose} />
            </MemoryRouter>
        );

        fireEvent.keyDown(window, { key: 'Escape' });
        expect(handleClose).toHaveBeenCalled();
    });
});
