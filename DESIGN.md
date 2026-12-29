---
name: issue-triage
mode: operate
colors:
  bg-rail: { light: "#f5f5f5", dark: "#050505" }
  bg-canvas: { light: "#fcfcfc", dark: "#09090b" }
  bg-surface: { light: "#f1f1f2", dark: "#121215" }
  bg-recessed: { light: "#f2f2f4", dark: "#0e0e11" }
  bg-control: { light: "rgba(9,9,11,0.06)", dark: "#1b1b1f" }
  border-hairline: { light: "rgba(9,9,11,0.08)", dark: "rgba(255,255,255,0.08)" }
  border-strong: { light: "rgba(9,9,11,0.15)", dark: "rgba(255,255,255,0.15)" }
  text-primary: { light: "#09090b", dark: "#fafafa" }
  text-secondary: { light: "#52525b", dark: "#a1a1aa" }
  text-dim: { light: "#63636e", dark: "#82828c" }
  action-primary: { light: "#09090b", dark: "#fafafa" }
  action-primary-ink: { light: "#fafafa", dark: "#09090b" }
  ok: { light: "#15803d", dark: "#22c55e" }
  warn: { light: "#b45309", dark: "#f59e0b" }
  danger: { light: "#dc2626", dark: "#ef4444" }
typography:
  body: "'Geist', -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif"
  mono: "'Geist Mono', ui-monospace, 'SF Mono', SFMono-Regular, Menlo, Consolas, monospace"
  weights: [400, 500, 600]
  scale: "title 22/600, section 14/600, body 14/400, row title 14/500, meta 12/400-500"
spacing: [4, 8, 10, 12, 14, 16, 20, 24, 32]
radii:
  control: "8px"
  surface: "12px"
  modal: "14px"
  chip: "6px"
icons: "inline Lucide-style SVG, 1.6px stroke, 14/16px, currentColor"
---

# Design System: issue-triage (Agent Loop)

## North Star
A calm monitoring workbench: neutral chrome and dense scannable rows on an Open Canvas, with color only where a real state lives (merged, failed, blocked, CI, review verdict, retry).

## Chrome vs Moments
- **Chrome (95%)**: Harness Design System v2.1 ("Monochrome Precision", Grok Bot style) — light rail `#f5f5f5`, canvas `#fcfcfc`, surface `#f1f1f2`; dark rail `#050505`, canvas `#09090b`, surface `#121215`, borders 8-15% opacity, zero dark-mode shadows, zero decorative blue, primary action solid neutral (`#fafafa` / `#09090b` dark, `#09090b` / `#fafafa` light).
- **Open Canvas**: flat list sections (`.panel`) sit directly on `--bg` separated by hairlines; `--surface` is kept for controls, summary strip, and popovers.
- **Moment signature**: status dots and quiet tinted state chips on real loop states (merged, blocked, auto-retry, CI green, review verdict, external review safe or risk); model chain order is the second signature.

## Token Intent (when to use / never)
- `action-primary`: every primary page action (Save changes). At most one visible solid button per view. Secondary and ghost actions stay quiet.
- `ok` / `warn` / `danger`: real state only, as a 7 px dot, plain text or a quiet tinted chip. Never decorative badges on repo metadata.
- `mono`: `Geist Mono` (`tabular-nums`) for counts, step indices, model identifiers, branch names, CLI commands. Never on labels or headings.

## Controls & Components
- Buttons: 32 px (44 px touch), radius 8, weight 500; icon buttons 32 px (44 touch) with aria-label and title.
- Pickers: one theme-matched popover (`.pick`) replacing every native select; grouped options for model providers, arrows/Enter/Escape, aria listbox, 44 px options on touch. Checkboxes keep native input but are themed and 16 px.
- Rows: flat rows on Open Canvas separated by hairlines; no nested cards, no colored left stripes. Repo metadata is muted text, not colored pills.
- Chips: radius 6, neutral; state chips use quiet tint (10-13% alpha) with state text color.

## References Measured (2026-12-29)
- `saddlery/template/ui/tokens.css`: Harness Design System v2.1 ("Monochrome Precision", Grok Bot style) canonical tokens and Geist / Geist Mono fonts.
- `agentdesk/DESIGN.md`: neutral canvas/surface pairs, border opacities, neutral action, picker and touch rules.

## Non-negotiable Don'ts
- Zero raw color or font-family outside the token blocks (`:root`, dark theme blocks); zero decorative blue.
- Zero Unicode glyph or emoji as a UI icon; zero native `<select>` or visible file input.
- Zero uppercase + tracked eyebrows, zero weight 800/900, zero em-dash in UI copy, no "A · B · C" chains.
- Zero card-in-card, zero colored left stripe, zero shadow in dark mode.
- Muted and dim text calibrated to at least 4.5:1 on canvas and surface in both themes; nothing below 12 px.
