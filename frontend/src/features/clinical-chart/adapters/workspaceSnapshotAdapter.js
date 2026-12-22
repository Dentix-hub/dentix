import {
    createClinicalChartProjection,
    PROJECTION_DENTITIONS,
    PROJECTION_TARGET_KINDS,
    PROJECTION_TARGET_ROLES,
    PROJECTION_VISUAL_PHASES,
} from '../domain/clinicalChartProjection';
import { sortTeethAnatomically } from '@/utils/toothUtils';
import {
    FINDING_CODES,
    PROCEDURE_CODES,
    TOOTH_LIFECYCLE_CODES,
} from '../domain/clinicalVisualCodes';
import {
    DENTAL_ANATOMY_REGISTRY,
    PERMANENT_TOOTH_KEYS,
    PRIMARY_TOOTH_KEYS,
} from '../domain/dentalAnatomyRegistry';
import { DEFAULT_CHART_NOTATION_MODE } from '../domain/chartNotation';
import {
    CHART_INTERACTION_MODES,
    createClinicalChartRendererInput,
} from '../rendering/ClinicalChartRendererAdapter';

const ALLOWED_FINDINGS = new Set(Object.values(FINDING_CODES));
const ALLOWED_PROCEDURES = new Set(Object.values(PROCEDURE_CODES));
const ALLOWED_LIFECYCLES = new Set(Object.values(TOOTH_LIFECYCLE_CODES));
const ALLOWED_TARGET_ROLES = new Set(Object.values(PROJECTION_TARGET_ROLES));

const normalizeTargetRole = (value) => {
    if (value == null) return null;
    const normalized = String(value).trim().toLowerCase();
    return ALLOWED_TARGET_ROLES.has(normalized) ? normalized : null;
};

const resolveWorkItemPhase = (wi) => {
    if (Object.values(PROJECTION_VISUAL_PHASES).includes(wi?.phase)) {
        return wi.phase;
    }
    const status = String(wi?.status || '').trim().toLowerCase();
    if (status === 'planned') return PROJECTION_VISUAL_PHASES.PLANNED;
    if (status === 'in_progress' || status === 'active') return PROJECTION_VISUAL_PHASES.ACTIVE;
    if (status === 'completed' || status === 'done') return PROJECTION_VISUAL_PHASES.COMPLETED;
    return PROJECTION_VISUAL_PHASES.EXISTING;
};

