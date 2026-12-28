---
name: issue-triage
mode: operate
colors:
  bg-canvas: { light: "#f5f5f6", dark: "#141414" }
  bg-surface: { light: "#ffffff", dark: "#1a1a1a" }
  bg-recessed: { light: "#f1f1f3", dark: "#181818" }
  bg-control: { light: "rgba(20,20,20,0.06)", dark: "rgba(255,255,255,0.07)" }
  border-hairline: { light: "rgba(20,20,20,0.075)", dark: "rgba(255,255,255,0.065)" }
  border-strong: { light: "rgba(20,20,20,0.13)", dark: "rgba(255,255,255,0.11)" }
  text-primary: { light: "#1c1c1e", dark: "#f2f2f2" }
  text-secondary: { light: "#5f5f64", dark: "#a3a3a7" }
  text-faint: { light: "#6c6c71", dark: "#8c8c91" }
  action-primary: { light: "#1a1a1a", dark: "#f0f0f0" }
  action-primary-ink: { light: "#ffffff", dark: "#141414" }
  accent: { light: "#0066cc", dark: "#2f8fff" }
  ok: { light: "#16743d", dark: "#4cc38a" }
  warn: { light: "#a05407", dark: "#e8a13d" }
  danger: { light: "#c22c24", dark: "#ff6b63" }
  violet: { light: "#6b4fc4", dark: "#b392f0" }
typography:
  body: "-apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif"
  mono: "ui-monospace, 'SF Mono', Menlo, monospace"
  weights: [400, 500, 600]
  scale: "title 22/600, section 15/600, body 14/400, row title 14/500, meta 12/400-500"
spacing: [4, 8, 10, 12, 14, 16, 20, 24, 32]
radii:
  control: "8px"
  card: "14px"
  modal: "16px"
  chip: "6px"
icons: "inline Lucide-style SVG, 1.6px stroke, 14/16px, currentColor"
---

# Design System: issue-triage (Agent Loop)

## North Star
A calm monitoring workbench: neutral chrome and dense scannable rows, with color only where a real state lives (merged, failed, blocked, CI, review verdict, retry).

## Chrome vs Moments
- **Chrome (95%)**: one neutral ramp per theme (light canvas `#f5f5f6`, surface `#ffffff`; dark canvas `#141414`, surface `#1a1a1a`), borders 6.5-13% opacity, zero shadows, primary action solid neutral (light black, dark light).
- **Moment signature**: status dots and quiet tinted state chips on real loop states (merged, blocked, auto-retry, CI green, review verdict, external review safe or risk); model chain order is the second signature.

## Token Intent (when to use / never)
- `action-primary`: every primary page action (Save changes). At most one visible solid button per view. Secondary and ghost actions stay quiet.
- `accent`: focus ring, active nav mark, selected filter, links on hover. Never as a background wash on cards or rows, never a filled primary button.
- `ok` / `warn` / `danger` / `violet`: real state only, as a 7 px dot, plain text or a quiet tinted chip. Never decorative badges on repo metadata.
- `mono`: model identifiers, branch names, CLI commands. Never on labels or headings.

## Controls & Components
- Buttons: 32 px (44 px touch), radius 8, weight 500; icon buttons 32 px (44 touch) with aria-label and title.
- Pickers: one theme-matched popover (`.pick`) replacing every native select; grouped options for model providers, arrows/Enter/Escape, aria listbox, 44 px options on touch. Checkboxes keep native input but are themed and 16 px.
- Rows: flat rows inside one surface panel separated by hairlines; no nested cards, no colored left stripes. Repo metadata is muted text, not colored pills.
- Chips: radius 6, neutral; state chips use quiet tint (10-14% alpha) with state text color.

## References Measured (2026-12-28)
- `agentdesk/DESIGN.md`: neutral canvas/surface pairs, border opacities, neutral action, picker and touch rules reused as the house standard.
- `openbot-hub/openbot` `packages/brand/src/tokens.css`: canvas `#141414` / `#1a1a1a`, action `#f0f0f0` ink `#141414`, hairline borders around 4-7 %.

## Non-negotiable Don'ts
- Zero raw color or font-family outside the token blocks (`:root`, dark theme blocks).
- Zero Unicode glyph or emoji as a UI icon; zero native `<select>` or visible file input.
- Zero uppercase + tracked eyebrows, zero weight 800/900, zero em-dash in UI copy, no "A · B · C" chains.
- Zero card-in-card, zero colored left stripe, zero shadow in dark mode.
- Muted and faint text calibrated to at least 4.5:1 on canvas and surface in both themes; nothing below 12 px.
