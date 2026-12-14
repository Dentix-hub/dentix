---
name: DENTIX Clinical Workspace Design System
version: "2.0.0"
status: "CANONICAL"
description: "Calm, high-trust, opaque clinical workspace design system aligned with DENTIX_UI_PRINCIPLES.md and UI_TOKEN_CONTRACT.md."
references:
  - "../DENTIX_UI_PRINCIPLES.md"
  - "../docs/product/UI_TOKEN_CONTRACT.md"
  - "./src/index.css"
  - "./tailwind.config.js"
  - "./scripts/check-design-system-guardrails.mjs"

colors:
  brand:
    primary: "#0ea5e9" # Sky 500 (--primary)
    primaryHover: "#0284c7" # Sky 600 (--primary-hover light) / #38bdf8 dark
    primarySolid: "#0369a1" # Sky 700 (--primary-solid; WCAG AA 5.93:1 with white)
    primaryText: "#0369a1" # Sky 700 light / #38bdf8 dark (--primary-text)
    secondary: "#14b8a6" # Teal 500
    secondaryDark: "#0f766e" # Teal 700 (WCAG AA 5.47:1 with white)
    accent: "#f59e0b" # Amber 500
  status:
    success: "#10b981"
    warning: "#f59e0b"
    danger: "#ef4444"
    info: "#3b82f6"
  light:
    background: "#f1f5f9"
    surface: "#ffffff"
    surfaceElevated: "#ffffff"
    surfaceSubtle: "#f8fafc"
    surfaceHover: "rgba(241, 245, 249, 0.8)"
    textPrimary: "#0f172a"
    textSecondary: "#475569"
    textMuted: "#64748b"
    border: "#e2e8f0"
    borderStrong: "#cbd5e1"
    input: "#ffffff"
    selected: "#e0f2fe"
    focus: "#0ea5e9"
    backdrop: "rgba(15, 23, 42, 0.50)"
  dark:
    background: "#0b1121"
    surface: "#0f172a"
    surfaceElevated: "#0f172a"
    surfaceSubtle: "#111827"
    surfaceHover: "rgba(30, 41, 59, 0.8)"
    textPrimary: "#f8fafc"
    textSecondary: "#94a3b8"
    textMuted: "#94a3b8"
    border: "#1e293b"
    borderStrong: "#334155"
    input: "#020617"
    selected: "#0c4a6e"
    focus: "#38bdf8"
    primaryText: "#38bdf8"
    backdrop: "rgba(2, 6, 23, 0.72)"

typography:
  fontFamily: "Inter, Cairo, sans-serif"
  roles:
    type-page: "1.75rem / 2.25rem / 700"
    type-section: "1.25rem / 1.75rem / 700"
    type-subsection: "1rem / 1.5rem / 600"
    type-body: "0.9375rem / 1.5rem / 400"
    type-label: "0.875rem / 1.25rem / 600"
    type-caption: "0.75rem / 1rem / 500"
    type-numeric: "1.5rem / 2rem / 700 + tabular-nums"
    type-table: "0.875rem / 1.25rem / 500"

radius:
  rounded-control: "0.625rem" # --radius-control (buttons, inputs, compact controls)
  rounded-card: "0.875rem" # --radius-card (cards and section panels)
  rounded-overlay: "1rem" # --radius-overlay (dialogs, drawers, popovers)
  rounded-pill: "9999px" # --radius-pill (tags and status pills only)

shadows:
  shadow-none: "none"
  shadow-low: "var(--shadow-low)"
  shadow-medium: "var(--shadow-medium)"
  shadow-high: "var(--shadow-high)"

motion:
  fast: "120ms" # --motion-fast (hover/focus/compact state)
  standard: "180ms" # --motion-standard (menus/disclosures/popovers)
  emphasized: "240ms" # --motion-emphasized (drawers/dialogs)

zIndex:
  z-base: 0
  z-sticky: 10
  z-header: 20
  z-dropdown: 40
  z-popover: 50
  z-drawer: 60
  z-modal: 70
  z-toast: 80
  z-system: 90
---

## Overview

**Dentix Clinical Workspace (Design System V2)** is a calm, opaque, high-trust medical workspace for dental clinic operations, clinical workflows, finance, administration, and mobile companion apps.

Its governing rule is **content before decoration**: clinical, operational, and financial data must remain fast to scan in both Arabic (RTL) and English (LTR), across Light and Dark modes.

## Core Design Principles & Anti-AI-Slop Rules