const buildBridgeSpans = (snapshot, rawTeeth) => {
    const spans = [];
    const emittedIds = new Set();

    // 1. Primary source: active PROS_BRIDGE work items
    (snapshot?.work_items || []).forEach((wi) => {
        if (!wi || wi.status === 'cancelled' || wi.status === 'superseded' || wi.status === 'entered_in_error') {
            return;
        }
        if (String(wi.code || '').toUpperCase() !== PROCEDURE_CODES.PROS_BRIDGE) {
            return;
        }
        const unitMap = new Map();
        (wi.targets || []).forEach((target) => {
            const tk = String(target?.tooth_key || target?.toothKey || '').trim();
            if (!tk || !DENTAL_ANATOMY_REGISTRY[tk]) return;
            const role = normalizeTargetRole(target?.target_role ?? target?.targetRole);
            if (!unitMap.has(tk) || (role && !unitMap.get(tk).targetRole)) {
                unitMap.set(tk, { toothKey: tk, targetRole: role });
            }
        });
        if (unitMap.size < 2) return;
        const orderedKeys = sortTeethAnatomically(Array.from(unitMap.keys()));
        const bridgeId = `wi-${wi.id}`;
        emittedIds.add(String(wi.id));
        spans.push(Object.freeze({
            bridgeId,
            phase: resolveWorkItemPhase(wi),
            styleColorKey: wi.style_color_key ?? wi.styleColorKey ?? null,
            units: Object.freeze(orderedKeys.map((tk) => Object.freeze(unitMap.get(tk)))),
        }));
    });

    // 2. Fallback source: projection-only fixtures populating rawTeeth[*].procedures
    const visualSpanMap = new Map();
    Object.entries(rawTeeth || {}).forEach(([toothKey, tooth]) => {
        (tooth?.procedures || []).forEach((entry) => {
            if (String(entry?.code || '').toUpperCase() !== PROCEDURE_CODES.PROS_BRIDGE) {
                return;
            }
            const visualId = String(entry?.visual_id || entry?.visualId || '').trim();
            if (!visualId) return;
            const wiMatch = /^ve-wi-(\d+)$/.exec(visualId);
            if (wiMatch && emittedIds.has(wiMatch[1])) return;

            if (!visualSpanMap.has(visualId)) {
                visualSpanMap.set(visualId, {
                    bridgeId: visualId,
                    phase: Object.values(PROJECTION_VISUAL_PHASES).includes(entry.phase)
                        ? entry.phase
                        : PROJECTION_VISUAL_PHASES.COMPLETED,
                    styleColorKey: entry.style_color_key ?? entry.styleColorKey ?? null,
                    unitMap: new Map(),
                });
            }
            const bucket = visualSpanMap.get(visualId);
            const rawTargets = Array.isArray(entry.targets) && entry.targets.length > 0
                ? entry.targets
                : [{ kind: 'tooth', tooth_key: toothKey }];
            rawTargets.forEach((target) => {
                const tk = String(target?.tooth_key || target?.toothKey || toothKey).trim();
                if (!tk || !DENTAL_ANATOMY_REGISTRY[tk]) return;
                const role = normalizeTargetRole(target?.target_role ?? target?.targetRole);
                if (!bucket.unitMap.has(tk) || (role && !bucket.unitMap.get(tk).targetRole)) {
                    bucket.unitMap.set(tk, { toothKey: tk, targetRole: role });
                }
            });
        });
    });

    visualSpanMap.forEach((bucket) => {
        if (bucket.unitMap.size < 2) return;
        const orderedKeys = sortTeethAnatomically(Array.from(bucket.unitMap.keys()));
        spans.push(Object.freeze({
            bridgeId: bucket.bridgeId,
            phase: bucket.phase,
            styleColorKey: bucket.styleColorKey,
            units: Object.freeze(orderedKeys.map((tk) => Object.freeze(bucket.unitMap.get(tk)))),
        }));
    });

    return Object.freeze(spans);
};

/**
 * Maps a single visual target safely to the renderer contract.
 */
const mapTarget = (target, defaultToothKey, reportInvalid = () => {}) => {
    const kind = Object.values(PROJECTION_TARGET_KINDS).includes(target?.kind)
        ? target.kind
        : PROJECTION_TARGET_KINDS.TOOTH;
    const toothKey = String(target?.tooth_key || target?.toothKey || defaultToothKey);
    const anatomy = DENTAL_ANATOMY_REGISTRY[toothKey];
    if (!anatomy) {
        reportInvalid(target, toothKey, `Unknown tooth key ${toothKey}`);
        return null;
    }

    const base = { kind, toothKey };
    if (kind === PROJECTION_TARGET_KINDS.SURFACE) {
        const surfaceCode = String(target?.surface_code || target?.surfaceCode || '').toUpperCase();
        if (!anatomy.surfaceMap.surfaceCodes.includes(surfaceCode)) {
            reportInvalid(target, toothKey, `Surface ${surfaceCode || '(missing)'} is invalid for tooth ${toothKey}`);
            return null;
        }
        base.surfaceCode = surfaceCode;
    }
    if (kind === PROJECTION_TARGET_KINDS.ROOT || kind === PROJECTION_TARGET_KINDS.CANAL) {
        const rootId = String(target?.root_id || target?.rootId || '');
        if (!anatomy.rootOutlineRefs.some((root) => root.rootId === rootId)) {
            reportInvalid(target, toothKey, `Root ${rootId || '(missing)'} is invalid for tooth ${toothKey}`);
            return null;
        }
        base.rootId = rootId;
    }
    if (kind === PROJECTION_TARGET_KINDS.CANAL && (target?.canal_id || target?.canalId)) {
        base.canalId = String(target.canal_id || target.canalId);
    }
    const targetRole = normalizeTargetRole(target?.target_role ?? target?.targetRole);
    if (targetRole) {
        base.targetRole = targetRole;
    }
    return base;
};

/**
 * Maps visual entries (findings or procedures) from the backend snapshot to renderer schema v1.
 * Filters out unsupported clinical codes (e.g. PROS_DENTURE) from visual rendering
 * so the renderer remains stable and unpolluted. Unsupported codes stay in warnings.
 */
