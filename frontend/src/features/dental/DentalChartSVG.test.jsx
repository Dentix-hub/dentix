import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import DentalChartSVG from './DentalChartSVG';
import { CHART_NOTATION_MODES } from '@/features/clinical-chart/domain/chartNotation';
import {
    createClinicalChartProjection,
    resolveClinicalChartVisuals,
} from '@/features/clinical-chart/domain';

const getCrownContract = (container) => Array.from(container.querySelectorAll('svg[data-layer="crown"]')).map((svg) => {
    const path = svg.querySelector('path');
    const orientation = svg.querySelector('[data-crown-orientation]');
    const scale = svg.querySelector('[data-crown-scale]');
    return {
        toothKey: svg.getAttribute('data-tooth-key'),
        width: svg.getAttribute('width'),
        height: svg.getAttribute('height'),
        viewBox: svg.getAttribute('viewBox'),
        path: path.getAttribute('d'),
        fill: path.getAttribute('fill'),
        stroke: path.getAttribute('stroke'),
        strokeWidth: path.getAttribute('stroke-width'),
        transform: orientation.getAttribute('transform'),
        scale: scale.getAttribute('transform'),
    };
});

describe('DentalChartSVG optional root extension', () => {
    it('preserves current Palmer labels by default after roots', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} showRoots />,
        );
        const labels = container.querySelectorAll('[data-layer="notation-label"]');

        expect(labels).toHaveLength(32);
        expect(screen.getByText('Palmer Notation')).toBeInTheDocument();
        expect(container.querySelector('[data-layer="notation-label"][data-tooth-key="11"]'))
            .toHaveTextContent('UR1');
        labels.forEach((label) => {
            const anatomyViewport = label.parentElement.previousElementSibling;
            expect(anatomyViewport.querySelector('[data-layer="roots"]')).toBeInTheDocument();
            expect(anatomyViewport.querySelector('[data-layer="crown"]')).toBeInTheDocument();
            expect(label.className).toContain('whitespace-nowrap');
        });
    });

    it.each([
        [CHART_NOTATION_MODES.FDI, 'FDI Notation', '11'],
        [CHART_NOTATION_MODES.UNIVERSAL, 'Universal Notation', '8'],
    ])('uses the bounded %s presentation config without changing tooth identity', (
        notationMode,
        displayName,
        expectedLabel,
    ) => {
        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                showRoots
                notationMode={notationMode}
            />,
        );
        const tooth11 = container.querySelector('[data-layer="notation-label"][data-tooth-key="11"]');

        expect(screen.getByText(displayName)).toBeInTheDocument();
        expect(tooth11).toHaveTextContent(expectedLabel);
        expect(tooth11).toHaveAttribute('data-notation-mode', notationMode);
        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="11"]'))
            .toBeInTheDocument();
        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="11"]'))
            .toBeInTheDocument();
    });

    it('keeps the production chart root-free by default', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} />,
        );

        expect(container.querySelectorAll('svg[data-layer="crown"]')).toHaveLength(32);
        expect(container.querySelectorAll('svg[data-layer="roots"]')).toHaveLength(0);
    });

    it('adds roots behind the same untouched crown geometry only when requested', () => {
        const props = { teethStatus: {}, onToothClick: vi.fn(), isPediatric: false };
        const { container, rerender } = render(<DentalChartSVG {...props} />);
        const baselineCrowns = getCrownContract(container);

        rerender(<DentalChartSVG {...props} showRoots />);

        expect(container.querySelectorAll('svg[data-layer="roots"]')).toHaveLength(32);
        expect(getCrownContract(container)).toEqual(baselineCrowns);
        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="18"] g')).toHaveAttribute('transform', 'rotate(180 25 24)');
        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="38"] g')).not.toHaveAttribute('transform');
    });

    it('supports the complete primary dentition with the same optional layer', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric showRoots />,
        );

        expect(container.querySelectorAll('svg[data-layer="crown"]')).toHaveLength(20);
        expect(container.querySelectorAll('svg[data-layer="roots"]')).toHaveLength(20);
    });

    it.each([false, true])('preserves every %s dentition crown without orientation or scale transforms', (isPediatric) => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={isPediatric} showRoots />,
        );

        const crowns = container.querySelectorAll('svg[data-layer="crown"]');
        expect(crowns).toHaveLength(isPediatric ? 20 : 32);
        crowns.forEach((crown) => {
            expect(crown.querySelector('[data-crown-orientation]')).not.toHaveAttribute('transform');
            expect(crown.querySelector('[data-crown-scale]')).toHaveAttribute('data-crown-scale', '1');
            expect(crown.querySelector('[data-crown-scale]')).not.toHaveAttribute('transform');
        });
    });

    it('renders root proportions from the same per-tooth display registry', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} showRoots />,
        );

        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="11"] [data-root-scale]'))
            .toHaveAttribute('data-root-scale', '0.97 0.96');
        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="31"] [data-root-scale]'))
            .toHaveAttribute('data-root-scale', '0.95 0.92');
        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="12"] [data-root-scale]'))
            .toHaveAttribute('data-root-scale', '0.84 0.82');
        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="16"] [data-root-scale]'))
            .toHaveAttribute('data-root-scale', '0.9 0.84');
    });

    it('adds five accessible surface targets per tooth only in surface-selection mode', () => {
        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                showRoots
                enableSurfaceSelection
                onSurfaceClick={vi.fn()}
            />,
        );

        expect(container.querySelectorAll('[data-layer="surfaces"]')).toHaveLength(32);
        expect(screen.getAllByRole('button')).toHaveLength(160);
        expect(container.querySelectorAll('button')).toHaveLength(0);
        expect(container.querySelectorAll('[data-surface-code="O"]')).toHaveLength(20);
        expect(container.querySelectorAll('[data-surface-code="I"]')).toHaveLength(12);
    });

    it('emits neutral surface selection intents for pointer and keyboard input', () => {
        const onSurfaceClick = vi.fn();
        render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                enableSurfaceSelection
                onSurfaceClick={onSurfaceClick}
            />,
        );
        const mesialSurface = screen.getByRole('button', { name: 'Tooth UR1 — Mesial (M)' });

        fireEvent.click(mesialSurface);
        expect(onSurfaceClick).toHaveBeenLastCalledWith({ toothKey: '11', toothNumber: 8, surfaceCode: 'M' });

        fireEvent.keyDown(mesialSurface, { key: 'Enter' });
        expect(onSurfaceClick).toHaveBeenCalledTimes(2);
        expect(mesialSurface).toHaveAttribute('tabindex', '0');
        expect(mesialSurface.className.baseVal).toContain('focus:fill-blue-100');
    });

    it('shows a selected surface without changing the underlying crown path', () => {
        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                enableSurfaceSelection
                selectedSurface={{ toothKey: '46', surfaceCode: 'O' }}
                onSurfaceClick={vi.fn()}
            />,
        );
        const selected = container.querySelector('svg[data-tooth-key="46"] [data-surface-code="O"]');

        expect(selected).toHaveAttribute('aria-pressed', 'true');
        expect(selected.className.baseVal).toContain('fill-blue-200');
        expect(container.querySelector('svg[data-tooth-key="46"] [data-layer-role="base-anatomy"] path').getAttribute('d')).toBeTruthy();
    });

    it('keeps the direct chart non-interactive when read-only overrides surface mode', () => {
        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                enableSurfaceSelection
                onSurfaceClick={vi.fn()}
                readOnly
            />,
        );

        expect(screen.queryAllByRole('button')).toHaveLength(0);
        expect(container.querySelectorAll('[data-layer="surfaces"]')).toHaveLength(0);
        expect(container.firstChild).toHaveAttribute('data-interaction-mode', 'read-only');
    });
});

