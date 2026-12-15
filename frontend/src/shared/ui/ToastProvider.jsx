import { Toaster, toast as rawToast } from 'react-hot-toast';
import { X, Check, Info } from 'lucide-react';
import { toSafeToastMessage } from './toastMessage';

try {
    if (typeof rawToast !== 'undefined' && rawToast && !rawToast.info) {
        rawToast.info = (message, options) =>
            rawToast(message, {
                icon: <div className="p-1 bg-blue-500/10 rounded-full"><Info size={18} className="text-blue-500" /></div>,
                className: '!border-blue-500/20',
                ...options,
            });
    }
} catch {
    // In test environments where react-hot-toast is mocked without named toast export
}

const toast = (message, options) => rawToast(toSafeToastMessage(message), options);
for (const method of ['success', 'error', 'loading']) {
    if (typeof rawToast[method] === 'function') {
        toast[method] = (message, options) => rawToast[method](toSafeToastMessage(message), options);
    }
}
for (const method of ['info', 'custom', 'promise', 'dismiss']) {
    if (typeof rawToast[method] === 'function') {
        toast[method] = rawToast[method].bind(rawToast);
    }
}

const ToastProvider = () => {
    return (
        <Toaster
            position="top-center"
            reverseOrder={false}
            gutter={8}
            containerStyle={{
                top: 'max(8px, env(safe-area-inset-top))',
            }}
            toastOptions={{
                duration: 4000,
                className: '!bg-surface !shadow-high !rounded-card !border !border-border !text-text-primary !font-medium',
                success: {
                    icon: <div className="p-1 bg-emerald-500/10 rounded-full"><Check size={18} className="text-emerald-500" /></div>,
                    className: '!border-emerald-500/20',
                },
                error: {
                    icon: <div className="p-1 bg-red-500/10 rounded-full"><X size={18} className="text-red-500" /></div>,
                    className: '!border-red-500/20',
                    duration: 5000,
                },
                loading: {
                    className: '!border-primary/20',
                },
            }}
        />
    );
};
export { toast };
export default ToastProvider;
