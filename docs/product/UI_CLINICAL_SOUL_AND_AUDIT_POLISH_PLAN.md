<!-- CLASSIFICATION: ACTIVE -->
# DENTIX Clinical Soul & Design-Audit Polish Plan

- **Status:** `COMPLETED` (`10 / 10` tasks completed)
- **Date:** `2026-12-14`
- **Base Branch & Commit:** `staging` (`9776e3ee` — immediately following PR `#414` *Dentix Clinical Workspace 6-wave redesign*)
- **Target Feature Branch:** `feat/ui-clinical-soul-and-audit-polish` (all 10 tasks implemented and verified locally on this single branch, then pushed and opened as **one consolidated Pull Request** into `staging` so GitHub CI runs once)
- **Governing Internal References:**
  - `DENTIX_UI_PRINCIPLES.md` (17 canonical UI governance principles)
  - `frontend/DESIGN.md` (Dentix Clinical Workspace Design System V2)
  - `docs/product/UI_TOKEN_CONTRACT.md`
  - `docs/product/UI_PAGE_PATTERN_CONTRACT.md`
  - `docs/product/UI_PROFESSIONAL_REDESIGN_PLAN.md`
- **External UX/UI Standards Applied:**
  - **WCAG 2.1 AA / Stripe Accessible Color Systems:** `>= 4.5:1` contrast for normal text/buttons/badges, `>= 3:1` for large text and non-text UI components.
  - **Google Material 3 Typography:** Semantic role scale + Arabic script `+7%` line-height readability uplift (`~1.62` on Arabic UI).
  - **Apple HIG Typography:** `>= 12px` minimum legible UI text; no `Thin`/`Light` weights in small text.
  - **Nielsen Norman Group (NN/g):** Human-readable first column in data tables, sortable/searchable tables, purposeful empty states with primary CTAs, progressive disclosure, permanent labels above inputs, error prevention, and preattentive sorted bar charts instead of Pie/Donut comparisons.
  - **GOV.UK Design System:** Multi-signal error & destructive indicators (`border + color + icon + text`), verb+noun action labels.
  - **Google `web.dev` / Laws of UX:** Comfortable touch targets (`44–48px` minimum, `>= 8px` gap between adjacent row/card triggers).
  - **Netflix TechBlog (Hawkins):** Single canonical primitive implementation per control (`<Modal>`, `<Button>`, `<Input>`, `<Select>`, `<Badge>`, `<TabGroup>`, `<DentixMenu>`).

---

## Non-Negotiable Invariants

1. **UI / Frontend & Mobile Theme Only:** Zero API contract changes, zero database/Alembic schema changes, and zero business-rule or route-semantics regressions.
2. **Tenant Isolation & RBAC Preserved:** Never weaken role/permission checks, clinical write feature flags, or tenant scoping.
3. **Test Hooks Preserved:** Preserve all existing `data-testid` and `aria-*` hooks used by Vitest and Playwright; update tests intentionally only where visual/behavioral fixes explicitly require it (e.g., `designSystemGuardrails.test.js` or intentional Playwright visual baselines).
4. **Full AR/EN (RTL/LTR) & Light/Dark Parity:** Every new or modified UI string MUST exist in both `frontend/src/locales/ar/translation.json` and `frontend/src/locales/en/translation.json` (`0` key drift). Always use logical CSS properties (`ms-*`, `me-*`, `ps-*`, `pe-*`, `start-*`, `end-*`, `text-start`, `text-end`). Never alter the anatomical dental chart orientation (`dir="ltr"` inside `DentalChartSVG.jsx`).
5. **Anti-AI-Slop + Clinical Soul Balance:** Never reintroduce `bg-gradient-*`, `backdrop-blur` on content surfaces, decorative `hover:scale` / `animate-bounce` / infinite pulse, arbitrary `rounded-[...]` / `z-[...]`, or raw UI emojis.
6. **Truthful Local Verification After Every Task:** Mark a task `DONE` in the Master Progress Tracker ONLY after running its targeted verification commands locally and logging real exit codes and counts in the Verification Log below.

---

## Design Direction — Restoring "Clinical Soul" Without Losing Calm Clarity

### Diagnosis: Why `staging` (`9776e3ee`) Felt Sterile After PR `#414`
PR `#414` successfully removed rainbow gradients, `glass-card` translucency, and heavy decorative shadows. However, it over-corrected from ~40% visual noise down to ~2% color:
- Light-mode `--background` (`#f8fafc`) and card `--surface` (`#ffffff`) differ by ~2% luminance, while cards dropped all subtle elevation (`shadow-low`), flattening containers into a stark wireframe.
- Semantic icon colors were stripped even where already computed—for instance, `PatientTimeline.jsx:25-69` computes emerald/blue/teal/amber icon styles, yet line `97` ignores `event.color`/`event.bg` and renders every timeline node in flat muted gray.
- All four Dashboard KPI tiles look visually uniform, `PatientInfoCard` lacks a human patient identity anchor, and `AuthLayout` renders a bare white box.
- Simultaneously, audit scans at `9776e3ee` show WCAG AA contrast failures on `#0ea5e9` (`primary` = `2.77:1` on white, `2.51:1` on `bg-primary/10`), `Badge` semantic tints (`2.95:1–4.23:1`), `text-slate-400` (`2.56:1`), and `dentix_mobile` (`AppColors.primaryDark` `#0284C7` = `4.10:1`).

### The 5 Clinical Warmth & Craft Rules (True 60 / 30 / 10 Balance)
1. **Tactile Surface Separation:** Set light `--background` to `#f1f5f9` (cool clinical slate) against opaque `--surface: #ffffff` cards with crisp `1px` `border-border` and a subtle `--shadow-low` (`0 1px 2px rgba(15,23,42,0.05), 0 1px 3px rgba(15,23,42,0.03)`) on canonical `Card`, `StatCard`, and primary dashboard/workspace cards. Keep `shadow-medium`/`shadow-high` strictly on floating overlays.
2. **Soft Semantic Icon Wells (`36–40px` `rounded-control`):** Strictly semantic tints (NEVER random multi-color decoration; NEVER green for debt, expenses, or lab costs):
   - **Primary / Schedule / Clinical Action:** `bg-primary-50 border border-primary-200/70 text-primary-700 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-300`
   - **Collected Cash / Completed / Success:** `bg-emerald-50 border border-emerald-200/70 text-emerald-700 dark:bg-emerald-950/50 dark:border-emerald-800/60 dark:text-emerald-300`
   - **Outstanding / Pending / Warning:** `bg-amber-50 border border-amber-200/70 text-amber-800 dark:bg-amber-950/50 dark:border-amber-800/60 dark:text-amber-300`
   - **Labs / Clinical Neutral Accent:** `bg-teal-50 border border-teal-200/70 text-teal-700 dark:bg-teal-950/50 dark:border-teal-800/60 dark:text-teal-300`
   - **Overdue / Error / Danger:** `bg-red-50 border border-red-200/70 text-red-700 dark:bg-red-950/50 dark:border-red-800/60 dark:text-red-300`
