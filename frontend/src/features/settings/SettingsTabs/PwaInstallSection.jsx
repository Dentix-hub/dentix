import { useTranslation } from 'react-i18next';
import { Download, Smartphone } from 'lucide-react';
import { usePwaInstall } from '@/pwa/usePwaInstall';
import { Button } from '@/shared/ui';

/**
 * Permanent "Install Dentix" entry in Settings (plan §9.2).
 * Always available when the platform supports installation, independent of
 * the banner dismissal cooldown.
 */
export default function PwaInstallSection() {
    const { t } = useTranslation();
    const {
        standalone,
        installed,
        androidPromptReady,
        iosInstructionsRelevant,
        promptInstall,
    } = usePwaInstall();

    if (standalone || installed) {
        return (
            <div className="rounded-card border border-emerald-200 bg-emerald-50/70 p-5 dark:border-emerald-900/50 dark:bg-emerald-950/20">
                <div className="mb-1 flex items-center gap-3 text-emerald-700 dark:text-emerald-400">
                    <Smartphone size={20} aria-hidden="true" />
                    <span className="font-bold">{t('settings.pwa.install_installed')}</span>
                </div>
                <p className="text-sm text-text-secondary">
                    {t('settings.pwa.install_installed_hint')}
                </p>
            </div>
        );
    }

    const canInstallHere = androidPromptReady || iosInstructionsRelevant;
    if (!canInstallHere) return null;

    return (
        <div className="rounded-card border border-border bg-surface-subtle/50 p-5">
            <div className="mb-2 flex items-center gap-3 text-text-primary">
                <Download size={20} className="text-primary" aria-hidden="true" />
                <span className="font-bold">{t('settings.pwa.install_title')}</span>
            </div>
            <p className="mb-4 text-sm text-text-secondary">
                {iosInstructionsRelevant
                    ? t('settings.pwa.install_ios_hint')
                    : t('settings.pwa.install_description')}
            </p>
            {androidPromptReady && (
                <Button
                    type="button"
                    variant="primary"
                    size="sm"
                    onClick={promptInstall}
                >
                    {t('settings.pwa.install_action')}
                </Button>
            )}
        </div>
    );
}
