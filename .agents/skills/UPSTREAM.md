# Upstream AI Hero skills

Source: https://github.com/mattpocock/skills at commit `4ae2317`.

Invocation restrictions: target coding agent enforcement could not be verified without invoking an installed skill; no installed skill was executed.

| Skill | Invocation mode | Adaptation |
|---|---|---|
| grilling | model-invocable | Bound questions and require approval for glossary/ADR edits. |
| grill-me | owner-only | Bound questions and require approval for glossary/ADR edits. |
| writing-for-agents | model-invocable | Common DENTIX scope and authority rules. |
| grill-with-docs | owner-only | Bound questions and require approval for glossary/ADR edits. |
| domain-modeling | model-invocable | Bound questions and require approval for glossary/ADR edits. |
| improve-codebase-architecture | owner-only | Read-only survey and scratch report, owner initiated. |
| codebase-design | model-invocable | Common DENTIX scope and authority rules. |
| retro | owner-only | Propose environment changes; approval required for edits. |
| research | owner-only | Owner approves findings filename. |
| wizard | owner-only | Keep scripts unexecuted and in scratch unless requested. |
| prototype | owner-only | Require approval for branches, push and production paths; follow UI contracts. |
| to-questionnaire | owner-only | Use scratch output unless requested. |
| tdd | model-invocable | Use DENTIX verification gate; test-first only when requested. |

## Upstream MIT LICENSE

```text
MIT License

Copyright (c) 2026 Matt Pocock

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

# Upstream Charles Liu skills

Source: https://github.com/LemonFace0309/charles-skills at commit `e641bb1df5edce508f9482937be798bd837a2c6c`.

| Skill | Invocation mode | License | Adaptation |
|---|---|---|---|
| charles-unslop | model-invocable | CC BY 4.0 | Preserved Damir Sokolovsky / Charles Liu attribution; bare `%` in `SKILL.md` written as `percent`; `evals/`, `examples/`, `scripts/` omitted; subordinate to `AGENTS.md` and `DENTIX_UI_PRINCIPLES.md`. |
| charles-design-principles | model-invocable | MIT | Bare `%` in `SKILL.md` written as `percent`; `evals/`, `examples/`, `scripts/` omitted; subordinate to `AGENTS.md` and `DENTIX_UI_PRINCIPLES.md`. |
| charles-ux-animation | model-invocable | MIT | Bare `%` in `SKILL.md` written as `percent`; `evals/`, `examples/`, `scripts/` omitted; subordinate to `AGENTS.md` and `DENTIX_UI_PRINCIPLES.md`. |
| charles-polish | owner-only | MIT | `disable-model-invocation: true`; bare `%` in `SKILL.md` written as `percent`; `evals/`, `examples/`, `scripts/` omitted. |
| charles-color-analysis | owner-only | MIT | `disable-model-invocation: true`; bare `%` in `SKILL.md` written as `percent`; `evals/`, `examples/`, `scripts/` omitted. |
| charles-design-laws | owner-only | MIT | `disable-model-invocation: true`; bare `%` in `SKILL.md` written as `percent`; `evals/`, `examples/`, `scripts/` omitted. |
| charles-design-tips | owner-only | MIT | `disable-model-invocation: true`; bare `%` in `SKILL.md` written as `percent`; `evals/`, `examples/`, `scripts/` omitted. |
| charles-app-audit | owner-only | MIT | `disable-model-invocation: true`; read-only security checklist; `evals/`, `examples/`, `scripts/` omitted. |

Skipped upstream skills (19 of 27): 7 video/reel editing skills (`charles-reel-plans`, `charles-scripting-voice`, `charles-claude-editing`, `charles-explainers-assets`, `charles-3d-explainers`, `charles-arcade-assets`, `charles-launch-videos`), 4 unrelated QoL/macOS/lesson helpers (`charles-eli14`, `charles-learn-anything`, `charles-review-artifact`, `charles-storage-cleanup`), 4 poster/store/graphic/style generators (`charles-create-graphics`, `charles-create-posters`, `charles-store-screenshots`, `charles-extract-aesthetic`), heavy WebGL/macOS asset generators (`charles-hero-mockups`, `charles-hero-effects`), glassmorphism-heavy `charles-liquid-glass` (conflicts with `DENTIX_UI_PRINCIPLES.md` §§8–9), and redundant `charles-unreasonable-craft`.

## Upstream MIT LICENSE (Charles Liu skills)

```text
MIT License

Copyright (c) 2026 Charles Liu

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Upstream CC BY 4.0 Attribution (`charles-unslop`)

`charles-unslop` is adapted from [unslop](https://github.com/heydamir/unslop) by Damir Sokolovsky ([@heydamir](https://x.com/heydamir)) and [charles-unslop](https://github.com/LemonFace0309/charles-skills/tree/main/skills/design/charles-unslop) by Charles Liu under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). DENTIX adaptations: bare `%` tokens in `SKILL.md` rewritten to `percent` for static linter compatibility, `evals/`, `examples/`, and `scripts/` omitted, and precedence deferred to `AGENTS.md` and `DENTIX_UI_PRINCIPLES.md`.