3. **One Signature Focal Anchor per Core Screen:**
   - **Dashboard (`Dashboard.jsx`):** Hero KPI card ("Daily Income") receives a crisp top brand accent (`border-t-[3px] border-t-primary-700`) + ultra-subtle clinical tint (`bg-primary-50/40 dark:bg-primary-950/20`) + `40x40px` semantic Icon Well; adjacent 3 KPI cards remain crisp opaque white with distinct semantic Icon Wells.
   - **Patient Profile (`PatientInfoCard.jsx`):** Add a crisp `48x48px` patient monogram avatar tile (`bg-primary-50 border border-primary-200/70 text-primary-800 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-200`) + semantic start accent border when `patient.medical_alert?.has_alert` is active.
   - **Sidebar Navigation (`Layout.jsx`):** Crisp active nav pill (`bg-primary-50 border border-primary-200/80 text-primary-800 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-200` + `3px` start bar) and calm colorized hover feedback on theme/language controls.
   - **Authentication (`AuthLayout.jsx`):** Crisp `h-1.5` top brand bar (`bg-primary-700`), `shadow-medium` card presence, and subtle clinical trust footer cue.
4. **Calm Tactile Feedback:** Crisp `duration-fast` (`120ms`) border/shadow feedback on interactive cards (`hover:border-primary-300 dark:hover:border-primary-700 hover:shadow-low`), honoring `prefers-reduced-motion`.
5. **Zero Contrast Regression:** Every button, active tab, badge, link, and chart axis label MUST pass WCAG 2.1 AA (`>= 4.5:1` text, `>= 3:1` UI/large text).

---

## Master Progress Tracker

| Task | Wave | Scope | Status | Commit | Verification Result |
|---|---|---|---|---|---|
| **Task 1** | Wave 1 | Core contrast tokens, tactile `#f1f5f9` canvas, Arabic `line-height` & Flutter theme sync | `DONE` | `ebcc9ee1` | `lint` 0 warn, `build` exit 0, `designSystemGuardrails` 6/6, WCAG `5.93:1`/`5.47:1`; Flutter CLI absent |
| **Task 2** | Wave 1 | Shared UI primitives (`Badge`, `Button`, `Card`, `StatCard`, `EmptyState`, `Input`, `Select`, `IconButton`) + `size="xs"` / `neutral` fix | `DONE` | `7cfafad8` | `vitest` 16 files / 84 passed (exit 0), `lint` 0 warn, diff guardrails 0 new |
| **Task 3** | Wave 1 | Clinical Soul in `Layout`, `Dashboard` (mobile order + onboarding mount), `PatientInfoCard`, `PatientTimeline`, `AuthLayout` | `DONE` | `4feb36fc` | `vitest` 6 files / 52 passed (exit 0), `lint` 0 warn, diff guardrails 0 new |
| **Task 4** | Wave 2 | Migrate legacy overlays (`PrescriptionModal` + full i18n/labels, `EditPatientModal`, `PatientScanner`) | `DONE` | `cc42d7ff` | `vitest` 3 files / 22 passed (exit 0), `lint` 0 warn, legacy guardrails 31->25, diff guardrails 0 new |
| **Task 5** | Wave 2 | Migrate 5 Inventory/Labs legacy overlays + `ReceiveStockModal` contrast + remove all 9 raw emojis | `DONE` | `f1f567dd` | `vitest` 33 files / 360 passed (exit 0), `lint` 0 warn, legacy guardrails 25->4 (`z-[...]=0`, `emoji=0`), diff guardrails 0 new |
| **Task 6** | Wave 2 | Appointments, `WeeklyCalendar.css` missing statuses, `FollowUpDashboard` i18n/mobile, `CommandPalette` URL fix | `DONE` | `59561ce5` | `vitest` 5 files / 43 passed (exit 0), `lint` 0 warn, diff guardrails 0 new |
| **Task 7** | Wave 3 | Finance V2 contrast, `PatientAccountsPage` column order & sorting, `PayrollPage` empty CTA, `ReportsPage` i18n | `DONE` | `8d089cee` | `vitest` 15 files / 89 passed (exit 0), `lint` 0 warn, diff guardrails 0 new, i18n diff=0 |
| **Task 8** | Wave 3 | Progressive disclosure (`DentixMenu`) in `PatientTable`/`PatientBilling`, `PatientFiles` mobile bar, `AIChat` draft controls, `UsersManager`/`ServicesSettings` | `DONE` | `c3974fcc` | `vitest` 29 files / 208 passed (exit 0), `lint` 0 warn, diff guardrails 0 new, i18n diff=0 |
| **Task 9** | Wave 3 | Replace 4 `PieChart`s with sorted horizontal `BarChart`s + sweep `text-slate-400`, `font-black` & `<12px` micro-text | `DONE` | `bf9ba1fd` | `vitest` 110 files / 764 passed (exit 0), `lint` 0 warn, diff guardrails 0 new; `PieChart`=0, `slate-400`=0, non-SVG `font-black`=0, non-SVG `<11px`=0 |
| **Task 10** | Wave 4 | Expand `check-design-system-guardrails.mjs`, run full local verification matrix, refresh visual snapshots if needed & open ONE PR to `staging` | `DONE` | `Task 10 commit` | `lint` 0 warn, full `vitest` 214 files / 1611 passed, `build` + PWA (133 entries, 3.40 MiB) exit 0, diff guardrails 0 new (12 rules), i18n 4039/4039 diff=0; Playwright/Flutter deferred to CI |

---

## Post-Task Review Protocol

After completing each task (and before moving to the next task):
1. Run targeted Vitest tests for touched modules, `npm run lint`, and `node scripts/check-design-system-guardrails.mjs --diff-base=origin/staging` (from `frontend/`).
2. Update all `[ ]` checkboxes inside that task's section to `[x]`.
3. Update the task's row in the **Master Progress Tracker** (`DONE`, commit SHA, exact verification summary).
4. Append a timestamped entry to the **Task Verification Log** at the bottom of this file with commands run and actual exit codes.
5. Commit the task cleanly on branch `feat/ui-clinical-soul-and-audit-polish` (never commit directly to `staging`).

---

## Detailed Execution Tasks (Tasks 1–10 across 4 Waves)

### Wave 1 — Tokens, Contrast, Shared Primitives & Clinical Soul

#### Task 1: Core Contrast, Tactile Canvas, Arabic Typography & Mobile Theme Sync
- **Branch Setup (First Step):**
  - [x] Verify clean `staging` at `9776e3ee` and create `git checkout -b feat/ui-clinical-soul-and-audit-polish` from `staging`.
- **Files to Update:**
  - `frontend/src/index.css`
  - `frontend/tailwind.config.js`
  - `frontend/DESIGN.md`
  - `dentix_mobile/lib/core/theme/app_colors.dart`
  - `dentix_mobile/lib/core/theme/app_theme.dart`
