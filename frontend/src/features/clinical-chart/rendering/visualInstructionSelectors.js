import { PROJECTION_VISUAL_PHASES } from '../domain/clinicalChartProjection';

export const getBaseAnatomyOpacity = (toothVisual) => {
    const opacityValues = toothVisual?.instructions
        ?.map((instruction) => instruction.presentation.baseOpacity)
        .filter((opacity) => typeof opacity === 'number') ?? [];
    return opacityValues.length > 0 ? Math.min(...opacityValues) : 1;
};

export const shouldHideNaturalRoots = (toothVisual) => toothVisual?.instructions?.some((instruction) => {
    const isRealized = [PROJECTION_VISUAL_PHASES.EXISTING, PROJECTION_VISUAL_PHASES.COMPLETED].includes(instruction.phase);
    if (!isRealized) return false;
    if (instruction.effect === 'implant-fixture') return true;
    return instruction.effect === 'bridge-unit' && instruction.target?.targetRole === 'pontic';
}) ?? false;
