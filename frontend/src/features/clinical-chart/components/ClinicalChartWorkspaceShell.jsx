import { CLINICAL_CHART_LOCALES } from './clinicalChartWorkspaceCopy';

const LEGEND_ITEMS = Object.freeze([
    Object.freeze({ key: 'caries', color: '#b91c1c' }),
    Object.freeze({ key: 'composite', color: '#2563eb' }),
    Object.freeze({ key: 'endodontic', color: '#7c3aed' }),
    Object.freeze({ key: 'prosthetic', color: '#ca8a04' }),
    Object.freeze({ key: 'implant', color: '#0f766e' }),
    Object.freeze({ key: 'missing', color: '#64748b' }),
]);

export default function ClinicalChartWorkspaceShell({ copy, locale, onLocaleChange }) {
    return (
        <header className="mb-5 rounded-card border border-border bg-surface p-4 sm:p-6">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                <div>
                    <p className="text-sm font-semibold text-primary">{copy.eyebrow}</p>
                    <h1 className="mt-1 text-type-page text-text-primary">
                        {copy.workspaceTitle}
                    </h1>
                    <p className="mt-2 max-w-3xl text-sm leading-6 text-text-secondary">
                        {copy.workspaceDescription}
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <div aria-label="Language / اللغة" className="flex rounded-control border border-border bg-surface-subtle p-1" role="group">
                        {Object.values(CLINICAL_CHART_LOCALES).map((localeOption) => (
                            <button
                                aria-pressed={locale === localeOption}
                                className="min-h-9 rounded-control px-3 text-sm font-semibold text-text-secondary outline-none transition-colors hover:bg-surface hover:text-text-primary focus-visible:ring-2 focus-visible:ring-primary/40"
                                key={localeOption}
                                onClick={() => onLocaleChange(localeOption)}
                                type="button"
                            >
                                {localeOption === CLINICAL_CHART_LOCALES.AR ? 'العربية' : 'English'}
                            </button>
                        ))}
                    </div>
                    <span className="w-fit rounded-control border border-border bg-surface-subtle px-2.5 py-1 text-xs font-medium text-text-secondary">
                        {copy.readOnly}
                    </span>
                </div>
            </div>

            <div aria-label={copy.legendLabel} className="mt-4 flex flex-wrap gap-x-5 gap-y-2 border-t border-border pt-4" role="list">
                {LEGEND_ITEMS.map(({ key, color }) => (
                    <div className="flex items-center gap-2 text-sm text-text-secondary" key={key} role="listitem">
                        <span aria-hidden="true" className="h-3 w-3 rounded-full border border-black/10" style={{ backgroundColor: color }} />
                        <span>{copy.legend[key]}</span>
                    </div>
                ))}
            </div>
        </header>
    );
}
