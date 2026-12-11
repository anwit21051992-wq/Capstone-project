---
name: "Groww Loop Design System"
description: "Calm, auditable, Linear- and Stripe-inspired light-mode design system for the Groww Support & Product Intelligence Loop internal tool."
---

## Overview

Groww Loop is a compliance-sensitive internal workspace where fintech support agents, product managers, and admins review AI-drafted mutual-fund fee replies and monitor weekly app-review themes. The visual language prioritizes precision, scannability, and auditability: crisp off-white canvases, 1px hairline-bordered white cards, neutral slate typography, and a single restrained teal-green accent for primary actions and source links. Every claim, count, and ID is traceable to its source, and status is always communicated with both an icon and a text label.

## Colors

The palette pairs a neutral off-white page surface (`#F8F9FA`) and pure white cards (`#FFFFFF`) with a single fresh teal-green accent (`#006B51` / `#008767`) for primary actions, active navigation, and source links. Neutral greys carry all structural hierarchy. Semantic status colors (green, amber, red, blue) are used sparingly for compliance states and priority chips, and are always paired with an icon and a text label.

```yaml
colors:
  light:
    primary: "#006B51"
    on-primary: "#FFFFFF"
    primary-container: "#E6F4F0"
    on-primary-container: "#004D3A"
    secondary: "#475569"
    on-secondary: "#FFFFFF"
    secondary-container: "#F1F5F9"
    on-secondary-container: "#1E293B"
    background: "#F8F9FA"
    on-background: "#0F172A"
    surface: "#F8F9FA"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#F1F5F9"
    surface-container: "#E2E8F0"
    surface-container-high: "#CBD5E1"
    on-surface: "#0F172A"
    on-surface-variant: "#475569"
    outline: "#64748B"
    outline-variant: "#E2E8F0"
    success: "#15803D"
    on-success: "#FFFFFF"
    success-container: "#ECFDF5"
    on-success-container: "#065F46"
    warning: "#B45309"
    on-warning: "#FFFFFF"
    warning-container: "#FFFBEB"
    on-warning-container: "#92400E"
    error: "#B91C1C"
    on-error: "#FFFFFF"
    error-container: "#FEF2F2"
    on-error-container: "#991B1B"
    info: "#1D4ED8"
    on-info: "#FFFFFF"
    info-container: "#EFF6FF"
    on-info-container: "#1E40AF"
```

## Typography

**Inter** handles all interface copy, headings, and tabular data (`tabular-nums` on all counts, percentages, and dates). **Source Code Pro** is reserved strictly for review IDs, ticket IDs, explainer IDs, and source URLs.

```yaml
typography:
  headline-lg:
    fontFamily: "Inter"
    fontSize: 24px
    fontWeight: 600
    lineHeight: 32px
    letterSpacing: -0.4px
  headline-md:
    fontFamily: "Inter"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 26px
    letterSpacing: -0.2px
  title-md:
    fontFamily: "Inter"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: 0px
  body-lg:
    fontFamily: "Inter"
    fontSize: 16px
    fontWeight: 400
    lineHeight: 24px
    letterSpacing: 0px
  body-md:
    fontFamily: "Inter"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Inter"
    fontSize: 14px
    fontWeight: 500
    lineHeight: 20px
    letterSpacing: 0px
  label-md:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 500
    lineHeight: 18px
    letterSpacing: 0px
  label-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.1px
  mono-sm:
    fontFamily: "Source Code Pro"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0px
```

## Layout & Spacing

Desktop-first (`1440px`) persistent shell with a fixed-width `240px` left sidebar, a `64px` top bar, a fluid main content area (`max-w-[1160px]`) on an `8px` spacing grid, and a slim `36px` compliance footer strip. On tablet (`768px–1023px`), the sidebar collapses behind a header menu button while preserving all navigation destinations, role metadata, and the compliance footer.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section: 40px
  page-margin: 24px
```

## Elevation & Depth

Hierarchy is established primarily through surface contrast (`#F8F9FA` canvas vs. `#FFFFFF` cards) and crisp `1px` borders (`#E2E8F0`), paired with ultra-subtle ambient shadows (`0 1px 2px rgba(15, 23, 42, 0.04)`) on elevated cards and popovers. No heavy drop shadows, no backdrop blurs, and no decorative accent stripes.

## Shapes

Cards, panels, and primary containers use a `12px` corner radius (`rounded-md`). Inputs, buttons, and table action controls use `8px` (`rounded`), while status chips, priority badges, and count pills use `6px` (`rounded-sm`) or `9999px` (`rounded-full`) for indicator dots.

```yaml
rounded:
  sm: 6px
  DEFAULT: 8px
  md: 12px
  lg: 16px
  full: 9999px
```

## Motion & Micro-interaction

Transitions are crisp, functional, and restrained. Interactive controls respond in `120ms` (`ease-out`) on hover, focus rings, and selection changes. Nothing loops or animates purely for decoration.

```yaml
motion:
  state-change:
    duration: 120ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

- **Tone:** Calm, factual, auditable, and direct. Never playful, promotional, or speculative.
- **Compliance guardrails:** Facts-only. Never include investment advice, return figures, fund recommendations, or "buy/sell" language. Sample content covers only mutual-fund fees, expense ratios, stamp duty, exit loads, and app/product issues.
- **Traceability:** Every count, review ID, and claim is rendered as an interactive link (underlined on hover) that opens its underlying source.
- **Status & priority clarity:** Status badges always pair an icon with a clear text label (`Approved`, `Pending review`, `Blocked`, `Info`). Priority chips use `P1` (red), `P2` (amber), and `P3` (grey).
- **Empty states:** Every list or queue provides a calm empty state with an icon and one concise line of guidance.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Table** → `@components/table.html` — `table-standard`, `table-interactive`, `table-selectable`