const mapVisualEntries = (
    entries,
    allowedCodes,
    defaultPhase,
    toothKey,
    reportInvalid,
) => {
    if (!Array.isArray(entries)) return [];
    const valid = [];

    entries.forEach((entry, idx) => {
        const code = String(entry.code || '').toUpperCase();
        if (!allowedCodes.has(code)) return;

        const phase = Object.values(PROJECTION_VISUAL_PHASES).includes(entry.phase)
            ? entry.phase
            : defaultPhase;

        const rawTargets = Array.isArray(entry.targets) && entry.targets.length > 0
            ? entry.targets
            : [{ kind: 'tooth', tooth_key: toothKey }];

        const targets = rawTargets.flatMap((target) => {
            const targetToothKey = String(
                target?.tooth_key || target?.toothKey || toothKey,
            );
            if (targetToothKey !== toothKey) {
                if (!DENTAL_ANATOMY_REGISTRY[targetToothKey]) {
                    reportInvalid(
                        entry,
                        target,
                        targetToothKey,
                        `Target tooth ${targetToothKey} does not exist in dental anatomy registry`,
                    );
                }
                return [];
            }
            const mapped = mapTarget(
                target,
                toothKey,
                (invalidTarget, invalidToothKey, reason) => (
                    reportInvalid(entry, invalidTarget, invalidToothKey, reason)
                ),
            );
            return mapped ? [mapped] : [];
        });

        if (targets.length === 0) return;

        const rawStyleColorKey = entry.style_color_key ?? entry.styleColorKey ?? null;

        valid.push({
            visualId: String(entry.visual_id || entry.visualId || `${toothKey}-${code}-${idx}`),
            code,
            phase,
            targets,
            annotations: [],
            ...(rawStyleColorKey ? { styleColorKey: String(rawStyleColorKey) } : {}),
        });
    });

    return valid;
};

const mapProcedureMarkers = (rawMarkers, toothKey) => {
    if (!Array.isArray(rawMarkers)) return [];
    const valid = [];

    rawMarkers.forEach((marker, idx) => {
        if (!marker || typeof marker !== 'object') return;
        const procedureName = String(
            marker.procedure_name ?? marker.procedureName ?? '',
        ).trim();
        if (!procedureName) return;

        const phase = Object.values(PROJECTION_VISUAL_PHASES).includes(marker.phase)
            ? marker.phase
            : PROJECTION_VISUAL_PHASES.COMPLETED;

        valid.push({
            markerId: String(marker.marker_id || marker.markerId || `marker:${toothKey}:${idx + 1}`),
            procedureName,
            colorKey: marker.color_key ?? marker.colorKey ?? null,
            toothKey,
            surfaceCodes: Array.isArray(marker.surface_codes)
                ? marker.surface_codes
                : (Array.isArray(marker.surfaceCodes) ? marker.surfaceCodes : []),
            phase,
            sourceId: marker.source_id ?? marker.sourceId ?? null,
        });
    });

    return valid;
};

/**
 * Thin frontend adapter translating the backend Clinical Workspace Snapshot
 * into renderer schema version 1 and DentalChartSVG-compatible state.
 *
 * @param {object} snapshot Backend ClinicalWorkspaceSnapshot payload
 * @param {object} options Configuration options
 * @returns {object} Adapter output
 */
