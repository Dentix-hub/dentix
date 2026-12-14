import {
    rules,
    isTestFile,
    collectLineFindings,
    scanSourceText,
    scanAddedDiffText,
} from '../../scripts/check-design-system-guardrails.mjs';

describe('Design System V2 guardrails (Wave 6.3)', () => {
    it('exports all six original rules and three Wave 6 anti-AI-slop rules', () => {
        const ids = rules.map((r) => r.id);
        expect(ids).toEqual([
            'arbitrary-z-index',
            'arbitrary-radius',
            'arbitrary-shadow',
            'raw-portal',
            'raw-fullscreen-overlay',
            'direct-overlay-library-import',
            'decorative-gradient',
            'content-backdrop-blur',
            'raw-ui-emoji',
        ]);
    });

    it('flags decorative-gradient, content-backdrop-blur, and raw-ui-emoji in feature files', () => {
        const sample = [
            '<div className="bg-gradient-to-r from-indigo-500 to-cyan-500 backdrop-blur-md">',
            '  <span>🚀 Launch</span>',
            '</div>',
        ].join('\n');

        const findings = scanSourceText(sample, 'src/features/admin/SuperAdmin/Sample.jsx');
        expect(findings.map((f) => f.rule)).toEqual([
            'decorative-gradient',
            'content-backdrop-blur',
            'raw-ui-emoji',
        ]);
        expect(findings.map((f) => f.line)).toEqual([1, 1, 2]);
    });

    it('exempts shared/ui overlay primitives from content-backdrop-blur while enforcing decorative-gradient', () => {
        const line = '<div className="backdrop-blur-sm bg-gradient-to-br from-sky-500" />';
        const findings = collectLineFindings(line, 'src/shared/ui/Modal.jsx', 14);
        expect(findings.map((f) => f.rule)).toEqual(['decorative-gradient']);
    });

    it('exempts allowlisted voice/formatter/bootstrap files from raw-ui-emoji', () => {
        const allowlisted = [
            'src/hooks/useTextToSpeech.js',
            'src/main.jsx',
            'src/utils/aiResponseFormatter.js',
        ];
        for (const filePath of allowlisted) {
            const findings = scanSourceText('const label = "📋 Dental chart";', filePath);
            expect(findings.some((f) => f.rule === 'raw-ui-emoji')).toBe(false);
        }
    });

    it('skips test and spec files for Wave 6 anti-AI-slop rules', () => {
        expect(isTestFile('src/features/admin/SuperAdmin/SecurityPanel.test.jsx')).toBe(true);
        expect(isTestFile('src/tests/sample.spec.ts')).toBe(true);
        expect(isTestFile('src/features/admin/SuperAdmin/SecurityPanel.jsx')).toBe(false);

        const findings = scanSourceText(
            '<div className="bg-gradient-to-r backdrop-blur-md">🎉</div>',
            'src/features/admin/SuperAdmin/SecurityPanel.test.jsx',
        );
        expect(findings).toEqual([]);
    });

    it('scanAddedDiffText inspects only added JS/JSX/TS/TSX lines and ignores deletions, context, /dev/null, and non-JS files', () => {
        const diffText = [
            'diff --git a/frontend/src/locales/ar/translation.json b/frontend/src/locales/ar/translation.json',
            '--- a/frontend/src/locales/ar/translation.json',
            '+++ b/frontend/src/locales/ar/translation.json',
            '@@ -10,0 +11 @@',
            '+  "hint": "🎉"',
            'diff --git a/frontend/src/features/old/Removed.jsx b/frontend/src/features/old/Removed.jsx',
            '--- a/frontend/src/features/old/Removed.jsx',
            '+++ /dev/null',
            '@@ -1 +0,0 @@',
            '+<div className="bg-gradient-to-r" />',
            'diff --git a/frontend/src/features/admin/SuperAdmin/Widget.jsx b/frontend/src/features/admin/SuperAdmin/Widget.jsx',
            '--- a/frontend/src/features/admin/SuperAdmin/Widget.jsx',
            '+++ b/frontend/src/features/admin/SuperAdmin/Widget.jsx',
            '@@ -12,2 +12,3 @@',
            ' <div className="backdrop-blur-md">',
            '-<div className="bg-gradient-to-r" />',
            '+<div className="bg-gradient-to-tr rounded-card">🔥</div>',
        ].join('\n');

        const findings = scanAddedDiffText(diffText);
        expect(findings).toEqual([
            expect.objectContaining({
                rule: 'decorative-gradient',
                file: 'src/features/admin/SuperAdmin/Widget.jsx',
                line: 13,
            }),
            expect.objectContaining({
                rule: 'raw-ui-emoji',
                file: 'src/features/admin/SuperAdmin/Widget.jsx',
                line: 13,
            }),
        ]);
    });
});
