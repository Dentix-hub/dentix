import { useEffect, useState } from 'react';
import logger from '@/utils/logger';
import { Megaphone, X } from 'lucide-react';
import { api } from '@/api';

const GlobalBanner = () => {
    const [message, setMessage] = useState('');
    const [visible, setVisible] = useState(false);

    useEffect(() => {
        const fetchBanner = async () => {
            try {
                const res = await api.get('/api/v1/global-settings');
                const bannerText = res.data?.data?.banner ?? res.data?.banner;
                if (bannerText) {
                    setMessage(bannerText);
                    setVisible(true);
                }
            } catch (error) {
                logger.error('Failed to fetch banner', error);
            }
        };
        fetchBanner();
    }, []);

    if (!visible || !message) return null;

    return (
        <div className="relative z-50 border-b border-primary-800 bg-primary-700 px-2 py-2 text-white sm:px-4 sm:py-2.5">
            <div className="mx-auto flex min-w-0 max-w-7xl items-start justify-center gap-2 pe-12 text-start text-xs font-medium sm:items-center sm:text-center sm:text-sm">
                <Megaphone size={16} className="mt-0.5 shrink-0 sm:mt-0" aria-hidden="true" />
                <span className="min-w-0 break-words text-white">{message}</span>
            </div>
            <button
                type="button"
                onClick={() => setVisible(false)}
                className="absolute end-1 top-1/2 inline-flex h-11 w-11 -translate-y-1/2 items-center justify-center rounded-control text-white transition-colors hover:bg-white/15 sm:end-2"
                aria-label="Close announcement"
            >
                <X size={18} aria-hidden="true" />
            </button>
        </div>
    );
};

export default GlobalBanner;
