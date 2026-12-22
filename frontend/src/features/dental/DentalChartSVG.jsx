import { memo, useEffect, useId, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { resolvePaletteColor } from '@/features/clinical-chart/domain/procedureChartPalette';
import { ROOT_VIEW_BOX, getRootGeometry } from '@/features/clinical-chart/rendering/rootGeometry';
import { getSurfaceGeometry } from '@/features/clinical-chart/rendering/surfaceGeometry';
import {
    CrownVisualLayers,
    RootVisualLayers,
} from '@/features/clinical-chart/rendering/ClinicalToothVisualLayers';
import ToothProcedureMarkers from '@/features/clinical-chart/rendering/ToothProcedureMarkers';
import {
    getBaseAnatomyOpacity,
    shouldHideNaturalRoots,
} from '@/features/clinical-chart/rendering/visualInstructionSelectors';
import {
    DEFAULT_CHART_NOTATION_MODE,
    getChartNotationConfig,
    resolveToothNotation,
} from '@/features/clinical-chart/domain/chartNotation';
import { toothToNumber } from '@/utils/toothUtils';

const TOOTH_PATHS = {
    upperMolarRight: "M10,5 C15,0 35,0 40,5 C45,15 45,35 40,45 C35,50 15,50 10,45 C5,35 5,15 10,5 Z M15,15 L20,20 M30,15 L25,20 M25,25 L25,35",
    upperPremolarRight: "M12,8 C17,3 33,3 38,8 C42,15 42,30 38,40 C33,45 17,45 12,40 C8,30 8,15 12,8 Z M25,15 L25,30",
    upperCanineRight: "M15,10 C20,5 30,5 35,10 C40,20 35,40 25,48 C15,40 10,20 15,10 Z",
    upperIncisorRight: "M10,10 C15,8 35,8 40,10 C42,20 40,40 35,45 C30,48 20,48 15,45 C10,40 8,20 10,10 Z",
    upperIncisorLeft: "M10,10 C15,8 35,8 40,10 C42,20 40,40 35,45 C30,48 20,48 15,45 C10,40 8,20 10,10 Z",
    upperCanineLeft: "M15,10 C20,5 30,5 35,10 C40,20 35,40 25,48 C15,40 10,20 15,10 Z",
    upperPremolarLeft: "M12,8 C17,3 33,3 38,8 C42,15 42,30 38,40 C33,45 17,45 12,40 C8,30 8,15 12,8 Z M25,15 L25,30",
    upperMolarLeft: "M10,5 C15,0 35,0 40,5 C45,15 45,35 40,45 C35,50 15,50 10,45 C5,35 5,15 10,5 Z M15,15 L20,20 M30,15 L25,20 M25,25 L25,35",
    lowerMolar: "M10,5 C15,0 35,0 40,5 C45,15 45,35 40,45 C35,50 15,50 10,45 C5,35 5,15 10,5 Z M15,15 L20,20 M30,15 L25,20 M25,25 L25,35",
    lowerPremolar: "M12,8 C17,3 33,3 38,8 C42,15 42,30 38,40 C33,45 17,45 12,40 C8,30 8,15 12,8 Z M25,15 L25,30",
    lowerCanine: "M15,10 C20,5 30,5 35,10 C40,20 35,40 25,48 C15,40 10,20 15,10 Z",
    lowerIncisor: "M15,12 C18,10 32,10 35,12 C36,20 35,35 32,40 C28,42 22,42 18,40 C15,35 14,20 15,12 Z",
};

const getToothPath = (id, isPediatric) => {
    if (isPediatric) {
        switch (id) {
            case 'A': return TOOTH_PATHS.upperMolarRight;
            case 'B': return TOOTH_PATHS.upperMolarRight;
            case 'C': return TOOTH_PATHS.upperCanineRight;
            case 'D': return TOOTH_PATHS.upperIncisorRight;
            case 'E': return TOOTH_PATHS.upperIncisorRight;
            case 'F': return TOOTH_PATHS.upperIncisorLeft;
            case 'G': return TOOTH_PATHS.upperIncisorLeft;
            case 'H': return TOOTH_PATHS.upperCanineLeft;
            case 'I': return TOOTH_PATHS.upperMolarLeft;
            case 'J': return TOOTH_PATHS.upperMolarLeft;
            case 'K': return TOOTH_PATHS.lowerMolar;
            case 'L': return TOOTH_PATHS.lowerMolar;
            case 'M': return TOOTH_PATHS.lowerCanine;
            case 'N': return TOOTH_PATHS.lowerIncisor;
            case 'O': return TOOTH_PATHS.lowerIncisor;
            case 'P': return TOOTH_PATHS.lowerIncisor;
            case 'Q': return TOOTH_PATHS.lowerIncisor;
            case 'R': return TOOTH_PATHS.lowerCanine;
            case 'S': return TOOTH_PATHS.lowerMolar;
            case 'T': return TOOTH_PATHS.lowerMolar;
            default: return TOOTH_PATHS.upperMolarRight;
        }
    }
    const number = parseInt(id, 10);
    if (number >= 1 && number <= 3) return TOOTH_PATHS.upperMolarRight;
    if (number >= 4 && number <= 5) return TOOTH_PATHS.upperPremolarRight;
    if (number === 6) return TOOTH_PATHS.upperCanineRight;
    if (number >= 7 && number <= 8) return TOOTH_PATHS.upperIncisorRight;
    if (number >= 9 && number <= 10) return TOOTH_PATHS.upperIncisorLeft;
    if (number === 11) return TOOTH_PATHS.upperCanineLeft;
    if (number >= 12 && number <= 13) return TOOTH_PATHS.upperPremolarLeft;
    if (number >= 14 && number <= 16) return TOOTH_PATHS.upperMolarLeft;
    if (number >= 17 && number <= 19) return TOOTH_PATHS.lowerMolar;
    if (number >= 20 && number <= 21) return TOOTH_PATHS.lowerPremolar;
    if (number === 22) return TOOTH_PATHS.lowerCanine;
    if (number >= 23 && number <= 26) return TOOTH_PATHS.lowerIncisor;
    if (number === 27) return TOOTH_PATHS.lowerCanine;
    if (number >= 28 && number <= 29) return TOOTH_PATHS.lowerPremolar;
    if (number >= 30 && number <= 32) return TOOTH_PATHS.lowerMolar;
    return TOOTH_PATHS.upperMolarRight;
};

const STATUS_STYLES = {
    Healthy: { fill: '#ffffff', stroke: '#94a3b8' },
    Decayed: { fill: '#fecaca', stroke: '#ef4444' },
    Filled: { fill: '#bfdbfe', stroke: '#3b82f6' },
    Missing: { fill: '#f1f5f9', stroke: '#e2e8f0', opacity: 0.3 },
    Crown: { fill: '#fef08a', stroke: '#eab308' },
    RootCanal: { fill: '#e9d5ff', stroke: '#a855f7' },
};
// Standard dental orientation (dentist facing patient, rendered inside dir="ltr"):
// - Screen left  = Patient's Right (FDI Q1/Q4 permanent, Q5/Q8 primary)
// - Screen right = Patient's Left  (FDI Q2/Q3 permanent, Q6/Q7 primary)
const ADULT_LAYOUT = Object.freeze({
    upperScreenLeft: Object.freeze([1, 2, 3, 4, 5, 6, 7, 8]),          // FDI 18..11 (UR8..UR1)
    upperScreenRight: Object.freeze([9, 10, 11, 12, 13, 14, 15, 16]),  // FDI 21..28 (UL1..UL8)
    lowerScreenLeft: Object.freeze([32, 31, 30, 29, 28, 27, 26, 25]),  // FDI 48..41 (LR8..LR1)
    lowerScreenRight: Object.freeze([24, 23, 22, 21, 20, 19, 18, 17]), // FDI 31..38 (LL1..LL8)
});

const PRIMARY_LAYOUT = Object.freeze({
    upperScreenLeft: Object.freeze(['A', 'B', 'C', 'D', 'E']),  // FDI 55..51 (UR E..UR A)
    upperScreenRight: Object.freeze(['F', 'G', 'H', 'I', 'J']), // FDI 61..65 (UL A..UL E)
    lowerScreenLeft: Object.freeze(['T', 'S', 'R', 'Q', 'P']),  // FDI 85..81 (LR E..LR A)
    lowerScreenRight: Object.freeze(['O', 'N', 'M', 'L', 'K']), // FDI 71..75 (LL A..LL E)
});

const createLayoutEntry = (sourceId) => Object.freeze({
    sourceId,
    toothKey: String(toothToNumber(sourceId)),
    isPediatric: typeof sourceId === 'string',
});

const createLegacyLayout = (isPediatric) => {
    const sourceLayout = isPediatric ? PRIMARY_LAYOUT : ADULT_LAYOUT;
    return Object.freeze(Object.fromEntries(Object.entries(sourceLayout).map(([quadrant, sourceIds]) => [
        quadrant,
        Object.freeze(sourceIds.map(createLayoutEntry)),
    ])));
};

const createMixedRows = (toothOrder) => {
    const included = new Set(toothOrder.map(String));
    const permanent = createLegacyLayout(false);
    const primary = createLegacyLayout(true);
    // Primary A–E occupy the corresponding 1–5 positions. Empty slots retain
    // alignment with the permanent dentition without inventing extra teeth.
    const padLeft = (teeth) => [null, null, null, ...teeth];
    const padRight = (teeth) => [...teeth, null, null, null];
    return [
        { id: 'permanent-upper', arch: 'upper', primary: false, left: permanent.upperScreenLeft, right: permanent.upperScreenRight },
        { id: 'primary-upper', arch: 'upper', primary: true, left: padLeft(primary.upperScreenLeft), right: padRight(primary.upperScreenRight) },
        { id: 'primary-lower', arch: 'lower', primary: true, left: padLeft(primary.lowerScreenLeft), right: padRight(primary.lowerScreenRight) },
        { id: 'permanent-lower', arch: 'lower', primary: false, left: permanent.lowerScreenLeft, right: permanent.lowerScreenRight },
    ].map((row) => ({
        ...row,
        left: row.left.map((tooth) => tooth && included.has(tooth.toothKey) ? tooth : null),
        right: row.right.map((tooth) => tooth && included.has(tooth.toothKey) ? tooth : null),
    })).filter((row) => [...row.left, ...row.right].some(Boolean));
};

const ToothRootLayer = memo(function ToothRootLayer({ toothKey, arch, opacity, toothVisual }) {
    const roots = getRootGeometry(toothKey);
    const { x: rootScaleX, y: rootScaleY } = roots[0].displayScale;
    const rootScaleTransform = `translate(25 0) scale(${rootScaleX} ${rootScaleY}) translate(-25 0)`;
    const baseOpacity = shouldHideNaturalRoots(toothVisual)
        ? 0
        : getBaseAnatomyOpacity(toothVisual);

    return (
        <svg
            aria-hidden="true"
            className={`pointer-events-none absolute w-full h-auto ${arch === 'upper' ? 'top-0' : 'bottom-0'}`}
            data-layer="roots"
            data-root-count={roots.length}
            data-tooth-key={toothKey}
            height="48"
            opacity={opacity}
            viewBox={ROOT_VIEW_BOX}
            width="50"
        >
            <g data-root-orientation="apical" transform={arch === 'upper' ? 'rotate(180 25 24)' : undefined}>
                <g data-root-scale={`${rootScaleX} ${rootScaleY}`} transform={rootScaleTransform}>
                    <g data-layer-index="0" data-layer-role="base-anatomy" opacity={baseOpacity}>
                        {roots.map((root) => (
                            <path
                                d={root.path}
                                fill={root.style.fill}
                                key={root.outlineRef}
                                stroke={root.style.stroke}
                                strokeLinejoin="round"
                                strokeWidth={root.style.strokeWidth}
                            />
                        ))}
                    </g>
                    <RootVisualLayers roots={roots} toothVisual={toothVisual} />
                </g>
            </g>
        </svg>
    );
});

const ToothSurfaceLayer = memo(function ToothSurfaceLayer({
    toothKey,
    toothNumber,
    toothLabel,
    clipPathId,
    selectedSurfaceCode,
    selectedSurfaceCodes = [],
    onSurfaceClick,
    disabled,
}) {
    const geometry = getSurfaceGeometry(toothKey);

    const emitSelection = (event, surfaceCode) => {
        event.preventDefault();
        event.stopPropagation();
        if (disabled) return;
        onSurfaceClick?.({ toothKey, toothNumber, surfaceCode });
    };

    return (
        <g
            clipPath={`url(#${clipPathId})`}
            data-layer="surfaces"
            data-layer-index="5"
            data-layer-role="selection-focus"
            data-surface-model={geometry.model}
        >
            {geometry.surfaces.map((surface) => {
                const isSelected = (Array.isArray(selectedSurfaceCodes) && selectedSurfaceCodes.includes(surface.surfaceCode))
                    || selectedSurfaceCode === surface.surfaceCode;
                return (
                    <path
                        aria-label={`Tooth ${toothLabel} — ${surface.label} (${surface.surfaceCode})`}
                        aria-disabled={disabled}
                        aria-pressed={isSelected}
                        data-selected={isSelected ? 'true' : 'false'}
                        className={disabled
                            ? 'cursor-not-allowed fill-slate-100 stroke-slate-300 outline-none'
                            : (isSelected
                            ? 'cursor-pointer fill-blue-200 stroke-blue-600 outline-none transition-colors duration-150'
                            : 'cursor-pointer fill-transparent stroke-transparent outline-none transition-colors duration-150 hover:fill-blue-100 hover:stroke-blue-400 focus:fill-blue-100 focus:stroke-blue-500')}
                        d={surface.path}
                        data-region={surface.region}
                        data-surface-code={surface.surfaceCode}
                        key={surface.surfaceCode}
                        onClick={(event) => emitSelection(event, surface.surfaceCode)}
                        onKeyDown={(event) => {
                            if (event.key === 'Enter' || event.key === ' ') emitSelection(event, surface.surfaceCode);
                        }}
                        role="button"
                        strokeLinejoin="round"
                        strokeWidth="1.25"
                        tabIndex={disabled ? -1 : 0}
                        vectorEffect="non-scaling-stroke"
                    />
                );
            })}
        </g>
    );
});

const SVGTooth = memo(function SVGTooth({
    number,
    toothKey: explicitToothKey,
    status,
    onClick,
    isPediatric,
    showRoots,
    arch,
    enableSurfaceSelection,
    selectedSurface,
    selectedToothKeys = [],
    selectedSurfacesByTooth = {},
    onSurfaceClick,
    readOnly,
    toothVisual,
    notationMode,
    planOverlayTooth = null,
    labStatusTooth = null,
}) {
    const reactId = useId();
    const path = getToothPath(number, isPediatric);
    const condition = status?.condition || null;
    const style = (condition && STATUS_STYLES[condition]) || STATUS_STYLES.Healthy;
    const disabled = Boolean(status?.disabled);
    const toothKey = explicitToothKey ?? String(toothToNumber(number));
    const notation = resolveToothNotation({
        toothKey,
        notationMode,
    });
    const toothLabel = notation.label;
    const isSelected = Boolean(
        status?.selection?.isSelected
        || (Array.isArray(selectedToothKeys) && selectedToothKeys.includes(toothKey))
        || selectedSurface?.toothKey === toothKey,
    );
    const surfaceTargets = Array.isArray(status?.selection?.targets)
        ? status.selection.targets.filter((t) => t.kind === 'surface').map((t) => t.surfaceCode)
        : [];
    const directSurfaces = selectedSurfacesByTooth?.[toothKey] || [];
    const legacySingle = selectedSurface?.toothKey === toothKey && selectedSurface.surfaceCode ? [selectedSurface.surfaceCode] : [];
    const toothSelectedSurfaces = Array.from(new Set([...surfaceTargets, ...directSurfaces, ...legacySingle]));
    const toothMarkers = status?.markers ?? toothVisual?.markers ?? [];
    const markerOverflowCount = status?.markerOverflowCount ?? toothVisual?.markerOverflowCount ?? 0;
    const crownClipId = `dentix-crown-${reactId.replace(/:/g, '')}`;
    const crownBaseOpacity = getBaseAnatomyOpacity(toothVisual);
    const needsCrownClip = enableSurfaceSelection || (toothVisual?.instructions.length ?? 0) > 0;
    const crownSvg = (
        <svg
            aria-hidden={enableSurfaceSelection ? undefined : true}
            aria-pressed={isSelected}
            className={`w-full h-auto ${showRoots ? `absolute ${arch === 'upper' ? 'bottom-0' : 'top-0'}` : ''} transform transition-transform duration-200 group-hover:scale-105 group-focus-visible:scale-105`}
            data-layer="crown"
            data-selected={isSelected ? 'true' : 'false'}
            data-tooth-key={toothKey}
            height="60"
            viewBox="0 0 50 60"
            width="50"
        >
            <g data-crown-scale="1">
                <g data-crown-orientation="baseline">
                    <g data-layer-index="0" data-layer-role="base-anatomy" opacity={crownBaseOpacity}>
                        <path
                            d={path}
                            fill={style.fill}
                            stroke={style.stroke}
                            strokeWidth="2"
                            className="transition-colors duration-300"
                        />
                    </g>
                    {needsCrownClip && (
                        <defs>
                            <clipPath id={crownClipId}>
                                <path d={path} />
                            </clipPath>
                        </defs>
                    )}
                    {condition === 'Decayed' && (
                        <circle
                            cx={25}
                            cy={25}
                            r={5}
                            fill="#ef4444"
                        />
                    )}
                    <CrownVisualLayers
                        crownClipId={crownClipId}
                        crownPath={path}
                        toothKey={toothKey}
                        toothVisual={toothVisual}
                    />
                    {enableSurfaceSelection && (
                        <ToothSurfaceLayer
                            toothKey={toothKey}
                            toothNumber={number}
                            toothLabel={toothLabel}
                            clipPathId={crownClipId}
                            selectedSurfaceCode={selectedSurface?.toothKey === toothKey ? selectedSurface.surfaceCode : null}
                            selectedSurfaceCodes={toothSelectedSurfaces}
                            onSurfaceClick={onSurfaceClick}
                            disabled={disabled}
                        />
                    )}
                    <ToothProcedureMarkers
                        arch={arch}
                        markers={toothMarkers}
                        overflowCount={markerOverflowCount}
                        toothKey={toothKey}
                    />
                </g>
            </g>
        </svg>
    );

    const toothContent = (
        <>
            {planOverlayTooth && (
                <span
                    data-testid={`plan-overlay-tooth-badge-${toothKey}`}
                    title={`${planOverlayTooth.phaseName}: ${(planOverlayTooth.procedureCodes || []).join(', ')}${planOverlayTooth.status ? ` (${planOverlayTooth.status})` : ''}`}
                    className="absolute -top-2 z-10 inline-flex items-center justify-center gap-0.5 rounded-full px-1.5 py-0.5 text-[9px] font-black uppercase text-white shadow-sm ring-1 ring-white dark:ring-slate-900"
                    style={{ backgroundColor: planOverlayTooth.status === 'completed' ? '#059669' : planOverlayTooth.color }}
                >
                    <span>{planOverlayTooth.badge || `P${planOverlayTooth.phaseIndex + 1}`}</span>
                    {planOverlayTooth.status === 'completed' && (
                        <span data-testid={`plan-overlay-check-${toothKey}`} aria-label="Completed" className="text-[10px] leading-none">✓</span>
                    )}
                    {planOverlayTooth.status === 'active' && (
                        <span data-testid={`plan-overlay-active-${toothKey}`} aria-label="Active" className="text-[8px] leading-none">●</span>
                    )}
                </span>
            )}
            {Boolean(labStatusTooth && (labStatusTooth === 'lab_ready' || labStatusTooth.isReady === true || labStatusTooth.status === 'lab_ready')) && (
                <span
                    data-testid={`lab-status-tooth-badge-${toothKey}`}
                    title={labStatusTooth.title || 'Lab Ready'}
                    className="absolute -top-2 z-10 inline-flex items-center justify-center rounded-full px-1.5 py-0.5 text-[9px] font-black uppercase text-white shadow-sm ring-1 ring-white dark:ring-slate-900 bg-emerald-600"
                >
                    {labStatusTooth.badge || 'LAB READY'}
                </span>
            )}
            {showRoots ? (
                <span
                    aria-hidden={enableSurfaceSelection ? undefined : true}
                    className={`relative block w-[42px] xl:w-[44px] 2xl:w-[50px] ${arch === 'upper' ? 'h-[82px] xl:h-[86px] 2xl:h-[96px]' : 'h-[70px] xl:h-[74px] 2xl:h-[82px]'}`}
                >
                    <ToothRootLayer toothKey={toothKey} arch={arch} opacity={style.opacity} toothVisual={toothVisual} />
                    {crownSvg}
                </span>
            ) : crownSvg}
            <span className="mt-1 flex w-full flex-col items-center">
                <span
                    className="w-full whitespace-nowrap border-t border-slate-300 dark:border-slate-700 pt-1 text-center font-mono text-xs xl:text-sm font-bold leading-none text-slate-600 dark:text-slate-300"
                    data-layer="notation-label"
                    data-notation-mode={notation.mode}
                    data-tooth-key={notation.toothKey}
                >
                    {toothLabel}
                </span>
            </span>
        </>
    );

    const overlayStyle = planOverlayTooth
        ? {
            outline: `2px ${planOverlayTooth.status === 'completed' ? 'dashed' : 'solid'} ${planOverlayTooth.status === 'completed' ? '#059669' : planOverlayTooth.color}`,
            outlineOffset: '2px',
            backgroundColor: `${planOverlayTooth.status === 'completed' ? '#059669' : planOverlayTooth.color}15`,
        }
        : undefined;

    const toothClassName = `group relative flex w-[42px] min-w-[42px] xl:w-[44px] xl:min-w-[44px] 2xl:w-[50px] 2xl:min-w-[50px] shrink-0 flex-col items-center gap-1 rounded-lg pb-1 focus-visible:ring-focus ${showRoots ? (arch === 'upper' ? 'min-h-[100px] xl:min-h-[104px] 2xl:min-h-[112px]' : 'min-h-[86px] xl:min-h-[90px] 2xl:min-h-[98px]') : 'min-h-[68px] xl:min-h-[72px] 2xl:min-h-[76px]'}`;

    if (enableSurfaceSelection) {
        return (
            <div
                className={`${toothClassName} cursor-pointer ${isSelected ? 'ring-2 ring-blue-500 rounded-lg bg-blue-50/50 dark:bg-blue-950/30' : ''}`}
                style={overlayStyle}
                role="group"
                aria-disabled={disabled}
                aria-pressed={isSelected}
                data-selected={isSelected ? 'true' : 'false'}
                data-tooth-key={toothKey}
                aria-label={`Tooth ${toothLabel} surfaces`}
                onClick={() => onClick?.(number)}
            >
                {toothContent}
            </div>
        );
    }

    if (readOnly) {
        return (
            <div
                aria-label={condition ? `Tooth ${toothLabel} — ${condition}` : `Tooth ${toothLabel}`}
                className={`${toothClassName} cursor-default`}
                style={overlayStyle}
            >
                {toothContent}
            </div>
        );
    }

    return (
        <button
            type="button"
            className={`${toothClassName} cursor-pointer ${isSelected ? 'ring-2 ring-blue-500 rounded-lg bg-blue-50/50 dark:bg-blue-950/30' : ''}`}
            style={overlayStyle}
            disabled={disabled}
            onClick={() => onClick(number)}
            aria-pressed={isSelected}
            data-selected={isSelected ? 'true' : 'false'}
            data-tooth-key={toothKey}
            aria-label={condition ? `Tooth ${toothLabel} — ${condition}` : `Tooth ${toothLabel}`}
        >
            {toothContent}
        </button>
    );
});

const BridgeConnectorOverlay = memo(function BridgeConnectorOverlay({
    arch,
    archToothKeys,
    bridgeSpans,
    rowRef,
}) {
    const [measurement, setMeasurement] = useState(null);

    const activeSpans = (Array.isArray(bridgeSpans) ? bridgeSpans : [])
        .map((span) => {
            const unitByKey = new Map(
                (span?.units || []).map((u) => [String(u.toothKey), u])
            );
            const matched = [];
            archToothKeys.forEach((tk, slotIndex) => {
                if (!tk) return;
                const key = String(tk);
                if (unitByKey.has(key)) {
                    matched.push({ ...unitByKey.get(key), toothKey: key, slotIndex });
                }
            });
            return matched.length >= 2 ? { ...span, matched } : null;
        })
        .filter(Boolean);

    const spanKey = activeSpans
        .map((s) => `${s.bridgeId}:${s.matched.map((u) => `${u.toothKey}=${u.targetRole || ''}`).join(',')}`)
        .join('|');

    useEffect(() => {
        if (activeSpans.length === 0) {
            setMeasurement(null);
            return undefined;
        }
        const measure = () => {
            const container = rowRef.current;
            if (!container) return;
            const containerRect = container.getBoundingClientRect();
            if (!containerRect || containerRect.width <= 0 || containerRect.height <= 0) {
                setMeasurement(null);
                return;
            }
            const centers = {};
            activeSpans.forEach((span) => {
                span.matched.forEach((u) => {
                    if (centers[u.toothKey]) return;
                    const el = container.querySelector(`svg[data-layer="crown"][data-tooth-key="${u.toothKey}"]`)
                        || container.querySelector(`[data-tooth-key="${u.toothKey}"]`);
                    if (!el) return;
                    const rect = el.getBoundingClientRect();
                    if (rect.width <= 0 && rect.height <= 0) return;
                    centers[u.toothKey] = {
                        x: rect.left + (rect.width / 2) - containerRect.left,
                        y: rect.top + (rect.height / 2) - containerRect.top,
                    };
                });
            });
            setMeasurement({
                width: containerRect.width,
                height: containerRect.height,
                centers,
            });
        };

        measure();
        if (typeof ResizeObserver === 'undefined' || !rowRef.current) {
            return undefined;
        }
        const observer = new ResizeObserver(measure);
        observer.observe(rowRef.current);
        return () => observer.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [spanKey, rowRef]);

    if (activeSpans.length === 0) return null;

    const totalSlots = Math.max(archToothKeys.length, 1);
    const usePixels = Boolean(measurement && measurement.width > 0 && measurement.height > 0);
    const viewBox = usePixels ? `0 0 ${measurement.width} ${measurement.height}` : '0 0 100 100';
    const fallbackY = arch === 'upper' ? 35 : 65;

    return (
        <svg
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 h-full w-full overflow-visible"
            data-arch={arch}
            data-layer="bridge-connectors"
            preserveAspectRatio={usePixels ? undefined : 'none'}
            viewBox={viewBox}
        >
            {activeSpans.map((span) => {
                const isPending = span.phase === 'planned' || span.phase === 'active';
                const palette = resolvePaletteColor(span.styleColorKey);
                const stroke = palette?.stroke || (isPending ? '#9333ea' : '#6b21a8');
                const points = span.matched.map((u) => {
                    const measured = usePixels ? measurement.centers?.[u.toothKey] : null;
                    if (measured) return { ...u, x: measured.x, y: measured.y };
                    return {
                        ...u,
                        x: ((u.slotIndex + 0.5) / totalSlots) * 100,
                        y: fallbackY,
                    };
                });
                const polylinePoints = points.map((p) => `${p.x},${p.y}`).join(' ');
                const r = usePixels ? 3.5 : 1.1;

                return (
                    <g
                        data-bridge-id={span.bridgeId}
                        data-bridge-teeth={span.matched.map((u) => u.toothKey).join(',')}
                        data-phase={span.phase}
                        key={span.bridgeId}
                    >
                        <polyline
                            fill="none"
                            opacity={isPending ? 0.72 : 0.88}
                            points={polylinePoints}
                            stroke={stroke}
                            strokeDasharray={isPending ? (usePixels ? '5 3' : '2 1.2') : undefined}
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            strokeWidth={usePixels ? 2.6 : 0.9}
                        />
                        {points.map((p) => (
                            <circle
                                cx={p.x}
                                cy={p.y}
                                data-target-role={p.targetRole ?? undefined}
                                fill={p.targetRole === 'pontic' ? '#ffffff' : stroke}
                                key={p.toothKey}
                                r={r}
                                stroke={stroke}
                                strokeWidth={usePixels ? 1.5 : 0.45}
                            />
                        ))}
                    </g>
                );
            })}
        </svg>
    );
});

const ArchRowContainer = ({ arch, archToothKeys, bridgeSpans, className, dataAttrs, children }) => {
    const rowRef = useRef(null);
    return (
        <div className={className} ref={rowRef} {...dataAttrs}>
            {children}
            <BridgeConnectorOverlay
                arch={arch}
                archToothKeys={archToothKeys}
                bridgeSpans={bridgeSpans}
                rowRef={rowRef}
            />
        </div>
    );
};

export default memo(function DentalChartSVG({
    teethStatus,
    toothVisuals = {},
    onToothClick,
    isPediatric,
    toothOrder,
    showRoots = false,
    enableSurfaceSelection = false,
    selectedSurface = null,
    selectedToothKeys = [],
    selectedSurfacesByTooth = {},
    onSurfaceClick,
    readOnly = false,
    notationMode = DEFAULT_CHART_NOTATION_MODE,
    planOverlay = null,
    labStatusByTooth = null,
    bridgeSpans = [],
}) {
    const { t, i18n } = useTranslation();
    const isRtl = Boolean(i18n?.language?.startsWith('ar'));
    const isMixedDentition = Array.isArray(toothOrder);
    const layout = createLegacyLayout(isPediatric);
    const mixedRows = isMixedDentition ? createMixedRows(toothOrder) : [];
    const chartMinWidth = isMixedDentition
        ? 'min-w-[600px]'
        : (isPediatric ? 'min-w-[440px]' : 'min-w-[700px]');
    const chartTitle = isMixedDentition
        ? t('dental_chart.mixed', 'مخطط الأسنان (مختلط)')
        : (isPediatric ? t('dental_chart.pediatric', 'مخطط الأسنان (أطفال)') : t('dental_chart.adult', 'مخطط الأسنان (بالغين)'));
    const surfaceSelectionEnabled = enableSurfaceSelection && !readOnly;
    const notationConfig = getChartNotationConfig(notationMode);
    const renderTooth = (tooth, arch) => (
        <SVGTooth
            arch={arch}
            enableSurfaceSelection={surfaceSelectionEnabled}
            isPediatric={tooth.isPediatric}
            key={tooth.toothKey}
            notationMode={notationMode}
            number={tooth.sourceId}
            onClick={onToothClick}
            onSurfaceClick={onSurfaceClick}
            readOnly={readOnly}
            selectedSurface={selectedSurface}
            selectedToothKeys={selectedToothKeys}
            selectedSurfacesByTooth={selectedSurfacesByTooth}
            showRoots={showRoots}
            status={teethStatus[tooth.toothKey]}
            toothKey={tooth.toothKey}
            toothVisual={toothVisuals[tooth.toothKey]}
            planOverlayTooth={planOverlay?.teeth?.[tooth.toothKey] || null}
            labStatusTooth={labStatusByTooth?.[tooth.toothKey] || null}
        />
    );


    return (
        <div
            className="min-w-0 rounded-2xl bg-slate-50 dark:bg-slate-900/70 dark:border dark:border-slate-800 p-3 text-center shadow-inner sm:rounded-3xl sm:p-4 lg:p-5"
            data-dentition={isMixedDentition ? 'mixed' : (isPediatric ? 'primary' : 'permanent')}
            data-interaction-mode={readOnly ? 'read-only' : 'edit'}
            data-notation-mode={notationMode}
        >
            <h3 className="mb-7 text-lg font-bold text-slate-800 dark:text-slate-100 sm:mb-8">
                {chartTitle}
                <span className="mt-1 block text-xs font-normal text-slate-500 dark:text-slate-400">{notationConfig.displayName}</span>
            </h3>

            <div
                aria-label={chartTitle}
                className="min-w-0 overflow-x-auto overflow-y-hidden overscroll-x-contain rounded-xl outline-none touch-pan-x touch-pan-y focus-visible:ring-2 focus-visible:ring-blue-600 focus-visible:ring-offset-2"
                data-chart-scroll-viewport
                role="region"
                tabIndex={0}
            >
                <div className={chartMinWidth + ' inline-flex flex-col pt-3 pb-2'} dir="ltr">
                    <div
                        className="mb-3 grid grid-cols-2 items-center px-1.5 text-xs font-semibold text-slate-500 dark:text-slate-400 sm:px-2 2xl:px-4"
                        data-chart-orientation-header
                    >
                        <span className="text-left" data-chart-side="patient-right">
                            {t('dental_chart.patient_right', 'يمين المريض (R)')}
                        </span>
                        <span className="text-right" data-chart-side="patient-left">
                            {t('dental_chart.patient_left', 'يسار المريض (L)')}
                        </span>
                    </div>
                    {isMixedDentition ? (
                        <div className="inline-flex flex-col gap-5">
                            {mixedRows.map((row) => (
                                <div key={row.id} data-dentition-row={row.id}>
                                    <p className="mb-2 text-xs font-medium text-slate-500 dark:text-slate-400">
                                        {row.primary
                                            ? t('dental_chart.primary_teeth', 'Primary teeth')
                                            : t('dental_chart.permanent_teeth', 'Permanent teeth')}
                                    </p>
                                    <ArchRowContainer
                                        arch={row.arch}
                                        archToothKeys={[
                                            ...row.left.map((item) => item?.toothKey ?? null),
                                            ...row.right.map((item) => item?.toothKey ?? null),
                                        ]}
                                        bridgeSpans={bridgeSpans}
                                        className="relative flex justify-center gap-1"
                                    >
                                        <div className="absolute inset-y-0 start-1/2 w-0.5 bg-slate-300 dark:bg-slate-700" aria-hidden="true" />
                                        <div className={`absolute inset-x-0 h-0.5 bg-slate-300 dark:bg-slate-700 ${row.arch === 'upper' ? 'bottom-0' : 'top-0'}`} aria-hidden="true" />
                                        {['left', 'right'].map((side) => (
                                            <div
                                                key={side}
                                                data-chart-quadrant={side}
                                                className={`grid grid-cols-8 gap-0.5 px-1.5 sm:px-2 2xl:gap-1 2xl:px-4 ${row.arch === 'upper' ? 'pb-4' : 'pt-4'}`}
                                            >
                                                {row[side].map((tooth, index) => (
                                                    <div key={index} className="w-[42px] min-w-[42px] xl:w-[44px] xl:min-w-[44px] 2xl:w-[50px] 2xl:min-w-[50px] pb-2" data-tooth-slot={index}>
                                                        {tooth ? renderTooth(tooth, row.arch) : null}
                                                    </div>
                                                ))}
                                            </div>
                                        ))}
                                    </ArchRowContainer>
                                </div>
                            ))}
                        </div>
                    ) : (
                    <div className="inline-flex flex-col gap-8 sm:gap-10">
                        <ArchRowContainer
                            arch="upper"
                            archToothKeys={[
                                ...layout.upperScreenLeft.map((item) => item.toothKey),
                                ...layout.upperScreenRight.map((item) => item.toothKey),
                            ]}
                            bridgeSpans={bridgeSpans}
                            className="relative flex justify-center gap-1"
                            dataAttrs={{ 'data-arch': 'upper' }}
                        >
                            <div className="absolute inset-y-0 start-1/2 w-0.5 bg-slate-300 dark:bg-slate-700" aria-hidden="true" />
                            <div className="absolute inset-x-0 bottom-0 h-0.5 bg-slate-300 dark:bg-slate-700" aria-hidden="true" />
                            <div className="flex gap-0.5 px-1.5 pb-4 sm:px-2 2xl:gap-1 2xl:px-4">
                                {layout.upperScreenLeft.map((tooth) => renderTooth(tooth, 'upper'))}
                            </div>
                            <div className="w-0.5" />
                            <div className="flex gap-0.5 px-1.5 pb-4 sm:px-2 2xl:gap-1 2xl:px-4">
                                {layout.upperScreenRight.map((tooth) => renderTooth(tooth, 'upper'))}
                            </div>
                        </ArchRowContainer>

                        <ArchRowContainer
                            arch="lower"
                            archToothKeys={[
                                ...layout.lowerScreenLeft.map((item) => item.toothKey),
                                ...layout.lowerScreenRight.map((item) => item.toothKey),
                            ]}
                            bridgeSpans={bridgeSpans}
                            className="relative flex justify-center gap-1"
                            dataAttrs={{ 'data-arch': 'lower' }}
                        >
                            <div className="absolute inset-y-0 start-1/2 w-0.5 bg-slate-300 dark:bg-slate-700" aria-hidden="true" />
                            <div className="absolute inset-x-0 top-0 h-0.5 bg-slate-300 dark:bg-slate-700" aria-hidden="true" />
                            <div className="flex gap-0.5 px-1.5 pt-4 pb-3 sm:px-2 2xl:gap-1 2xl:px-4">
                                {layout.lowerScreenLeft.map((tooth) => renderTooth(tooth, 'lower'))}
                            </div>
                            <div className="w-0.5" />
                            <div className="flex gap-0.5 px-1.5 pt-4 pb-3 sm:px-2 2xl:gap-1 2xl:px-4">
                                {layout.lowerScreenRight.map((tooth) => renderTooth(tooth, 'lower'))}
                            </div>
                        </ArchRowContainer>
                    </div>
                    )}
                </div>
            </div>

            <div className="mt-10 flex flex-wrap justify-center gap-3 border-t border-slate-200 dark:border-slate-800 pt-5 text-sm sm:mt-12 sm:gap-6 sm:pt-6" dir={isRtl ? 'rtl' : 'ltr'}>
                {Object.entries(STATUS_STYLES).map(([status, statusStyle]) => (
                    <div key={status} className="flex min-h-8 items-center gap-2">
                        <div className="h-5 w-5 shrink-0 rounded-full border shadow-sm" style={{ backgroundColor: statusStyle.fill, borderColor: statusStyle.stroke, borderWidth: 2 }} aria-hidden="true" />
                        <span className="font-medium text-slate-600 dark:text-slate-300">
                            {status === 'Healthy' ? t('dental_chart.status_healthy', 'سليم') :
                                status === 'Decayed' ? t('dental_chart.status_decayed', 'تسوس') :
                                    status === 'Filled' ? t('dental_chart.status_filled', 'حشو') :
                                        status === 'Missing' ? t('dental_chart.status_missing', 'مخلوع') :
                                            status === 'Crown' ? t('dental_chart.status_crown', 'طربوش') : t('dental_chart.status_endo', 'عصب')}
                        </span>
                    </div>
                ))}
            </div>
        </div>
    );
});