- **Checklist:**
  - [x] In `frontend/src/index.css`: change light `:root` `--background` from `#f8fafc` to `#f1f5f9` (maintaining subtle contrast under `#ffffff` `--surface` cards); keep `.dark` `--background: #0b1121`.
  - [x] Refine `--shadow-low` (`0 1px 2px rgba(15, 23, 42, 0.05), 0 1px 3px rgba(15, 23, 42, 0.03)`) for calm tactile card separation.
  - [x] Add `--primary-solid: #0369a1` (`primary-700`, WCAG `5.93:1` with white text) and `--primary-text: #0369a1` in `:root` (overridden to `#38bdf8` in `.dark`). Expose `primary-solid` / `primary-text` or document `text-primary-700 dark:text-primary-400` & `bg-primary-700` across `tailwind.config.js` & `frontend/DESIGN.md`.
  - [x] Add Arabic line-height readability uplift in `frontend/src/index.css`: `html[lang="ar"] body { line-height: 1.62; }` (aligned with Google Material 3's ~`+7%` Arabic script line-height rule).
  - [x] Keep `.touch-target { min-width: 44px; min-height: 44px; }` and add `.touch-target-lg { min-width: 48px; min-height: 48px; }` for primary mobile action targets.
  - [x] Update `dentix_mobile/lib/core/theme/app_colors.dart` and `app_theme.dart`: set light primary interactive tone (`primaryDark`) from `0xFF0284C7` (`4.10:1` with white) to `0xFF0369A1` (`5.93:1` AA pass), and use `0xFF0F766E` (`secondaryDark`, `5.47:1` with white) for `onSecondary: Colors.white` surfaces (`secondary` `0xFF14B8A6` only achieves `2.55:1` with white).
  - [x] Sync `frontend/DESIGN.md` with the updated `#f1f5f9` light canvas, `--shadow-low` tactile rule, `primary-700` AA contrast rule, and Semantic Icon Well specification.
- **Local Verification:**
  - [x] Verify WCAG contrast mathematically (`#0369a1` on `#ffffff` = `5.93:1`, `#0f766e` on `#ffffff` = `5.47:1`).
  - [x] Run `cd frontend && npm run lint && npm run build`.
  - [x] Check `dentix_mobile` with `flutter analyze` / `dart format` if Flutter CLI is installed, or run Node theme parity test (`vitest run src/tests/designSystemGuardrails.test.js`).

#### Task 2: Canonical Shared Primitives Upgrade & Fixing `size="xs"` / `variant="neutral"` Bugs
- **Context:** At `9776e3ee`, `Badge.jsx` only defines `sm | md | lg` and `default | primary | success | warning | danger | info`, yet feature code passes `size="xs"` (`18+` Badge sites) and `variant="neutral"` (`WorkflowTemplateList.jsx:183,202`, `HistoricalCareSessionModal.jsx:497`, `GenericVisitWorkspace.jsx:457,844`), injecting literal `"undefined"` into DOM `className`. `Button.jsx` also lacks `size="xs"` and silently inflates `xs` calls (`NextVisitQueue.jsx`, `FollowUpDashboard.jsx`, `GenericVisitWorkspace.jsx`, `WorkflowTemplateEditor.jsx`) to `md`.
- **Files to Update:**
  - `frontend/src/shared/ui/Badge.jsx`
  - `frontend/src/shared/ui/Button.jsx`
  - `frontend/src/shared/ui/Card.jsx`
  - `frontend/src/shared/ui/StatCard.jsx`
  - `frontend/src/shared/ui/EmptyState.jsx`
  - `frontend/src/shared/ui/Input.jsx`
  - `frontend/src/shared/ui/Select.jsx`
  - `frontend/src/shared/ui/IconButton.jsx`
- **Checklist:**
  - [x] **`Badge.jsx`:**
    - Upgrade every light-mode variant to WCAG AA `>= 4.5:1`:
      - `default` & `neutral`: `bg-slate-100 text-slate-800 border border-slate-200 dark:bg-slate-800 dark:text-slate-200 dark:border-slate-700`
      - `primary`: `bg-primary-50 text-primary-800 border border-primary-200 dark:bg-primary-950/60 dark:text-primary-300 dark:border-primary-800/60`
      - `success`: `bg-emerald-50 text-emerald-800 border border-emerald-200 dark:bg-emerald-950/60 dark:text-emerald-300 dark:border-emerald-800/60`
      - `warning`: `bg-amber-50 text-amber-900 border border-amber-200 dark:bg-amber-950/60 dark:text-amber-300 dark:border-amber-800/60`
      - `danger`: `bg-red-50 text-red-800 border border-red-200 dark:bg-red-950/60 dark:text-red-300 dark:border-red-800/60`
      - `info`: `bg-blue-50 text-blue-800 border border-blue-200 dark:bg-blue-950/60 dark:text-blue-300 dark:border-blue-800/60`
    - Support `xs: 'px-2 py-0.5 text-xs'` (floor at `12px`, NEVER `10px`) and raise `sm` from `text-[10px]` to `px-2.5 py-0.5 text-xs`; fallback safely via `variants[variant] || variants.default` and `sizes[size] || sizes.md` so `"undefined"` can never be emitted.
  - [x] **`Button.jsx`:**
    - Add explicit `xs: 'px-2.5 py-1.5 text-xs min-h-9'` (with `h-3 w-3` icon sizing when `size === 'xs' || size === 'sm'`) and ensure `md` includes `min-h-11` for comfortable touch ergonomics.
  - [x] **`Card.jsx`:**
    - Add `shadow-low` onto the outer container (`bg-surface border border-border rounded-card shadow-low overflow-hidden`) and responsive padding `p-4 sm:p-6`.
  - [x] **`StatCard.jsx`:**
    - Render a keyboard-accessible `<button type="button">` wrapper when `onClick` is provided (fixes inaccessible clickable `<div>` at lines `18-27`).
    - Add semantic `h-10 w-10 rounded-control` Icon Well using `TONE_MAP` (`primary`, `emerald/success`, `amber/warning`, `red/rose/danger`, `neutral`), plus `shadow-low` and tactile hover (`hover:border-primary-300 dark:hover:border-primary-700 hover:shadow-low`).
  - [x] **`EmptyState.jsx`:**
    - Style the centered icon tile (`L14`) with soft clinical warmth (`border-primary-200/80 bg-primary-50 text-primary-700 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-300`).
  - [x] **`Input.jsx` & `Select.jsx`:**
    - Strengthen error state (`L51-52` / `L46`) to `border-2 border-danger` and render an `AlertCircle` icon (`size={14} aria-hidden="true"`) next to error text (`role="alert"`) so errors never rely on color alone (GOV.UK/NN/g).
    - Localize `Select.jsx`'s default placeholder via `useTranslation()` (`t('common.select_option', 'Select an option')`) instead of hardcoded English (`L10`), and support `placeholder={null}` when no blank option is desired.
  - [x] **`IconButton.jsx`:**
    - Replace unthemed `gray-*` classes (`L17-19`) with semantic dark-mode-safe tokens (`border-border bg-surface text-text-secondary hover:bg-surface-hover hover:text-text-primary`, `bg-primary-700 hover:bg-primary-800`, `bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300`), raise default touch target to `min-h-11 min-w-11` (`md`), add `focus-visible:ring-2 focus-visible:ring-focus`, and forward `title`/`aria-label`.
- **Local Verification:**
  - [x] Run Vitest suites covering `shared/ui`, `Appointments.test.jsx`, `NextVisitQueue.test.jsx`, `WorkflowTemplate*.test.jsx`.
  - [x] Run `npm run lint` and `node scripts/check-design-system-guardrails.mjs --diff-base=origin/staging`.

#### Task 3: Restoring Clinical Soul to App Shell, Dashboard, Patient Header/Timeline & Auth
- **Files to Update:**
  - `frontend/src/layouts/Layout.jsx`
  - `frontend/src/pages/Dashboard.jsx`
  - `frontend/src/features/dashboard/DashboardQuickActions.jsx`
  - `frontend/src/features/patients/PatientInfoCard.jsx`
  - `frontend/src/features/patients/PatientTabs/PatientTimeline.jsx`
  - `frontend/src/components/auth/AuthLayout.jsx`
  - `frontend/src/locales/ar/translation.json` & `frontend/src/locales/en/translation.json` (if any timeline filter keys are added)
- **Checklist:**
  - [x] **`Layout.jsx`:**
    - Reorder Clinic Sidebar `navItems` (`L160-192`) so `Labs` (`المعامل`) appears with daily operational items right after `Inventory` (before `Users` and `Settings`), keeping admin configuration grouped at the bottom of primary links.
    - Refine active sidebar nav link (`L377`): `bg-primary-50 border border-primary-200/80 font-semibold text-primary-800 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-200` with `bg-primary-700 dark:bg-primary-400` start accent indicator.
    - Add subtle semantic hover feedback on Language (`hover:bg-primary-50 hover:text-primary-700 dark:hover:bg-primary-950/40`) and Dark Mode (`hover:bg-amber-50 hover:text-amber-700 dark:hover:bg-amber-950/40`) controls (`L415, 429`).
    - Fix light-mode `text-slate-400` search icon at `L493` -> `text-text-muted`.
  - [x] **`Dashboard.jsx`:**
    - Give Hero KPI card ("Daily Income") signature warmth: `border-t-[3px] border-t-primary-700 dark:border-t-primary-400 bg-primary-50/40 dark:bg-primary-950/20 shadow-low`.
    - Give all 4 `KpiMetricCard` icons (`L50-80, 417-447`) a `40x40px` (`h-10 w-10 rounded-control`) semantic Icon Well (`emerald` for Daily Income, `amber` for Today's Outstanding, `primary` for Today's Appointments, `teal` for New Patients Today) + `shadow-low`.
    - **Mobile First-Screen Hierarchy Fix:** Reorder the main grid so **Today's Appointments (`L583-650`)** renders FIRST on mobile (`<lg`) above charts using responsive grid/order classes (`order-first lg:order-none`), while preserving exact 2/3 left + 1/3 right layout on `lg+`.
    - Replace the color-only status dot (`L628`) in Today's Appointments rows with a concise `<Badge size="xs">` status label (Scheduled / Waiting / In-Chair / Completed / Cancelled) so status never relies on color alone.
    - Fix Today's count badge contrast (`L592`): `bg-primary-50 border border-primary-200 text-primary-800 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-300`.
    - Mount `OnboardingChecklistWidget` (`features/onboarding/components/OnboardingChecklistWidget.jsx`) cleanly at the top of `Dashboard.jsx` (the widget already self-gates on `useOnboarding()` visibility and dismissal state).
  - [x] **`PatientInfoCard.jsx`:**
    - Add a crisp `48x48px` (`h-12 w-12`) patient monogram avatar (`bg-primary-50 border border-primary-200/70 text-primary-800 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-200`), `shadow-low` on the header card, and a semantic start accent (`border-s-4 border-s-amber-500`) when `patient.medical_alert?.has_alert` is present.
  - [x] **`PatientTimeline.jsx`:**
    - Wire the already-computed `event.bg` & `event.color` (`L25-69`) onto the icon container (`L97`) using AA-compliant contrast (`emerald-700`, `blue-700`, `teal-700`, `amber-800` on `-50` / `-950/40`) instead of uniform gray!
    - Add compact filter chips (`All / Clinical / Payments / Labs / Files`), format dates using active `i18n.language` (`ar-EG` / `en-US`) rather than `undefined` (`L109`), and translate `order.status` (`L45`) cleanly.
  - [x] **`AuthLayout.jsx`:**
    - Add a top `h-1.5` brand bar (`bg-primary-700 overflow-hidden`) inside the card (`rounded-card shadow-medium`) and a subtle clinical identity shield/divider so Login & Auth screens feel grounded and branded.
- **Local Verification:**
  - [x] Run `vitest run` on Dashboard, Layout, OnboardingChecklistWidget, PatientDetails, and Login tests.
  - [x] Verify `npm run lint` (`0` warnings) & `design:guardrails --diff-base=origin/staging`.

---

### Wave 2 — Eliminating Remaining 8 Legacy Overlays, Hardcoded Arabic & Scheduling Bugs

#### Task 4: Migrate Patient & Prescription Legacy Modals (`PrescriptionModal`, `EditPatientModal`, `PatientScanner`)
- **Files to Update:**
  - `frontend/src/shared/ui/modals/PrescriptionModal.jsx`
  - `frontend/src/features/patients/modals/EditPatientModal.jsx`
  - `frontend/src/features/patients/PatientScanner.jsx` (confirm dead/unused or migrate)
  - `frontend/src/locales/ar/translation.json`
  - `frontend/src/locales/en/translation.json`
- **Checklist:**
  - [x] **`PrescriptionModal.jsx`:**
    - Migrate from raw `fixed inset-0 z-50 backdrop-blur-sm shadow-2xl` (`L56-57`) to canonical `<Modal>` (`size="2xl"`, proper focus trap, Escape dismissal, mobile bottom-sheet adaptation).
    - Fully localize 100% of UI strings via `useTranslation()` (`rx.modal_title`, `rx.saved_meds`, `rx.drug_label`, `rx.dose_label`, `rx.notes_label`, `rx.add_drug`, `rx.print_save`, `rx.validation_empty`, etc.) with exact AR/EN key parity.
    - Add permanent `<label>`s above Drug Name, Dose, and Instructions inputs (no placeholder-only fields).
    - Replace `bg-teal-600` raw save button (`L145`) and `text-primary` link (`L132`) with `<Button variant="primary" ...>` and `<Button variant="ghost" size="sm" ...>`.
    - Replace raw text `"X"` remove-drug button (`L123`) with an accessible Lucide `<Trash2>` icon button (`aria-label`).
  - [x] **`EditPatientModal.jsx`:**
    - Migrate from raw `fixed inset-0 z-50 backdrop-blur-sm shadow-2xl` (`L120-121`) to `<Modal>`, adopt `<Input>`/`<Select>`/`<Button>` with `isLoading` support during submission, close button via `<Modal>`, and explicit verb+noun CTA (`t('patient_details.edit_modal.save_changes', ...)`).
  - [x] **`PatientScanner.jsx`:**
    - Confirm via `grep` that it has zero callers anywhere in `frontend/src` (dead code carrying `z-[200]`, `backdrop-blur-md`, `shadow-2xl`, `rounded-3xl`, and 100% hardcoded Arabic). Either remove dead file safely (if zero references/tests) OR migrate it to `<Modal>` + full AR/EN i18n.
- **Local Verification:**
  - [x] Run Patient & Prescription Vitest suites + `npm run lint`.
  - [x] Confirm `design:guardrails` drops `EditPatientModal.jsx` & `PatientScanner.jsx` violations to `0`.

#### Task 5: Migrate 5 Inventory & Labs Legacy Modals + Remove All 9 Remaining Raw Emojis
- **Files to Update:**
  - `frontend/src/features/inventory/components/AddWarehouseModal.jsx`
  - `frontend/src/features/inventory/components/MaterialDetailsModal.jsx`
  - `frontend/src/features/inventory/components/SmartLearningModal.jsx`
  - `frontend/src/features/inventory/components/WarehouseDetailsModal.jsx`
  - `frontend/src/features/inventory/ReceiveStockModal.jsx`
  - `frontend/src/pages/GlobalLabOrdersModal.jsx`
  - `frontend/src/features/inventory/components/SmartMaterialRow.jsx`
  - `frontend/src/features/clinical-chart/components/QuickTreatmentSheet.jsx`
  - `frontend/src/features/clinical-chart/components/ProcedureStatusControl.jsx`
  - `frontend/src/locales/ar/translation.json` & `frontend/src/locales/en/translation.json`
- **Checklist:**
  - [x] Migrate `AddWarehouseModal.jsx`, `MaterialDetailsModal.jsx`, `SmartLearningModal.jsx`, `WarehouseDetailsModal.jsx`, and `GlobalLabOrdersModal.jsx` from raw `fixed inset-0` / `z-[60]` / `backdrop-blur-sm` / `shadow-2xl` to canonical `<Modal>`.
  - [x] **`GlobalLabOrdersModal.jsx`:** Fully localize every string (`labs.global_modal.*`), translate `order.status` badges (`pending`, `in_progress`, `completed`, `cancelled`), format dates via `i18n.language`, add `<label className="sr-only">` for search/status filter, add mobile card view fallback, and fix `tabular-nums` on cost & dates.
  - [x] **`ReceiveStockModal.jsx`:** Replace low-contrast `bg-secondary text-white` submit button (`L225`, `2.55:1`) with `<Button variant="primary" isLoading={mutation.isPending}>`.
  - [x] Replace all 9 raw UI emojis flagged by `design:guardrails`:
    - `SmartMaterialRow.jsx` (`L60, 62, 88, 95, 128, 161`): replace `⚠`, `💡`, `✨`, `✏` with Lucide `AlertTriangle`, `Lightbulb`, `Sparkles` (only if AI smart learning, else `Info`), `Pencil`.
    - `QuickTreatmentSheet.jsx` (`L516, 1176`) & `ProcedureStatusControl.jsx` (`L206`): replace `⚠` and `✍` with Lucide `AlertTriangle` and `PenLine`.
- **Local Verification:**
  - [x] Run Inventory, Labs, Clinical Chart & QuickTreatmentSheet Vitest suites.
  - [x] Run `npm run design:guardrails` — verify `arbitrary-z-index = 0`, `raw-ui-emoji = 0`, and `raw-fullscreen-overlay` / `content-backdrop-blur` reduced to at most `AuthProvider.jsx` / `ImpersonationBar.jsx` (or `0` if appropriate).

#### Task 6: Appointments, Calendar CSS, FollowUpDashboard & CommandPalette Fixes
- **Files to Update:**
  - `frontend/src/shared/ui/WeeklyCalendar.css`
  - `frontend/src/pages/Appointments.jsx`
  - `frontend/src/features/appointments/FollowUpDashboard.jsx`
  - `frontend/src/shared/ui/CommandPalette.jsx`
  - `frontend/src/locales/ar/translation.json` & `frontend/src/locales/en/translation.json`
- **Checklist:**
  - [x] **`WeeklyCalendar.css`:**
    - Add missing `.appt-status-postponed` and `.appt-status-no-show` styles (both light and `.dark` modes, matching `WeeklyCalendar.jsx:22` class generation so Postponed/No-Show appointments never look like active scheduled slots).
    - Upgrade `.fc .fc-button:hover` & `.fc .fc-button-active` background (`L39-48`) from `var(--primary)` (`#0ea5e9`, `2.77:1`) to `#0369a1` (`primary-700`, `5.93:1` contrast with white text).
  - [x] **`FollowUpDashboard.jsx`:**
    - Localize ALL hardcoded English strings (`"3d overdue"`, `"Today"`, `"Requested"`, `"Postponed"`, `"Tooth #"`, `"min duration"`, filter dropdown options, category buttons, pagination text) with AR/EN keys.
    - Convert the 6 clickable KPI filter `<div onClick>` tiles (`L231-328`) into keyboard-accessible `<button type="button">` elements.
    - Add responsive mobile card fallback (`md:hidden`) for the 7-column follow-up table so mobile users never hit horizontal cramming.
  - [x] **`Appointments.jsx`:**
    - Add Doctor & Duration fields to the Create Booking modal (achieving parity with Edit Booking modal).
    - Add a compact search/status/date filter bar above `AppointmentList` (`L865+`) so List view supports finding records directly.
    - Tuck secondary row/card buttons (`Postpone`, `Edit`, `Delete`) cleanly or ensure `>= 8px` gap (`gap-2`) and accessible `title`/`aria-label` tooltips on every icon button.
  - [x] **`CommandPalette.jsx`:**
    - Fix line `80`: selecting an appointment from `Ctrl+K` navigates to `/appointments?id=${appt.id}`, which `Appointments.jsx` interprets as a `patient_id` to open a new booking modal! Change to `/appointments?view=list&appointment=${appt.id}` (or open patient record `/patients/${appt.patient_id}` when `appt.patient_id` exists, or filter list cleanly in `Appointments.jsx`), and add `rtl:rotate-180` on `<ArrowRight>` (`L220`) + `aria-label` on close button (`L160`) + replace `text-slate-400` (`L156,178,213,240,270,274`) with `text-text-muted`.
- **Local Verification:**
  - [x] Run `vitest run` on `Appointments.test.jsx`, `NextVisitQueue.test.jsx`, and `FollowUpDashboard` tests + `npm run lint`.

---

### Wave 3 — Tables, Charts, Touch Ergonomics & Micro-Typography Cleanup

#### Task 7: Finance V2 Contrast, Table IA (NN/g), Sorting & Payroll Empty-State CTA
- **Files to Update:**
  - `frontend/src/features/finance/components/FinanceNav.jsx`
  - `frontend/src/features/finance/components/DataTable.jsx`
  - `frontend/src/features/finance/pages/OverviewPage.jsx`
  - `frontend/src/features/finance/pages/PatientAccountsPage.jsx`
  - `frontend/src/features/finance/pages/PayrollPage.jsx`
  - `frontend/src/features/finance/pages/ReportsPage.jsx`
  - `frontend/src/locales/ar/translation.json` & `frontend/src/locales/en/translation.json`
- **Checklist:**
  - [x] **`FinanceNav.jsx` & Finance `DataTable.jsx` & `OverviewPage.jsx`:**
    - Upgrade active navigation item (`FinanceNav.jsx:102`) and retry buttons (`DataTable.jsx:124`, `OverviewPage.jsx:57`) from `bg-primary text-white` (`2.77:1`) to `bg-primary-700 text-white` (`5.93:1`).
  - [x] **`PatientAccountsPage.jsx`:**
    - Move **Patient Name** (`patient_name` + phone) to Column 1 and `#file_number` to Column 2 (per NN/g Data Table guidelines: first column = scannable human-readable identifier).
    - Enable sorting (`sortable: true` wired cleanly through `DataTable` `onSort`) on `patient_name`, `total_invoiced`, `total_paid`, and `all_time_outstanding` (client-side sort on visible dataset or query-backed where supported) so staff can immediately sort by highest receivables.
    - Convert mobile account cards (`L199-203`) from `<div onClick>` to accessible `<button type="button">` or `<article>` with explicit open trigger, and upgrade row action buttons (`L172-191`) to `h-10 w-10` with `gap-2`.
  - [x] **`PayrollPage.jsx`:**
    - Enhance empty state (`L408`) when no staff exist: render an empty-state action button/link routing admins directly to `/users` (`t('finance.payroll.add_staff_cta', 'Add Staff Member')`), directly resolving QA Report item #22.
    - Fix status pill contrast (`L62,69,75` -> `-800` text on `-50` background) and enable column sorting (`base_salary`, `payable`, `remaining`).
  - [x] **`ReportsPage.jsx`:**
    - Replace hardcoded Arabic fallback object `METRIC_LABELS` (`L54-63`) with `t('finance.reports.metrics.<key>', fallback)` and localize both `ar` and `en` keys.
- **Local Verification:**
  - [x] Run all Finance Vitest suites (`vitest run src/features/finance src/tests/finance*`) + `npm run lint`.

#### Task 8: Progressive Disclosure (`DentixMenu`), Mobile Touch Ergonomics & AI Draft Controls
- **Files to Update:**
  - `frontend/src/features/patients/PatientTable.jsx`
  - `frontend/src/features/patients/PatientTabs/PatientBilling.jsx`
  - `frontend/src/features/patients/PatientTabs/PatientFiles.jsx`
  - `frontend/src/features/ai/AIChat.jsx`
  - `frontend/src/pages/UsersManager.jsx`
  - `frontend/src/features/settings/SettingsTabs/ServicesSettings.jsx`
  - `frontend/src/locales/ar/translation.json` & `frontend/src/locales/en/translation.json`
- **Checklist:**
  - [x] **`PatientTable.jsx`:**
    - Remove duplicate `#file_number` (displayed under name at `L38` AND again in column 2 at `L141` — keep clean single column or omit redundancy under name on desktop).
    - Keep `Open Patient` + `New Appointment` visible as primary row actions (`>= 44px` touch comfort on mobile), and tuck `Call`, `WhatsApp`, and destructive `Archive` safely inside `<DentixMenu>` (`...`) so `Archive` is never `4px` away from `Open`. Add `min-h-11` items to `DentixMenuItem` on touch viewports.
  - [x] **`PatientBilling.jsx`:**
    - Replace hand-rolled sub-tabs (`L162-190`) with `<TabGroup>` (`pill` variant — fixing `text-primary` contrast).
    - Keep `Add Payment` (`primary`) and `Print Invoice` (`secondary`) as visible top actions, and group `General Discount`, `Refund`, and `Transfer Credit` inside `<DentixMenu>` ("Account Adjustments") while preserving existing `data-testid`s (`btn-general-discount`, `btn-refund`, `btn-credit-transfer`) for test compatibility.
  - [x] **`PatientFiles.jsx`:**
    - Remove the permanent mobile dark overlay covering radiographs (`L175`: `opacity-100 bg-slate-900/50`) so radiographs stay crystal clear on tablets/phones; place action icons (`Preview`, `Link Context`, `Open`, `Delete`) in a clean footer toolbar inside the card (`min-h-10`) and localize all `aria-label` strings (`L191-222`).
  - [x] **`AIChat.jsx`:**
    - Upgrade Action Draft control buttons (`L2138-2211`: Review / Edit / Confirm / Cancel) from raw `px-2.5 py-1` (`~28px`) to comfortable `min-h-9 px-3 py-1.5` buttons (`primary-700`, `emerald-700`, `red-700` / clean borders).
    - Add request cancellation (`AbortController`) + a visible Cancel button and elapsed-time indicator whenever an AI request takes `> 10s` (NN/g Response Times rule).
    - Map known draft parameter keys (`patient_name`, `amount`, `tooth_number`, `procedure`, `date`, `time`, `notes`, etc.) to localized labels instead of displaying raw snake_case keys (`L2115`).
  - [x] **`UsersManager.jsx` & `ServicesSettings.jsx`:**
    - Add Skeleton loading rows (`L220`), an EmptyState CTA (`L233`) calling `handleOpenModal()`, and save button `isLoading` spinner in `UsersManager.jsx`.
    - Replace hand-rolled sub-tab switcher in `ServicesSettings.jsx` (`L20-40`) with `<TabGroup>` (`pill` variant).
- **Local Verification:**
  - [x] Run Patients, PatientDetails, PatientBilling, PatientFiles, AIChat, UsersManager, and Settings Vitest suites + `npm run lint`.

#### Task 9: Replace 4 PieCharts with Sorted Horizontal Bars + Sweep `text-slate-400`, `font-black` & `<12px` Micro-Text
- **Files to Update:**
  - `frontend/src/features/dashboard/DashboardCharts.jsx`
  - `frontend/src/features/finance/pages/ExpensesPage.jsx`
  - `frontend/src/features/admin/SuperAdmin/AdminCharts.jsx`
  - `frontend/src/features/admin/SuperAdmin/FinanceReports.jsx`
  - Top light-mode `text-slate-400` / `font-black` / `<12px` files (`TenantDetailPanel.jsx`, `SessionManager.jsx`, `TenantsManager.jsx`, `HealthAlerts.jsx`, `SupportInbox.jsx`, `ChartQuickActionLauncher.jsx`, `TreatmentHistory.jsx`, `PatientStatementDrawer.jsx`, `FollowUpDashboard.jsx`, `PlanComparisonModal.jsx`, `QuickTreatmentSheet.jsx`)
- **Checklist:**
  - [x] Replace the 4 `<PieChart>` components (`DashboardCharts.jsx:StatusChart`, `ExpensesPage.jsx`, `AdminCharts.jsx:PlanDistribution`, `FinanceReports.jsx`) with sorted descending horizontal `<BarChart layout="vertical">` visualizations (per NN/g Dashboards guideline: length beats angles/area for quantitative comparison), using flat semantic palette fills, `tabular-nums`, and accessible `#64748b` `12px` axis labels.
  - [x] Fix `#94a3b8` (`2.56:1`) and `11px` chart axis ticks in `AdminCharts.jsx` (`L76, 83, 123, 129`) -> `#64748b`, `fontSize: 12`.
  - [x] Eliminate all remaining unprefixed light-mode `text-slate-400` / `text-gray-400` (`58` occurrences across `24` files) by replacing with `text-text-muted` (`#64748b`, `4.76:1`).
  - [x] Downgrade remaining `font-black` (`20` occurrences across `9` files, mostly `HealthAlerts`, `FinanceReports`, `SupportInbox`, `WorkflowTemplateEditor`) to `font-bold` (`700`) for calm clinical hierarchy.
  - [x] Sweep `text-[10px]` / `text-[11px]` micro-fonts in tables, drawers, badges, and buttons (`TreatmentHistory`, `PatientStatementDrawer`, `FollowUpDashboard`, `PlanComparisonModal`, `QuickTreatmentLabSection`, `TenantDetailPanel`) up to `text-xs` (`12px`), preserving sub-12px sizing ONLY inside constrained SVG dental tooth diagrams (`DentalChartSVG.jsx`, `v3/components/SidePanel.jsx`) where anatomically required.
- **Local Verification:**
  - [x] Run `Dashboard`, `Finance`, `SuperAdmin`, `ClinicalChart`, and `CareSession` Vitest suites.
  - [x] Re-run quantitative Python scan to confirm: `PieChart = 0`, `light-mode text-slate-400 = 0`, `font-black = 0` (or `<= 2` inside SVG), `Badge/Button size='xs' undefined = 0`.

---

### Wave 4 — Guardrails Enforcement, Full Local Verification & Single Consolidated PR

#### Task 10: Expand Guardrails, Run Full Local Verification Matrix & Open One PR to `staging`
- **Files to Update:**
  - `frontend/scripts/check-design-system-guardrails.mjs`
  - `frontend/src/tests/designSystemGuardrails.test.js`
  - `frontend/e2e/ui-regression.spec.ts-snapshots/*` (ONLY if intentional visual polish changes baseline pixels and visual review confirms improvement)
  - `docs/product/CURRENT_STATE.md` (append concise completion bullet per repo convention)
- **Checklist:**
  - [x] Expand `frontend/scripts/check-design-system-guardrails.mjs` (both `rules` inventory and `--diff-base` PR gate) with:
    - `low-contrast-primary-button`: flags `\bbg-primary\b` paired with `\btext-white\b` on the same element (`2.77:1` WCAG failure; must use `bg-primary-700`).
    - `light-mode-slate-400`: flags unprefixed `\btext-(?:slate|gray)-400\b` outside `dark:` (`2.56:1` failure; must use `text-text-muted`).
    - `micro-font-size`: flags `\btext-\[(?:8|9|10)px\]` outside `features/dental/` SVG components (Apple HIG `< 12px` floor).
  - [x] Update `frontend/src/tests/designSystemGuardrails.test.js` to cover the new rules and verify `npm run design:guardrails -- --diff-base=origin/staging` passes with `0` new violations.
  - [x] Run the **Complete Local Verification Gate** (fix any issue before committing/pushing):
    1. `cd /home/ubuntu/dentix/frontend && npm run lint` (`0` errors, `0` warnings)
    2. `cd /home/ubuntu/dentix/frontend && npm run test -- --maxWorkers=3` (`214/214` files, `1611/1611` Vitest pass)
    3. `cd /home/ubuntu/dentix/frontend && npm run build` (full web + marketing + PWA build exit `0`; PWA report `133` entries / `3.40 MiB`)
    4. `cd /home/ubuntu/dentix/frontend && npm run design:guardrails` and `node scripts/check-design-system-guardrails.mjs --diff-base=origin/staging` (`0` newly added violations)
    5. Run i18n JSON parity check confirming `ar/translation.json` and `en/translation.json` have identical key sets (`4039/4039`, `0` missing keys) + `src/i18n.resources.test.js` (`8/8` pass)
    6. Verified local Playwright server state (`Backend DOWN`, `Frontend DOWN` -> Playwright E2E/visual snapshots deferred to GitHub CI E2E job cleanly without touching snapshots blindly)
    7. Checked `which flutter dart` (Flutter/Dart CLI absent locally -> `mobile.yml` CI runs `dart format` / `flutter analyze` / `flutter test`)
  - [x] Update `docs/product/UI_CLINICAL_SOUL_AND_AUDIT_POLISH_PLAN.md` status to `COMPLETED` (`10 / 10`), populate the Master Progress Tracker and Verification Log, and add the single summary bullet in `docs/product/CURRENT_STATE.md`.
  - [x] Push `feat/ui-clinical-soul-and-audit-polish` to `origin` (`git push -u origin feat/ui-clinical-soul-and-audit-polish`) and open **ONE consolidated Pull Request** targeting `staging` (`gh pr create --base staging ...`) containing the full summary, before/after metrics, and local verification results so GitHub CI executes once cleanly.

---

## Task Verification Log

| Date | Task | Files Touched | Commands Run | Result |
|---|---|---|---|---|
| 2026-12-14 | Task 1 | `index.css`, `tailwind.config.js`, `DESIGN.md`, `app_colors.dart`, `app_theme.dart`, plan doc | `python3` WCAG check; `npm run lint`; `npm run build`; `vitest run src/tests/designSystemGuardrails.test.js`; `which flutter dart`; `check-design-system-guardrails.mjs --diff-base=origin/staging` | WCAG `#0369a1`=5.93:1, `#0f766e`=5.47:1; `lint` exit 0 (0 warn); `build` exit 0; `designSystemGuardrails` 6/6 pass (exit 0); Flutter CLI absent locally; diff guardrails 0 new (exit 0) |
| 2026-12-14 | Task 2 | `Badge.jsx`, `Button.jsx`, `Card.jsx`, `StatCard.jsx`, `EmptyState.jsx`, `Input.jsx`, `Select.jsx`, `IconButton.jsx`, `TabGroup.jsx`, `DentixMenu.jsx`, `en/ar` `translation.json`, `Badge/Button/StatCard.test.jsx`, plan doc | `vitest run src/shared/ui src/tests/Appointments.test.jsx src/tests/NextVisitQueue.test.jsx src/features/templates src/features/admin/SuperAdmin/SuperAdminAccessibilityResponsive.test.jsx`; `npm run lint`; `check-design-system-guardrails.mjs --diff-base=origin/staging` | 16 files / 84 tests pass (exit 0); `lint` exit 0 (0 warn); diff guardrails 0 new (exit 0) |
| 2026-12-14 | Task 3 | `Layout.jsx`, `Dashboard.jsx`, `PatientInfoCard.jsx`, `PatientTimeline.jsx`, `AuthLayout.jsx`, `en/ar` `translation.json`, plan doc | `vitest run src/features/dashboard/DashboardDataStates.test.jsx src/features/onboarding/components/OnboardingChecklistWidget.test.jsx src/tests/PatientInfoCard.test.jsx src/features/patients/PatientTabs/PatientTimeline.test.jsx src/tests/layoutAIAssistantVisibility.test.jsx src/tests/Login.test.jsx`; `npm run lint`; `check-design-system-guardrails.mjs --diff-base=origin/staging` | 6 files / 52 tests pass (exit 0); `lint` exit 0 (0 warn); diff guardrails 0 new (exit 0) |
| 2026-12-14 | Task 4 | `PrescriptionModal.jsx`, `EditPatientModal.jsx`, deleted `PatientScanner.jsx`, `EditPatientModal.test.jsx`, `qaReportRegressions.test.jsx`, `en/ar` `translation.json`, plan doc | `git grep PatientScanner`; `vitest run src/tests/EditPatientModal.test.jsx src/tests/qaReportRegressions.test.jsx src/tests/PatientInfoCard.test.jsx`; `npm run lint`; `npm run design:guardrails`; `check-design-system-guardrails.mjs --diff-base=origin/staging` | 0 callers for `PatientScanner`; 3 files / 22 tests pass (exit 0); `lint` exit 0 (0 warn); legacy guardrails 31->25 (0 in EditPatientModal/PatientScanner); diff guardrails 0 new (exit 0) |
| 2026-12-14 | Task 5 | `AddWarehouseModal.jsx`, `MaterialDetailsModal.jsx`, `SmartLearningModal.jsx`, `WarehouseDetailsModal.jsx`, `ReceiveStockModal.jsx`, `GlobalLabOrdersModal.jsx`, `SmartMaterialRow.jsx`, `QuickTreatmentSheet.jsx`, `ProcedureStatusControl.jsx`, `en/ar` `translation.json`, plan doc | `vitest run src/features/inventory src/tests/ProcedureStatusControl.test.jsx src/tests/LabStatusMappingAndBadges.test.jsx src/tests/LabHandoffSheet.test.jsx src/features/clinical-chart/tests`; `npm run lint`; `npm run design:guardrails`; `check-design-system-guardrails.mjs --diff-base=origin/staging` | 33 files / 360 tests pass (exit 0); `lint` exit 0 (0 warn); legacy guardrails 25->4 (`arbitrary-z-index=0`, `raw-ui-emoji=0`, `raw-fullscreen-overlay=1`, `content-backdrop-blur=1`); diff guardrails 0 new (exit 0) |
| 2026-12-14 | Task 6 | `WeeklyCalendar.css`, `WeeklyCalendar.jsx`, `CommandPalette.jsx`, `FollowUpDashboard.jsx`, `Appointments.jsx`, `en/ar` `translation.json`, plan doc | `vitest run src/tests/Appointments.test.jsx src/tests/NextVisitQueue.test.jsx src/features/appointments/FollowUpDashboard.test.jsx src/tests/FollowUpManagement.test.jsx src/tests/qaReportRegressions.test.jsx`; `npm run lint`; `check-design-system-guardrails.mjs --diff-base=origin/staging` | 5 files / 43 tests pass (exit 0); `lint` exit 0 (0 warn); diff guardrails 0 new (exit 0) |
| 2026-12-14 | Task 7 | `FinanceNav.jsx`, `DataTable.jsx`, `OverviewPage.jsx`, `PatientAccountsPage.jsx`, `PayrollPage.jsx`, `ReportsPage.jsx`, `en/ar` `translation.json`, plan doc | `vitest run src/features/finance src/tests/finance_*.test.*`; `npm run lint`; `check-design-system-guardrails.mjs --diff-base=origin/staging`; `python3` i18n key parity | 15 files / 89 tests pass (exit 0); `lint` exit 0 (0 warn); diff guardrails 0 new (exit 0); i18n parity 3995/3995 diff=0 |
| 2026-12-14 | Task 8 | `TabGroup.jsx`, `PatientTable.jsx`, `Patients.archive.test.jsx`, `e2e/{test_patients,critical-path}.spec.ts`, `PatientBilling.jsx`, `PatientBilling.test.jsx`, `PatientFiles.jsx`, `AIChat.jsx`, `api/ai.js`, `UsersManager.jsx`, `ServicesSettings.jsx`, `en/ar` `translation.json`, plan doc | `vitest run src/pages/Patients.archive.test.jsx src/features/patients/ src/tests/ClinicalAttachmentViewers.test.jsx src/features/ai/ src/pages/UsersManager.test.jsx src/features/settings/ src/shared/ui/TabGroup.test.jsx src/pages/PatientDetails.workspace.test.jsx`; `npm run lint`; `check-design-system-guardrails.mjs --diff-base=origin/staging`; `python3` i18n parity | 29 files / 208 tests pass (exit 0); `lint` exit 0 (0 warn); diff guardrails 0 new (exit 0); i18n parity 4037/4037 diff=0 |
| 2026-12-14 | Task 9 | `DashboardCharts.jsx`, `DashboardCharts.test.jsx`, `AdminCharts.jsx`, `FinanceReports.jsx`, `FinanceReportsForecast.test.jsx`, `FinanceRuntime.test.jsx`, `ExpensesPage.jsx`, `DateTimePicker.jsx` + 46 swept components, plan doc | `python3` quantitative scan; `vitest run --maxWorkers=3` (110 files across Dashboard, Finance, SuperAdmin, ClinicalChart, CareSessions, Patients, Inventory, Shared UI); `npm run lint`; `check-design-system-guardrails.mjs --diff-base=origin/staging` | 110 files / 764 tests pass (exit 0); `lint` exit 0 (0 warn); diff guardrails 0 new (exit 0); feature `PieChart`=0, light `slate/gray-400`=0, non-SVG `font-black`=0 (2 in SVG), non-SVG `<11px`=0 |
| 2026-12-14 | Task 10 | `check-design-system-guardrails.mjs`, `designSystemGuardrails.test.js`, `en/ar` `translation.json` (`inventory.units.unit`, `inventory.warehouses.title`), `CURRENT_STATE.md`, plan doc | `npm run lint`; `npm run test -- --maxWorkers=3` (full suite); `npm run build` + `pwa-artifact-report.mjs`; `npm run design:guardrails`; `check-design-system-guardrails.mjs --diff-base=origin/staging`; `python3` i18n parity; `which flutter dart`; `curl` `:8000`/`:5173`; `git diff --stat origin/staging -- backend/` | `lint` exit 0 (0 warn); full Vitest 214/214 files / 1611/1611 passed (exit 0); `build` + `verify-marketing` + PWA (133 entries, 3.40 MiB) exit 0; legacy guardrails 36 (`slate-400=0`, `micro-font=0`, `emoji=0`), diff guardrails 0 new across all 12 rules; i18n 4039/4039 diff=0; backend diff empty; Playwright & Flutter deferred to CI |