1. **Opaque content surfaces & tactile canvas separation:** Use cool clinical slate `--background` (`#f1f5f9` light / `#0b1121` dark) beneath opaque `--surface` (`#ffffff` light / `#0f172a` dark) cards with `1px` `border-border` and subtle `--shadow-low` (`0 1px 2px rgba(15, 23, 42, 0.05), 0 1px 3px rgba(15, 23, 42, 0.03)`). Do not style cards, tables, forms, or banners with decorative glassmorphism or translucency.
2. **Restrained blur — overlay backdrops only:** `backdrop-blur-*` is restricted to modal/command-palette overlay backdrops owned by `frontend/src/shared/ui/`. Feature components and content panels must remain crisp and opaque.
3. **No decorative gradients or glowing shadows:** Do not add `bg-gradient-to-*`, blur halos (`blur-[80px]` / `blur-3xl`), chart `<linearGradient>` fills, or colored glow shadows (`shadow-primary/25`, `shadow-red-500/20`). Rely on hairline `1px` borders (`border-border`) and canonical elevation (`shadow-none`, `shadow-low`, `shadow-medium`, `shadow-high`), reserving `shadow-medium`/`shadow-high` strictly for floating overlays and elevated auth cards.
4. **WCAG AA color discipline & Semantic Icon Wells:**
   - All solid primary buttons, active tabs/pills, and interactive light-mode text must use `primary-700` (`#0369a1`, `5.93:1` with white; `dark:text-primary-400` `#38bdf8`) or `secondary-700` (`#0f766e`, `5.47:1` with white) rather than raw `bg-primary text-white` (`2.77:1`).
   - Use soft `36–40px` `rounded-control` Semantic Icon Wells strictly by meaning (never arbitrary multi-color decoration, and never green for debt/expenses/lab costs):
     - Primary / Schedule / Clinical Action: `bg-primary-50 border border-primary-200/70 text-primary-700 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-300`
     - Collected Cash / Completed / Success: `bg-emerald-50 border border-emerald-200/70 text-emerald-700 dark:bg-emerald-950/50 dark:border-emerald-800/60 dark:text-emerald-300`
     - Outstanding / Pending / Warning: `bg-amber-50 border border-amber-200/70 text-amber-800 dark:bg-amber-950/50 dark:border-amber-800/60 dark:text-amber-300`
     - Labs / Clinical Neutral Accent: `bg-teal-50 border border-teal-200/70 text-teal-700 dark:bg-teal-950/50 dark:border-teal-800/60 dark:text-teal-300`
     - Overdue / Error / Danger: `bg-red-50 border border-red-200/70 text-red-700 dark:bg-red-950/50 dark:border-red-800/60 dark:text-red-300`
5. **Typography & quantitative alignment:**
   - Use `Cairo` / `Inter` via configured semantic roles (`text-type-page` through `text-type-table`). Arabic UI uses `html[lang="ar"] body { line-height: 1.62; }` (`+7%` script legibility uplift). Reserve bold (`700`) / semibold (`600`) for clear hierarchy rather than heavy `font-black` (`900`) on metadata, and floor UI text at `12px` (`text-xs`) outside constrained anatomical SVG diagrams.
   - Always apply `text-type-numeric` (`font-variant-numeric: tabular-nums`) on currency amounts, KPI counters, timestamps, IP addresses, codes, and ledger/table numeric columns.
   - Avoid `uppercase` / `tracking-widest` on Arabic labels or bilingual column headers.
6. **Canonical radii & overlay z-index stack:**
   - Replace arbitrary values (`rounded-[2.5rem]`, `z-[60]`, `shadow-[...]`) with canonical tokens (`rounded-control`, `rounded-card`, `rounded-overlay`, `rounded-pill`) and layer tokens (`z-sticky`, `z-header`, `z-dropdown`, `z-popover`, `z-drawer`, `z-modal`, `z-toast`).
   - Use shared overlay primitives (`<Modal>`, `<DentixDialog>`, `<ConfirmDialog>`, `<CommandPalette>`, `<DateTimePicker>`, `toast`) rather than calling `createPortal` or writing `fixed inset-0` overlays inside feature directories.
7. **Lucide / SVG icons instead of raw UI emojis:** Never place raw emoji glyphs inside alerts, buttons, tabs, empty states, or table headers; use `lucide-react` or purpose-built Dentix SVG marks.
8. **Calm functional motion:** Stick to `--motion-fast` (`120ms`), `--motion-standard` (`180ms`), and `--motion-emphasized` (`240ms`), and honor `prefers-reduced-motion: reduce`. Avoid decorative `scale-*`, `animate-bounce`, or `animate-pulse` on static chrome/buttons.
9. **RTL & Light/Dark parity:** Use logical properties (`ms-*`, `me-*`, `ps-*`, `pe-*`, `start-*`, `end-*`, `text-start`, `text-end`) and mirrored directional icons (`chevronLeft`/`chevronRight`) across Web and `dentix_mobile` (`EdgeInsetsDirectional`, `AlignmentDirectional`, `AppColors.*Dark`).

## Automated Guardrails Enforcement

Run from `frontend/`:

- `npm run design:guardrails` (`node scripts/check-design-system-guardrails.mjs`) — full repository report-only inventory covering canonical token rules and Anti-AI-Slop rules (`decorative-gradient`, `content-backdrop-blur`, `raw-ui-emoji`).
- `node scripts/check-design-system-guardrails.mjs --diff-base=origin/staging` — CI diff gate that fails if newly added JS/JSX/TS/TSX lines introduce violations.