describe('DentalChartSVG live anatomical crown and root integration', () => {
    const APPROVED_CROWN_PATHS = {
        '11': "M10,10 C15,8 35,8 40,10 C42,20 40,40 35,45 C30,48 20,48 15,45 C10,40 8,20 10,10 Z",
        '13': "M15,10 C20,5 30,5 35,10 C40,20 35,40 25,48 C15,40 10,20 15,10 Z",
        '14': "M12,8 C17,3 33,3 38,8 C42,15 42,30 38,40 C33,45 17,45 12,40 C8,30 8,15 12,8 Z M25,15 L25,30",
        '16': "M10,5 C15,0 35,0 40,5 C45,15 45,35 40,45 C35,50 15,50 10,45 C5,35 5,15 10,5 Z M15,15 L20,20 M30,15 L25,20 M25,25 L25,35",
        '36': "M10,5 C15,0 35,0 40,5 C45,15 45,35 40,45 C35,50 15,50 10,45 C5,35 5,15 10,5 Z M15,15 L20,20 M30,15 L25,20 M25,25 L25,35",
        '46': "M10,5 C15,0 35,0 40,5 C45,15 45,35 40,45 C35,50 15,50 10,45 C5,35 5,15 10,5 Z M15,15 L20,20 M30,15 L25,20 M25,25 L25,35",
    };

    it.each(['11', '13', '14', '16', '36', '46'])(
        'renders permanent tooth %s using approved DentalChartSVG crown geometry and protects against dental-v3-organic reconnection',
        (toothKey) => {
            const { container } = render(
                <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} showRoots />,
            );

            const crownSvg = container.querySelector(`svg[data-layer="crown"][data-tooth-key="${toothKey}"]`);
            expect(crownSvg).toBeInTheDocument();

            const renderedPaths = Array.from(
                crownSvg.querySelectorAll('[data-layer-role="base-anatomy"] path'),
            ).map((p) => p.getAttribute('d'));

            // Live chart must render exactly the single approved base crown path from TOOTH_PATHS
            expect(renderedPaths).toHaveLength(1);
            expect(renderedPaths[0]).toBe(APPROVED_CROWN_PATHS[toothKey]);
        },
    );

    it('preserves morphological distinction across tooth families', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} showRoots />,
        );

        const getCrownPath = (toothKey) => container.querySelector(
            `svg[data-layer="crown"][data-tooth-key="${toothKey}"] [data-layer-role="base-anatomy"] path`,
        )?.getAttribute('d');

        const incisor11 = getCrownPath('11');
        const canine13 = getCrownPath('13');
        const premolar14 = getCrownPath('14');
        const molar16 = getCrownPath('16');

        expect(new Set([incisor11, canine13, premolar14, molar16]).size).toBe(4);
    });

    it('renders root layers on the main chart with accurate root counts', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} showRoots />,
        );

        expect(container.querySelectorAll('svg[data-layer="roots"]')).toHaveLength(32);

        const testCases = [
            { toothKey: '11', expectedRoots: 1 },
            { toothKey: '14', expectedRoots: 2 },
            { toothKey: '16', expectedRoots: 3 },
            { toothKey: '46', expectedRoots: 2 },
        ];

        testCases.forEach(({ toothKey, expectedRoots }) => {
            const rootSvg = container.querySelector(`svg[data-layer="roots"][data-tooth-key="${toothKey}"]`);
            expect(rootSvg).toBeInTheDocument();
            const rootPaths = rootSvg.querySelectorAll('[data-layer-role="base-anatomy"] > path');
            expect(rootPaths).toHaveLength(expectedRoots);
            expect(rootSvg).toHaveAttribute('data-root-count', String(expectedRoots));
        });
    });

    it('renders patient status styles across all anatomical crown surfaces', () => {
        const statusMap = {
            '11': { condition: 'Healthy' },
            '16': { condition: 'Decayed' },
            '14': { condition: 'Filled' },
            '13': { condition: 'Missing' },
            '36': { condition: 'Crown' },
            '46': { condition: 'RootCanal' },
        };

        const { container } = render(
            <DentalChartSVG teethStatus={statusMap} onToothClick={vi.fn()} isPediatric={false} showRoots />,
        );

        // Healthy 11: white fill, slate stroke
        const paths11 = container.querySelectorAll('svg[data-layer="crown"][data-tooth-key="11"] [data-layer-role="base-anatomy"] path');
        paths11.forEach((p) => {
            expect(p).toHaveAttribute('fill', '#ffffff');
            expect(p).toHaveAttribute('stroke', '#94a3b8');
        });

        // Decayed 16: red tint fill, red stroke, red dot indicator
        const paths16 = container.querySelectorAll('svg[data-layer="crown"][data-tooth-key="16"] [data-layer-role="base-anatomy"] path');
        paths16.forEach((p) => {
            expect(p).toHaveAttribute('fill', '#fecaca');
            expect(p).toHaveAttribute('stroke', '#ef4444');
        });
        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="16"] circle')).toHaveAttribute('fill', '#ef4444');

        // Filled 14: blue tint fill, blue stroke
        const paths14 = container.querySelectorAll('svg[data-layer="crown"][data-tooth-key="14"] [data-layer-role="base-anatomy"] path');
        paths14.forEach((p) => {
            expect(p).toHaveAttribute('fill', '#bfdbfe');
            expect(p).toHaveAttribute('stroke', '#3b82f6');
        });

        // Missing 13: slate-50 fill, slate-200 stroke
        const paths13 = container.querySelectorAll('svg[data-layer="crown"][data-tooth-key="13"] [data-layer-role="base-anatomy"] path');
        paths13.forEach((p) => {
            expect(p).toHaveAttribute('fill', '#f1f5f9');
            expect(p).toHaveAttribute('stroke', '#e2e8f0');
        });

        // Crown 36: yellow fill, yellow stroke
        const paths36 = container.querySelectorAll('svg[data-layer="crown"][data-tooth-key="36"] [data-layer-role="base-anatomy"] path');
        paths36.forEach((p) => {
            expect(p).toHaveAttribute('fill', '#fef08a');
            expect(p).toHaveAttribute('stroke', '#eab308');
        });

        // RootCanal 46: purple fill, purple stroke
        const paths46 = container.querySelectorAll('svg[data-layer="crown"][data-tooth-key="46"] [data-layer-role="base-anatomy"] path');
        paths46.forEach((p) => {
            expect(p).toHaveAttribute('fill', '#e9d5ff');
            expect(p).toHaveAttribute('stroke', '#a855f7');
        });
    });

    it('preserves surface selection hit targets and event dispatching with anatomical crowns', () => {
        const onSurfaceClick = vi.fn();
        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                enableSurfaceSelection
                onSurfaceClick={onSurfaceClick}
                showRoots
            />,
        );

        const tooth16Surfaces = container.querySelectorAll('svg[data-tooth-key="16"] [data-layer="surfaces"] path');
        expect(tooth16Surfaces).toHaveLength(5);

        const occlusalSurface = container.querySelector('svg[data-tooth-key="16"] [data-surface-code="O"]');
        expect(occlusalSurface).toBeInTheDocument();
        fireEvent.click(occlusalSurface);

        expect(onSurfaceClick).toHaveBeenCalledTimes(1);
        expect(onSurfaceClick).toHaveBeenCalledWith(expect.objectContaining({
            toothKey: '16',
            surfaceCode: 'O',
        }));
    });

    it('renders 32 teeth for permanent and 20 teeth for primary dentition', () => {
        const { container: adultChart } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} showRoots />,
        );
        expect(adultChart.querySelectorAll('svg[data-layer="crown"]')).toHaveLength(32);
        expect(adultChart.querySelectorAll('[data-layer="notation-label"]')).toHaveLength(32);

        const { container: pediatricChart } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={true} showRoots />,
        );
        expect(pediatricChart.querySelectorAll('svg[data-layer="crown"]')).toHaveLength(20);
        expect(pediatricChart.querySelectorAll('[data-layer="notation-label"]')).toHaveLength(20);
    });

    it('orders all 52 mixed teeth in separate anatomical rows regardless of input order', () => {
        const toothOrder = [
            ...Array.from({ length: 4 }, (_, q) => Array.from({ length: 8 }, (_, i) => `${q + 1}${i + 1}`)).flat(),
            ...Array.from({ length: 4 }, (_, q) => Array.from({ length: 5 }, (_, i) => `${q + 5}${i + 1}`)).flat(),
        ];
        const onToothClick = vi.fn();
        const { container } = render(
            <DentalChartSVG teethStatus={{ '65': { condition: 'Filled' } }} onToothClick={onToothClick} toothOrder={toothOrder} showRoots />,
        );
        const rowKeys = (row) => Array.from(container.querySelectorAll(
            `[data-dentition-row="${row}"] button[data-tooth-key]`,
        )).map((node) => node.dataset.toothKey);
        expect(rowKeys('permanent-upper')).toEqual(['18', '17', '16', '15', '14', '13', '12', '11', '21', '22', '23', '24', '25', '26', '27', '28']);
        expect(rowKeys('primary-upper')).toEqual(['55', '54', '53', '52', '51', '61', '62', '63', '64', '65']);
        expect(rowKeys('primary-lower')).toEqual(['85', '84', '83', '82', '81', '71', '72', '73', '74', '75']);
        expect(rowKeys('permanent-lower')).toEqual(['48', '47', '46', '45', '44', '43', '42', '41', '31', '32', '33', '34', '35', '36', '37', '38']);
        expect(container.querySelectorAll('button[data-tooth-key]')).toHaveLength(52);
        fireEvent.click(container.querySelector('button[data-tooth-key="65"]'));
        fireEvent.click(container.querySelector('button[data-tooth-key="21"]'));
        expect(onToothClick).toHaveBeenNthCalledWith(1, 'J');
        expect(onToothClick).toHaveBeenNthCalledWith(2, 9);
        expect(container.querySelector('button[data-tooth-key="65"]')).toHaveAccessibleName('Tooth UL E — Filled');
    });

    it('supports mixed dentition with anatomical permanent crowns and primary crowns coexisting', () => {
        const mixedToothOrder = [
            '16', '55', '54', '53', '12', '11',
            '21', '22', '63', '64', '65', '26',
            '36', '75', '74', '73', '32', '31',
            '41', '42', '83', '84', '85', '46',
        ];

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                toothOrder={mixedToothOrder}
                showRoots
            />,
        );

        expect(container.firstChild).toHaveAttribute('data-dentition', 'mixed');
        expect(container.querySelectorAll('svg[data-layer="crown"]')).toHaveLength(mixedToothOrder.length);

        // Permanent tooth 16 has single approved base crown path
        const tooth16Paths = container.querySelectorAll('svg[data-layer="crown"][data-tooth-key="16"] [data-layer-role="base-anatomy"] path');
        expect(tooth16Paths).toHaveLength(1);
        expect(tooth16Paths[0].getAttribute('d')).toBe(APPROVED_CROWN_PATHS['16']);

        // Primary tooth 55 has single outline path
        const tooth55Paths = container.querySelectorAll('svg[data-layer="crown"][data-tooth-key="55"] [data-layer-role="base-anatomy"] path');
        expect(tooth55Paths).toHaveLength(1);
    });
});

