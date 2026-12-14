import { useState, useEffect, useMemo, useRef } from 'react';
import { Search, Users, Calendar, Settings, Home, Package, Command, X, ArrowRight } from 'lucide-react';
import { AnimatePresence } from 'framer-motion';
import { motion } from '@/lib/motion';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

const CommandPalette = ({ isOpen, onClose, patients = [], appointments = [] }) => {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const [query, setQuery] = useState('');
    const [selectedIndex, setSelectedIndex] = useState(0);
    const navigate = useNavigate();
    const inputRef = useRef(null);

    // Reset query and index when closed
    useEffect(() => {
        if (!isOpen) {
            setQuery('');
            setSelectedIndex(0);
        } else {
            setTimeout(() => inputRef.current?.focus(), 100);
        }
    }, [isOpen]);

    // Filtering logic
    const results = useMemo(() => {
        if (!query) return [];
        
        const q = query.toLowerCase();
        const items = [];
        
        // 1. Pages
        const pages = [
            { id: 'p1', type: 'page', title: t('sidebar.dashboard'), icon: Home, url: '/' },
            { id: 'p2', type: 'page', title: t('sidebar.appointments'), icon: Calendar, url: '/appointments' },
            { id: 'p3', type: 'page', title: t('sidebar.patients'), icon: Users, url: '/patients' },
            { id: 'p4', type: 'page', title: t('sidebar.inventory'), icon: Package, url: '/inventory' },
            { id: 'p5', type: 'page', title: t('sidebar.settings'), icon: Settings, url: '/settings' },
        ];
        
        pages.filter(p => p.title.toLowerCase().includes(q))
             .forEach(p => items.push({ ...p, section: t('command_palette.sections.pages') }));

        // 2. Actions (Commands)
        const actions = [
            { id: 'a1', type: 'action', title: t('command_palette.add_patient'), icon: Users, url: '/patients?action=new' },
            { id: 'a2', type: 'action', title: t('command_palette.new_appointment'), icon: Calendar, url: '/appointments?action=new' },
        ];
        
        actions.filter(a => a.title.toLowerCase().includes(q))
               .forEach(a => items.push({ ...a, section: t('command_palette.sections.actions') }));

        // 3. Search Patients
        patients.filter(p => 
            p.name?.toLowerCase().includes(q) || 
            p.phone?.includes(q)
        ).slice(0, 5).forEach(p => {
            items.push({
                id: `patient-${p.id}`,
                type: 'patient',
                title: p.name,
                subtitle: p.phone,
                icon: Users,
                url: `/patients/${p.id}`,
                section: t('command_palette.sections.patients')
            });
        });

        // 4. Search Appointments (By patient name)
        const dateLocale = isRtl ? 'ar-EG' : 'en-US';
        appointments.filter(appt =>
            appt.patient_name?.toLowerCase().includes(q)
        ).slice(0, 3).forEach(appt => {
            let formattedTime = '';
            if (appt.date_time) {
                const parsed = new Date(appt.date_time);
                formattedTime = Number.isNaN(parsed.getTime())
                    ? String(appt.date_time)
                    : parsed.toLocaleString(dateLocale, {
                        month: 'short',
                        day: 'numeric',
                        hour: '2-digit',
                        minute: '2-digit',
                    });
            } else if (appt.date || appt.time) {
                formattedTime = [appt.date, appt.time].filter(Boolean).join(' @ ');
            }
            items.push({
                id: `appt-${appt.id}`,
                type: 'appointment',
                title: appt.patient_name,
                subtitle: formattedTime,
                icon: Calendar,
                url: `/appointments?view=list&appointment=${appt.id}`,
                section: t('command_palette.sections.appointments')
            });
        });

        return items;
    }, [query, t, patients, appointments, isRtl]);

    // Handle index bounds when results change
    useEffect(() => {
        setSelectedIndex(0);
    }, [results]);

    // Keyboard handling
    useEffect(() => {
        const handleKeyDown = (e) => {
            if (!isOpen) return;

            if (e.key === 'Escape') onClose();
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                setSelectedIndex(prev => (prev + 1) % (results.length || 1));
            }
            if (e.key === 'ArrowUp') {
                e.preventDefault();
                setSelectedIndex(prev => (prev - 1 + (results.length || 1)) % (results.length || 1));
            }
            if (e.key === 'Enter' && results.length > 0) {
                e.preventDefault();
                const selected = results[selectedIndex];
                navigate(selected.url);
                onClose();
            }
        };

        window.addEventListener('keydown', handleKeyDown);
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, [isOpen, results, selectedIndex, navigate, onClose]);

    const handleSelect = (url) => {
        navigate(url);
        onClose();
    };

    return (
        <AnimatePresence>
            {isOpen && (
                <div className="fixed inset-0 z-modal flex items-start justify-center pt-[15vh] px-4 overflow-hidden" dir={isRtl ? 'rtl' : 'ltr'}>
                    {/* Backdrop */}
                    <motion.div 
                        initial={{ opacity: 0 }}
                        animate={{ opacity: 1 }}
                        exit={{ opacity: 0 }}
                        onClick={onClose}
                        className="fixed inset-0 bg-slate-900/50" 
                    />
                    
                    {/* Palette */}
                    <motion.div
                        role="dialog"
                        aria-modal="true"
                        aria-label={t('command_palette.placeholder')}
                        initial={{ opacity: 0, scale: 0.95, y: -20 }}
                        animate={{ opacity: 1, scale: 1, y: 0 }}
                        exit={{ opacity: 0, scale: 0.95, y: -20 }}
                        className="relative w-full max-w-2xl bg-surface-elevated rounded-overlay shadow-high border border-border overflow-hidden flex flex-col"
                    >
                        {/* Search Input Area */}
                        <div className="p-4 border-b border-border flex items-center gap-3">
                            <div className="bg-primary-50 dark:bg-primary-950/50 p-2 rounded-control text-primary-700 dark:text-primary-300">
                                <Search size={20} aria-hidden="true" />
                            </div>
                            <input
                                ref={inputRef}
                                aria-label={t('command_palette.placeholder')}
                                className="flex-1 bg-transparent border-none outline-none text-base font-bold text-text-primary placeholder:text-text-muted text-start"
                                placeholder={t('command_palette.placeholder')}
                                value={query}
                                onChange={(e) => setQuery(e.target.value)}
                            />
                            <div className="hidden md:flex items-center gap-1 px-2.5 py-1 bg-surface-subtle rounded-lg text-xs font-bold text-text-muted">
                                <Command size={12} aria-hidden="true" />
                                <span>K</span>
                            </div>
                            <button
                                type="button"
                                onClick={onClose}
                                aria-label={t('common.close', 'Close')}
                                className="inline-flex min-h-9 min-w-9 items-center justify-center p-2 hover:bg-surface-hover rounded-full transition-colors cursor-pointer"
                            >
                                <X size={18} className="text-text-secondary" aria-hidden="true" />
                            </button>
                        </div>
                        
                        {/* Results Area */}
                        <div className="max-h-[50vh] overflow-y-auto p-3 custom-scrollbar">
                            {results.length > 0 ? (
                                <div className="space-y-4">
                                    {/* Grouped Results */}
                                    {Object.entries(
                                        results.reduce((acc, curr) => {
                                            if (!acc[curr.section]) acc[curr.section] = [];
                                            acc[curr.section].push(curr);
                                            return acc;
                                        }, {})
                                    ).map(([section, sectionItems]) => (
                                        <div key={section} className="space-y-1">
                                            <p className="text-xs font-bold text-text-muted px-3 mb-1.5 text-start">{section}</p>
                                            {sectionItems.map((res) => {
                                                const globalIndex = results.indexOf(res);
                                                const isSelected = selectedIndex === globalIndex;
                                                
                                                return (
                                                    <button
                                                        type="button"
                                                        key={res.id}
                                                        onClick={() => handleSelect(res.url)}
                                                        onMouseEnter={() => setSelectedIndex(globalIndex)}
                                                        className={`w-full flex items-center gap-3 p-3 rounded-xl transition-colors text-start group border relative cursor-pointer ${
                                                            isSelected 
                                                            ? 'bg-primary-50/70 dark:bg-primary-950/30 border-primary-200 dark:border-primary-800 shadow-low' 
                                                            : 'bg-transparent border-transparent hover:bg-surface-hover'
                                                        }`}
                                                    >
                                                        {isSelected && (
                                                            <motion.div 
                                                                layoutId="active-highlight"
                                                                className="absolute inset-0 bg-primary/[0.03] rounded-xl"
                                                                transition={{ type: 'spring', bounce: 0.2, duration: 0.6 }}
                                                            />
                                                        )}
                                                        <div className={`p-2.5 rounded-lg transition-colors ${
                                                            isSelected 
                                                            ? 'bg-primary-50 dark:bg-primary-950/50 text-primary-700 dark:text-primary-300' 
                                                            : 'bg-surface-subtle text-text-secondary'
                                                        }`}>
                                                            <res.icon size={18} aria-hidden="true" />
                                                        </div>
                                                        <div className="flex-1 min-w-0 relative">
                                                            <h4 className={`font-bold text-sm tracking-tight truncate ${
                                                                isSelected ? 'text-primary-700 dark:text-primary-300' : 'text-text-primary'
                                                            }`}>{res.title}</h4>
                                                            {res.subtitle && <p className="text-xs font-medium text-text-muted mt-0.5 tabular-nums">{res.subtitle}</p>}
                                                        </div>
                                                        <div className={`flex items-center gap-1.5 text-xs font-bold text-primary-700 dark:text-primary-400 transition-all transform ${
                                                            isSelected ? 'opacity-100 translate-x-0' : 'opacity-0 translate-x-2'
                                                        }`}>
                                                            {t('command_palette.go_to')}
                                                            <div className="bg-primary-50 dark:bg-primary-950/50 p-1 rounded-md">
                                                                <ArrowRight size={12} className="rtl:rotate-180" aria-hidden="true" />
                                                            </div>
                                                        </div>
                                                    </button>
                                                );
                                            })}
                                        </div>
                                    ))}
                                </div>
                            ) : query ? (
                                <div className="py-16 text-center">
                                    <div className="inline-flex p-5 rounded-card bg-surface-subtle mb-3">
                                        <Search size={32} className="text-text-muted" aria-hidden="true" />
                                    </div>
                                    <p className="text-text-primary font-bold text-base mb-1">{t('command_palette.no_results')}</p>
                                    <p className="text-text-secondary text-sm">{t('command_palette.no_results_desc', { query })}</p>
                                </div>
                            ) : (
                                <div className="space-y-4 px-2">
                                     <div>
                                        <p className="text-xs font-bold text-text-muted mb-3 text-start">{t('command_palette.quick_nav')}</p>
                                        <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                                            {[
                                                { title: t('command_palette.add_patient'), icon: Users, url: '/patients?action=new', color: 'text-blue-700 dark:text-blue-300', bg: 'bg-blue-50 dark:bg-blue-950/40' },
                                                { title: t('command_palette.new_appointment'), icon: Calendar, url: '/appointments?action=new', color: 'text-primary-700 dark:text-primary-300', bg: 'bg-primary-50 dark:bg-primary-950/40' },
                                                { title: t('command_palette.inventory_check'), icon: Package, url: '/inventory', color: 'text-amber-800 dark:text-amber-300', bg: 'bg-amber-50 dark:bg-amber-950/40' },
                                                { title: t('command_palette.settings'), icon: Settings, url: '/settings', color: 'text-text-secondary', bg: 'bg-surface-subtle' },
                                            ].map(item => (
                                                <button 
                                                    type="button"
                                                    key={item.title}
                                                    onClick={() => handleSelect(item.url)}
                                                    className="flex items-center gap-3 p-3.5 rounded-xl border border-border hover:border-primary-300 dark:hover:border-primary-700 hover:bg-surface-hover transition-colors text-start group cursor-pointer"
                                                >
                                                    <div className={`p-2.5 rounded-lg ${item.bg} ${item.color}`}>
                                                        <item.icon size={18} aria-hidden="true" />
                                                    </div>
                                                    <span className="font-bold text-sm text-text-primary">{item.title}</span>
                                                </button>
                                            ))}
                                        </div>
                                     </div>
                                </div>
                            )}
                        </div>
                        
                        {/* Footer */}
                        <div className="px-4 py-3 bg-surface-subtle border-t border-border flex justify-center gap-6">
                            <div className="flex items-center gap-2">
                                <kbd className="px-2 py-0.5 bg-surface border border-border rounded text-xs font-bold">ESC</kbd>
                                <span className="text-xs font-semibold text-text-muted">{t('command_palette.to_close')}</span>
                            </div>
                            <div className="flex items-center gap-2">
                                <kbd className="px-2 py-0.5 bg-surface border border-border rounded text-xs font-bold">↵</kbd>
                                <span className="text-xs font-semibold text-text-muted">{t('command_palette.to_select')}</span>
                            </div>
                        </div>
                    </motion.div>
                </div>
            )}
        </AnimatePresence>
    );
};

export default CommandPalette;