export const adaptWorkspaceSnapshotToRenderer = (snapshot, options = {}) => {
    const {
        chartId = 'clinical-chart',
        isPediatric = false,
        notationMode = DEFAULT_CHART_NOTATION_MODE,
        showRoots = true,
        showSurfaces = false,
        selection = null,
        selectedToothKeys = null,
        selectedSurfacesByTooth = null,
        planOverlay = null,
        onToothClick,
        onSurfaceClick,
    } = options;

    const rawTeeth = snapshot?.teeth || {};
    const adapterWarnings = [];
    const reportInvalidTarget = (entry, target, toothKey, reason) => {
        adapterWarnings.push({
            code: 'INVALID_ANATOMICAL_TARGET',
            message: `${reason}; target omitted from the renderer projection.`,
            source_kind: 'clinical_workspace_target',
            source_id: entry?.visual_id || entry?.visualId || null,
            raw_value: JSON.stringify(target || {}),
            details: {
                tooth_key: toothKey,
                target_kind: target?.kind || null,
            },
        });
    };
    const isFullPlaceholderSet = Object.keys(rawTeeth).length >= 52;
    const hasExplicitToothEvidence = (tooth) => {
        if (!tooth) return false;
        if (tooth.findings && tooth.findings.length > 0) return true;
        if (tooth.procedures && tooth.procedures.length > 0) return true;
        if (tooth.markers && tooth.markers.length > 0) return true;
        if (tooth.lifecycle && tooth.lifecycle !== 'PRESENT') return true;
        if (tooth.condition && String(tooth.condition).trim().length > 0) return true;
        if (tooth.notes && String(tooth.notes).trim().length > 0) return true;
        return false;
    };
    const hasToothEvidence = (tooth) => {
        if (hasExplicitToothEvidence(tooth)) return true;
        if (!tooth) return false;
        if (!isFullPlaceholderSet) return true;
        return false;
    };
    const hasPrimaryData = PRIMARY_TOOTH_KEYS.some((k) => hasToothEvidence(rawTeeth[k]));
    const hasPermanentData = PERMANENT_TOOTH_KEYS.some((k) => hasToothEvidence(rawTeeth[k]));

    let dentition = PROJECTION_DENTITIONS.PERMANENT;
    const hasOppositeDentitionData = isPediatric ? hasPermanentData : hasPrimaryData;
    if (hasOppositeDentitionData) {
        dentition = PROJECTION_DENTITIONS.MIXED;
    } else if (isPediatric) {
        dentition = PROJECTION_DENTITIONS.PRIMARY;
    }

    const toothOrder = dentition === PROJECTION_DENTITIONS.PRIMARY
        ? [...PRIMARY_TOOTH_KEYS]
        : (dentition === PROJECTION_DENTITIONS.MIXED
            ? [...PERMANENT_TOOTH_KEYS, ...PRIMARY_TOOTH_KEYS]
            : [...PERMANENT_TOOTH_KEYS]);

    const teeth = {};
    const legacyTeethStatus = {};
    const mappedSelection = selection
        ? mapTarget(selection, selection.toothKey, (target, toothKey, reason) => (
            reportInvalidTarget(null, target, toothKey, reason)
        ))
        : null;

    const activeSelectedToothKeys = Array.isArray(selectedToothKeys)
        ? selectedToothKeys.map(String)
        : (selection?.toothKey ? [String(selection.toothKey)] : []);

    toothOrder.forEach((toothKey) => {
        const raw = rawTeeth[toothKey] || {};
        const rawLifecycle = String(raw.lifecycle || 'PRESENT').toUpperCase();
        const lifecycle = ALLOWED_LIFECYCLES.has(rawLifecycle)
            ? rawLifecycle
            : TOOTH_LIFECYCLE_CODES.PRESENT;

        const findings = mapVisualEntries(
            raw.findings,
            ALLOWED_FINDINGS,
            PROJECTION_VISUAL_PHASES.EXISTING,
            toothKey,
            reportInvalidTarget,
        );

        const procedures = mapVisualEntries(
            raw.procedures,
            ALLOWED_PROCEDURES,
            PROJECTION_VISUAL_PHASES.COMPLETED,
            toothKey,
            reportInvalidTarget,
        );

        const markers = mapProcedureMarkers(raw.markers, toothKey);

        const isSelected = activeSelectedToothKeys.includes(toothKey);
        const surfacesForTooth = selectedSurfacesByTooth?.[toothKey] || [];
        const mappedSurfaces = surfacesForTooth.map((code) => mapTarget(
            { kind: 'surface', tooth_key: toothKey, surface_code: code },
            toothKey,
            reportInvalidTarget,
        )).filter(Boolean);

        const selectionTargets = [
            ...mappedSurfaces,
            ...(selection?.toothKey === toothKey && mappedSelection && mappedSelection.kind !== 'tooth' && !surfacesForTooth.includes(mappedSelection.surfaceCode)
                ? [mappedSelection]
                : []),
        ];

        teeth[toothKey] = {
            toothKey,
            lifecycle,
            findings,
            procedures,
            selection: {
                isSelected,
                targets: selectionTargets,
            },
            disabled: false,
            annotations: [],
            ...(markers.length > 0 ? { markers } : {}),
        };

        let toothCondition = raw.condition || null;
        if (lifecycle === 'PRESENT' && ['Missing', 'Extracted', 'Impacted', 'Unerupted'].includes(toothCondition)) {
            toothCondition = null;
        } else if (!toothCondition && lifecycle && lifecycle !== 'PRESENT') {
            toothCondition = lifecycle === 'MISSING' ? 'Missing' : lifecycle;
        }

        legacyTeethStatus[toothKey] = {
            tooth_number: parseInt(toothKey, 10) || toothKey,
            condition: toothCondition,
            notes: raw.notes || '',
        };
    });

    const projection = createClinicalChartProjection({
        projectionId: String(snapshot?.projection_id || `projection-${chartId}`),
        dentition,
        toothOrder: dentition === PROJECTION_DENTITIONS.MIXED ? toothOrder : undefined,
        teeth,
        selection: mappedSelection,
        anatomyDefinition: DENTAL_ANATOMY_REGISTRY,
    });

    const bridgeSpans = buildBridgeSpans(snapshot, rawTeeth);

    const isReadOnly = Boolean(options.readOnly);

    // G12-M11: Derive per-tooth lab readiness indicator
    const labStatusByTooth = { ...(options.labStatusByTooth || {}) };
    (snapshot?.work_items || []).forEach((wi) => {
        if (wi.status === 'cancelled' || wi.status === 'superseded' || wi.status === 'entered_in_error') {
            return;
        }
        if (wi.lab_ready || wi.lab_status === 'lab_ready') {
            (wi.targets || []).forEach((t) => {
                const k = String(t.tooth_key || t.toothKey || '');
                if (k) {
                    labStatusByTooth[k] = {
                        isReady: true,
                        badge: 'LAB READY',
                        title: 'Lab Ready',
                    };
                }
            });
        }
    });
    (options.labOrders || []).forEach((lo) => {
        if (lo.status === 'completed' && lo.tooth_number) {
            const teeth = String(lo.tooth_number).split(',').map((s) => s.replace(/\([^)]*\)/g, '').trim());
            teeth.forEach((k) => {
                if (k) {
                    labStatusByTooth[k] = {
                        isReady: true,
                        badge: 'LAB READY',
                        title: 'Lab Ready',
                    };
                }
            });
        }
    });

    const rendererInput = createClinicalChartRendererInput({
        chartId,
        anatomyDefinition: DENTAL_ANATOMY_REGISTRY,
        dentition,
        visualState: {
            ...projection,
            teeth: projection.teeth,
            selection: projection.selection,
            selectedToothKeys: activeSelectedToothKeys,
            selectedSurfacesByTooth,
            planOverlay,
            labStatusByTooth,
            bridgeSpans,
        },
        notationMode,
        interactionMode: isReadOnly ? CHART_INTERACTION_MODES.READ_ONLY : CHART_INTERACTION_MODES.EDIT,
        layers: {
            roots: Boolean(showRoots),
            surfaces: Boolean(showSurfaces ?? options.enableSurfaceSelection ?? false),
        },
        callbacks: {
            onIntent: options.onIntent,
            onToothSelected: (intent) => {
                onToothClick?.(intent.target?.toothKey, 'fdi');
            },
            onSurfaceSelected: (intent) => {
                onSurfaceClick?.(intent.target);
            },
        },
    });

    const coverage = snapshot?.coverage || {
        teeth: 'UNCOVERED',
        treatments: 'UNCOVERED',
        sessions: 'UNCOVERED',
    };
    const readMode = snapshot?.read_mode || 'LEGACY_ONLY';
    const warnings = [...(snapshot?.warnings || []), ...adapterWarnings];

    const hasFallbackWarning = warnings.some((w) => w.code === 'FALLBACK_DATA_ACTIVE');
    const isFallback = hasFallbackWarning
        || Object.values(coverage).some((s) => s === 'UNCOVERED' || s === 'PARTIAL');
    const isPartial = Object.values(coverage).some((s) => s === 'PARTIAL');

    const totalWorkItems = Array.isArray(snapshot?.work_items) ? snapshot.work_items.length : 0;
    const hasAnyToothEvidence = Object.values(rawTeeth).some(hasExplicitToothEvidence);
    const isEmpty = !snapshot || (!hasAnyToothEvidence && totalWorkItems === 0);

    return Object.freeze({
        rendererInput,
        projection,
        bridgeSpans,
        teethStatus: legacyTeethStatus,
        coverage,
        readMode,
        warnings,
        isFallback,
        isPartial,
        isEmpty,
        dentition,
    });
};