describe('DentalChartSVG whole-crown visual layer coordinate normalization', () => {
    it('renders crown paths for MISSING lifecycle on permanent teeth in native 50x60 space without organic transforms', () => {
        const projection = createClinicalChartProjection({
            projectionId: 'test-missing-transform',
            dentition: 'permanent',
            teeth: {
                '16': { lifecycle: 'MISSING' },
                '11': { lifecycle: 'MISSING' },
            },
        });
        const toothVisuals = resolveClinicalChartVisuals(projection);

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                toothVisuals={toothVisuals}
                showRoots
            />,
        );

        ['16', '11'].forEach((toothKey) => {
            const crown = container.querySelector(`svg[data-layer="crown"][data-tooth-key="${toothKey}"]`);
            const missingGroup = crown.querySelector('[data-effect="missing"]');
            expect(missingGroup).toBeInTheDocument();

            const paths = missingGroup.querySelectorAll('path');
            // Path 0 is the crown outline (50x60 space) which has no transform
            expect(paths[0]).not.toHaveAttribute('transform');
            expect(paths[0]).toHaveAttribute('stroke-dasharray', '3 2');

            // Path 1 is the local X cross mark (0..50 / 0..60 space) which has no transform
            expect(paths[1]).not.toHaveAttribute('transform');
            expect(paths[1]).toHaveAttribute('d', 'M16,17 L34,39 M34,17 L16,39');
        });
    });

    it('renders crown paths for PROS_CROWN on permanent teeth across arches in native 50x60 space without organic transforms', () => {
        const projection = createClinicalChartProjection({
            projectionId: 'test-proscrown-transform',
            dentition: 'permanent',
            teeth: {
                '16': { procedures: [{ code: 'PROS_CROWN', targets: [{ kind: 'tooth', toothKey: '16' }] }] },
                '26': { procedures: [{ code: 'PROS_CROWN', targets: [{ kind: 'tooth', toothKey: '26' }] }] },
                '46': { procedures: [{ code: 'PROS_CROWN', targets: [{ kind: 'tooth', toothKey: '46' }] }] },
            },
        });
        const toothVisuals = resolveClinicalChartVisuals(projection);

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                toothVisuals={toothVisuals}
                showRoots
            />,
        );

        // Maxillary right tooth 16
        const crown16 = container.querySelector('svg[data-layer="crown"][data-tooth-key="16"]');
        const prosCrown16 = crown16.querySelector('[data-effect="prosthetic-crown"] path');
        expect(prosCrown16).toBeInTheDocument();
        expect(prosCrown16).not.toHaveAttribute('transform');
        expect(prosCrown16).toHaveAttribute('fill', '#fde68a');

        // Maxillary left tooth 26
        const crown26 = container.querySelector('svg[data-layer="crown"][data-tooth-key="26"]');
        const prosCrown26 = crown26.querySelector('[data-effect="prosthetic-crown"] path');
        expect(prosCrown26).toBeInTheDocument();
        expect(prosCrown26).not.toHaveAttribute('transform');

        // Mandibular right tooth 46
        const crown46 = container.querySelector('svg[data-layer="crown"][data-tooth-key="46"]');
        const prosCrown46 = crown46.querySelector('[data-effect="prosthetic-crown"] path');
        expect(prosCrown46).toBeInTheDocument();
        expect(prosCrown46).not.toHaveAttribute('transform');
    });

    it('renders crown paths for tooth-level selection without organic transforms', () => {
        const projectionToothSelection = createClinicalChartProjection({
            projectionId: 'test-tooth-selection',
            dentition: 'permanent',
            teeth: {
                '16': { selection: { isSelected: true, targets: [{ kind: 'tooth', toothKey: '16' }] } },
            },
        });
        const visualsTooth = resolveClinicalChartVisuals(projectionToothSelection);

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                toothVisuals={visualsTooth}
                showRoots
            />,
        );

        const selectedCrownPath = container.querySelector(
            'svg[data-layer="crown"][data-tooth-key="16"] [data-effect="selected"] path',
        );
        expect(selectedCrownPath).toBeInTheDocument();
        expect(selectedCrownPath).not.toHaveAttribute('transform');
    });

    it('does not transform surface-level procedure overlays (REST_COMPOSITE)', () => {
        const projectionSurface = createClinicalChartProjection({
            projectionId: 'test-surface-procedure',
            dentition: 'permanent',
            teeth: {
                '44': {
                    procedures: [{
                        code: 'REST_COMPOSITE',
                        targets: [{ kind: 'surface', toothKey: '44', surfaceCode: 'O' }],
                    }],
                },
            },
        });
        const visualsSurface = resolveClinicalChartVisuals(projectionSurface);

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                toothVisuals={visualsSurface}
                showRoots
            />,
        );

        const surfaceRestorationPath = container.querySelector(
            'svg[data-layer="crown"][data-tooth-key="44"] [data-effect="surface-restoration"] path',
        );
        expect(surfaceRestorationPath).toBeInTheDocument();
        expect(surfaceRestorationPath).not.toHaveAttribute('transform');
    });

    it('renders crown paths for disabled state on permanent teeth without organic transforms', () => {
        const projection = createClinicalChartProjection({
            projectionId: 'test-disabled-transform',
            dentition: 'permanent',
            teeth: {
                '16': { disabled: true },
                '11': { disabled: true },
            },
        });
        const toothVisuals = resolveClinicalChartVisuals(projection);

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                toothVisuals={toothVisuals}
                showRoots
            />,
        );

        ['16', '11'].forEach((toothKey) => {
            const disabledPath = container.querySelector(
                `svg[data-layer="crown"][data-tooth-key="${toothKey}"] [data-effect="disabled"] path`,
            );
            expect(disabledPath).toBeInTheDocument();
            expect(disabledPath).not.toHaveAttribute('transform');
            expect(disabledPath).toHaveAttribute('fill', '#e2e8f0');
        });
    });

    it('does not apply transform to generic local overlays (fracture, pain marker)', () => {
        const projection = createClinicalChartProjection({
            projectionId: 'test-local-overlays',
            dentition: 'permanent',
            teeth: {
                '16': {
                    findings: [
                        { code: 'FRACTURE', targets: [{ kind: 'tooth', toothKey: '16' }] },
                        { code: 'PAIN', targets: [{ kind: 'tooth', toothKey: '16' }] },
                    ],
                },
            },
        });
        const toothVisuals = resolveClinicalChartVisuals(projection);

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                toothVisuals={toothVisuals}
                showRoots
            />,
        );

        const crown = container.querySelector('svg[data-layer="crown"][data-tooth-key="16"]');
        const fracturePath = crown.querySelector('[data-effect="fracture-line"] path');
        expect(fracturePath).toBeInTheDocument();
        expect(fracturePath).not.toHaveAttribute('transform');

        const painCircle = crown.querySelector('[data-effect="pain-marker"] circle');
        expect(painCircle).toBeInTheDocument();
        expect(painCircle).not.toHaveAttribute('transform');
    });

    it('does not transform whole-crown overlays in primary dentition', () => {
        const projection = createClinicalChartProjection({
            projectionId: 'test-pediatric-overlays',
            dentition: 'primary',
            teeth: {
                '55': {
                    lifecycle: 'MISSING',
                    procedures: [{ code: 'PROS_CROWN', targets: [{ kind: 'tooth', toothKey: '55' }] }],
                    disabled: true,
                },
            },
        });
        const toothVisuals = resolveClinicalChartVisuals(projection);

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={true}
                toothVisuals={toothVisuals}
                showRoots
            />,
        );

        const crown55 = container.querySelector('svg[data-layer="crown"][data-tooth-key="55"]');
        const missingPath = crown55.querySelector('[data-effect="missing"] path');
        expect(missingPath).toBeInTheDocument();
        expect(missingPath).not.toHaveAttribute('transform');

        const prosCrownPath = crown55.querySelector('[data-effect="prosthetic-crown"] path');
        expect(prosCrownPath).toBeInTheDocument();
        expect(prosCrownPath).not.toHaveAttribute('transform');

        const disabledPath = crown55.querySelector('[data-effect="disabled"] path');
        expect(disabledPath).toBeInTheDocument();
        expect(disabledPath).not.toHaveAttribute('transform');
    });

    it('renders completion checkmark and active marker for plan overlay teeth', () => {
        const mockOverlay = {
            planId: 1,
            phaseId: 2,
            teeth: {
                '11': {
                    status: 'completed',
                    phaseName: 'Phase 1',
                    procedureCodes: ['REST_COMP'],
                    color: '#059669',
                    badge: 'P1',
                },
                '12': {
                    status: 'active',
                    phaseName: 'Phase 1',
                    procedureCodes: ['ENDO_RCT'],
                    color: '#2563eb',
                    badge: 'P1',
                },
            },
        };

        render(
            <DentalChartSVG
                teethStatus={{}}
                onToothClick={vi.fn()}
                isPediatric={false}
                planOverlay={mockOverlay}
            />,
        );

        expect(screen.getByTestId('plan-overlay-check-11')).toBeInTheDocument();
        expect(screen.getByTestId('plan-overlay-active-12')).toBeInTheDocument();
    });

    it('includes dark-mode contrast classes and compact desktop width classes while preserving SVG crown dimensions', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} />,
        );

        const chartCard = container.querySelector('[data-dentition="permanent"]');
        expect(chartCard.className).toContain('dark:bg-slate-900/70');
        const heading = screen.getByRole('heading', { level: 3 });
        expect(heading.className).toContain('dark:text-slate-100');

        const firstToothButton = container.querySelector('button[data-tooth-key="18"]');
        expect(firstToothButton.className).toContain('xl:w-[44px]');
        expect(firstToothButton.className).toContain('2xl:w-[50px]');

        const firstCrown = container.querySelector('svg[data-layer="crown"][data-tooth-key="18"]');
        expect(firstCrown).toHaveAttribute('width', '50');
        expect(firstCrown).toHaveAttribute('height', '60');
    });
});

