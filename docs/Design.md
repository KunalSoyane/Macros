# Design — Macros dashboard

> Mode: Design-stage. No existing design system; tokens below are proposed. Local-only (127.0.0.1), desktop first, dark theme.

## Contents
- Personality
- Colour tokens
- Typography
- Spacing, radius, elevation
- Layout and navigation
- Pages
- Components
- Accessibility and responsive
- Motion

## Personality
A calm trading console: dense, readable, honest about uncertainty and cost. Shows what the bot selected, why, and what it rejected.

## Colour tokens (dark)
| Role | Hex | Notes |
|---|---|---|
| background | #0E1116 | page |
| surface | #161B22 | cards, tables |
| surface-2 | #1F2630 | hover, inputs |
| border | #2D3643 | 1 px lines |
| text | #E6EDF3 | contrast 14:1 on background |
| text-muted | #9AA7B5 | contrast 7:1 on background |
| primary | #4C9AFF | links, active nav |
| success (profit/long) | #3FB950 | never colour alone: add ▲ and sign |
| error (loss/short/kill) | #F85149 | add ▼ and sign |
| warning (freeze/caution) | #D29922 | |
| info | #58A6FF | |
Light theme optional later (same roles).

## Typography
System UI stack for text; monospace stack for numbers and logs. Scale 12/14/16/20/28 px; weights 400/600; line height 1.5 text, 1.3 tables. Numbers use tabular figures and 2 decimals for ₹.

## Spacing, radius, elevation
4 px base grid (4/8/12/16/24/32). Radius 6 px (cards), 4 px (inputs). Elevation by border and surface shade only; no heavy shadows.

## Layout and navigation
Top bar: Macros name, environment badge (**PAPER** amber/**LIVE** red), market status (NSE open/closed, crypto), kill-switch state, a **page dropdown**. Content area max 1440 px.

Dropdown entries (like Kronos): Live status · Today's plan · Positions · PnL tracker · Trade history · AI analytics · Risk matrix · Health check · Broker audit · Strategies & backtests · Learning changes · Controls · **Logs** (separate tab; logs never rendered elsewhere).

## Pages
- **Live status:** equity, daily PnL vs ₹100 limit bar, floor ₹800 bar, regime, chosen sector, next cycle countdown, last 5 actions.
- **Today's plan:** funnel sector → scanned symbols → 5 proposals → 2 selected; rejected rows show reason chips (`edge_below_cost`, `risk_cap`, `stale_data`, …); devil's-advocate notes; LLM sources.
- **Positions / Trade history:** table with side, entry, SL, TP, risk %, strategy, fees, net PnL; filters.
- **AI analytics:** prediction accuracy per agent, calibration chart.
- **Learning changes:** parameter, before→after, bound, reason, rollback button state (rollback is automatic; manual revert needs step-up).
- **Controls:** Pause, Resume, Panic square-off, Kill reset — each with password re-entry modal.

## Components
Buttons: primary (blue), danger (red, confirm modal), ghost. Cards with title + status chip. Tables sticky header, zebra off, row hover. Forms: labels above inputs, inline errors. Toasts for command results. Charts: bundled local library, ≥3:1 line contrast, tooltips.

## Accessibility and responsive
WCAG AA contrast; visible focus ring (2 px primary); touch targets ≥ 40 px; keyboard reachable dropdown; colour never the only signal. Breakpoints 640/1024/1440; phone layout not a goal (access is localhost + Discord).

## Motion
150 ms fades; no animation on price numbers except a subtle flash (disabled with `prefers-reduced-motion`).