describe('DentalChartSVG standard orientation, lower-jaw label visibility, and clinical data safety', () => {
    it('renders adult quadrants in standard dental orientation (patient right on screen-left, patient left on screen-right)', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={false} showRoots />,
        );

        const header = container.querySelector('[data-chart-orientation-header]');
        expect(header).toBeInTheDocument();
        const sides = Array.from(header.querySelectorAll('[data-chart-side]')).map((n) => n.dataset.chartSide);
        expect(sides).toEqual(['patient-right', 'patient-left']);

        const upperKeys = Array.from(container.querySelectorAll('[data-arch="upper"] svg[data-layer="crown"]'))
            .map((el) => el.getAttribute('data-tooth-key'));
        const lowerKeys = Array.from(container.querySelectorAll('[data-arch="lower"] svg[data-layer="crown"]'))
            .map((el) => el.getAttribute('data-tooth-key'));

        expect(upperKeys).toEqual(['18', '17', '16', '15', '14', '13', '12', '11', '21', '22', '23', '24', '25', '26', '27', '28']);
        expect(lowerKeys).toEqual(['48', '47', '46', '45', '44', '43', '42', '41', '31', '32', '33', '34', '35', '36', '37', '38']);
    });

    it('renders pediatric quadrants in standard dental orientation', () => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric showRoots />,
        );

        const upperKeys = Array.from(container.querySelectorAll('[data-arch="upper"] svg[data-layer="crown"]'))
            .map((el) => el.getAttribute('data-tooth-key'));
        const lowerKeys = Array.from(container.querySelectorAll('[data-arch="lower"] svg[data-layer="crown"]'))
            .map((el) => el.getAttribute('data-tooth-key'));

        expect(upperKeys).toEqual(['55', '54', '53', '52', '51', '61', '62', '63', '64', '65']);
        expect(lowerKeys).toEqual(['85', '84', '83', '82', '81', '71', '72', '73', '74', '75']);
    });

    it.each([
        { isPediatric: false, showRoots: true, expectedCount: 32, lowerSample: '46' },
        { isPediatric: false, showRoots: false, expectedCount: 32, lowerSample: '36' },
        { isPediatric: true, showRoots: true, expectedCount: 20, lowerSample: '85' },
    ])('renders notation labels in-flow without negative bottom overflow for pediatric=$isPediatric roots=$showRoots', ({
        isPediatric,
        showRoots,
        expectedCount,
        lowerSample,
    }) => {
        const { container } = render(
            <DentalChartSVG teethStatus={{}} onToothClick={vi.fn()} isPediatric={isPediatric} showRoots={showRoots} />,
        );

        const labels = container.querySelectorAll('[data-layer="notation-label"]');
        expect(labels).toHaveLength(expectedCount);
        labels.forEach((label) => {
            const wrapper = label.parentElement;
            expect(wrapper.className).not.toContain('-bottom-');
            expect(wrapper.className).not.toContain('absolute');
        });

        const lowerLabel = container.querySelector(`[data-layer="notation-label"][data-tooth-key="${lowerSample}"]`);
        expect(lowerLabel).toBeInTheDocument();
        expect(lowerLabel.textContent).toBeTruthy();
    });

    it('preserves canonical FDI key binding and emitted source ids for existing patient records', () => {
        const onToothClick = vi.fn();
        const persistedTeethStatus = {
            '16': { condition: 'Filled' },
            '26': { condition: 'Crown' },
            '36': { condition: 'RootCanal' },
            '46': { condition: 'Decayed' },
        };

        const { container } = render(
            <DentalChartSVG teethStatus={persistedTeethStatus} onToothClick={onToothClick} isPediatric={false} showRoots />,
        );

        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="16"] [data-layer-role="base-anatomy"] path'))
            .toHaveAttribute('fill', '#bfdbfe');
        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="26"] [data-layer-role="base-anatomy"] path'))
            .toHaveAttribute('fill', '#fef08a');
        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="36"] [data-layer-role="base-anatomy"] path'))
            .toHaveAttribute('fill', '#e9d5ff');
        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="46"] [data-layer-role="base-anatomy"] path'))
            .toHaveAttribute('fill', '#fecaca');

        expect(container.querySelector('[data-layer="notation-label"][data-tooth-key="16"]')).toHaveTextContent('UR6');
        expect(container.querySelector('[data-layer="notation-label"][data-tooth-key="46"]')).toHaveTextContent('LR6');

        fireEvent.click(container.querySelector('button[data-tooth-key="16"]'));
        fireEvent.click(container.querySelector('button[data-tooth-key="46"]'));
        expect(onToothClick).toHaveBeenNthCalledWith(1, 3);
        expect(onToothClick).toHaveBeenNthCalledWith(2, 30);
    });

    it('renders sibling bridge connector overlay without mutating crown SVGs and hides natural roots on pontics', () => {
        const projection = createClinicalChartProjection({
            projectionId: 'bridge-roles-test',
            dentition: 'permanent',
            teeth: {
                '14': {
                    toothKey: '14',
                    lifecycle: 'PRESENT',
                    procedures: [{
                        visualId: 'wi-10',
                        code: 'PROS_BRIDGE',
                        phase: 'completed',
                        targets: [{ kind: 'tooth', toothKey: '14', targetRole: 'abutment' }],
                    }],
                },
                '15': {
                    toothKey: '15',
                    lifecycle: 'PRESENT',
                    procedures: [{
                        visualId: 'wi-10',
                        code: 'PROS_BRIDGE',
                        phase: 'completed',
                        targets: [{ kind: 'tooth', toothKey: '15', targetRole: 'pontic' }],
                    }],
                },
                '16': {
                    toothKey: '16',
                    lifecycle: 'PRESENT',
                    procedures: [{
                        visualId: 'wi-10',
                        code: 'PROS_BRIDGE',
                        phase: 'completed',
                        targets: [{ kind: 'tooth', toothKey: '16', targetRole: 'retainer' }],
                    }],
                },
            },
        });
        const visuals = resolveClinicalChartVisuals(projection);
        const bridgeSpans = [{
            bridgeId: 'wi-10',
            phase: 'completed',
            styleColorKey: null,
            units: [
                { toothKey: '14', targetRole: 'abutment' },
                { toothKey: '15', targetRole: 'pontic' },
                { toothKey: '16', targetRole: 'retainer' },
            ],
        }];

        const { container } = render(
            <DentalChartSVG
                teethStatus={{}}
                toothVisuals={visuals}
                bridgeSpans={bridgeSpans}
                onToothClick={vi.fn()}
                isPediatric={false}
                showRoots
            />,
        );

        const connectorSvg = container.querySelector('svg[data-layer="bridge-connectors"][data-arch="upper"]');
        expect(connectorSvg).toBeInTheDocument();
        const spanGroup = connectorSvg.querySelector('g[data-bridge-id="wi-10"]');
        expect(spanGroup).toHaveAttribute('data-bridge-teeth', '16,15,14');
        expect(spanGroup).toHaveAttribute('data-phase', 'completed');

        // Connectors must live outside SVGTooth crowns
        expect(container.querySelector('svg[data-layer="crown"] [data-layer="bridge-connectors"]')).toBeNull();

        // Role-specific data attributes and pontic root hiding
        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="14"] [data-effect="bridge-unit"]'))
            .toHaveAttribute('data-target-role', 'abutment');
        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="15"] [data-effect="bridge-unit"]'))
            .toHaveAttribute('data-target-role', 'pontic');
        expect(container.querySelector('svg[data-layer="crown"][data-tooth-key="16"] [data-effect="bridge-unit"]'))
            .toHaveAttribute('data-target-role', 'retainer');

        // Pontic in completed phase hides natural roots; abutment keeps roots
        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="15"] [data-layer-role="base-anatomy"]'))
            .toHaveAttribute('opacity', '0');
        expect(container.querySelector('svg[data-layer="roots"][data-tooth-key="14"] [data-layer-role="base-anatomy"]'))
            .toHaveAttribute('opacity', '1');
    });
});

