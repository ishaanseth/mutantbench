# MutantBench Static Site Design Contract (`site/DESIGN.md`)

## 1. Editorial Direction & Anti-Slop Rules

The MutantBench GitHub Pages site (`https://ishaanseth.github.io/mutantbench/`) is designed as an **academic paper-and-ink research monograph**, drawing from Anthropic Research, Epoch AI, and Edward Tufte / LaTeX `booktabs` editorial conventions.

Hard constraints enforced across all HTML, CSS, and inline SVG:
- **Zero pill chips** (`border-radius: 999px` is banned; all controls and surfaces use sharp `0px`–`2px` geometry).
- **Zero SaaS layout cliches:** no centered hero, no floating badges above `H1`, no feature cards, no colored left/top accent borders, no drop shadows, no gradients, no glassmorphism, no emoji icons, no scroll fade-in animations.
- **Zero banned fonts:** never load `Inter`, `Space Grotesk`, `Geist`, `Poppins`, or `Outfit`.
- **Prose hygiene:** never wrap model names, percentages, dates, or sample sizes in gray `<code>` boxes inside prose or footnotes. Reserve monospace strictly for actual identifiers, numeric data cells, axis ticks, CLI flags, metadata values, and BibTeX.
- **Data fidelity:** every table cell, confidence interval, Pareto indicator, dumbbell gap, operator kill rate, DiD estimate, sequential early-stopping count, and router metric is populated directly from `./leaderboard.json` and `./analysis_summary.json` exported from the verified `v1.1.0` run.
- **Never encode meaning by color alone:** Pareto-optimal points combine the slate-navy accent with a filled square/circle and explicit `■ PARETO` label; dominated points use hollow markers; sorting combines accent styling with `▲`/`▼` indicators and `aria-sort`.

---

## 2. Paper-and-Ink Color Palette (OKLCH + Hex Fallbacks)

| Token | Hex Fallback | OKLCH Value | Usage | Contrast vs. Paper | Contrast vs. Surface |
| :--- | :--- | :--- | :--- | :---: | :---: |
| `--bg-paper` | `#FAF9F6` | `oklch(98% 0.005 90)` | Primary page canvas & hollow plot markers | — | — |
| `--bg-surface` | `#F2EFE9` | `oklch(95.2% 0.008 86)` | Table row hover, BibTeX block, subtle active fills | — | — |
| `--ink` | `#161614` | `oklch(19.8% 0.004 95)` | Primary text, headings, `booktabs` heavy rules | **17.3 : 1** (AAA) | **15.9 : 1** (AAA) |
| `--ink-muted` | `#575652` | `oklch(45.2% 0.007 92)` | Secondary captions, CI bounds, axis labels, footnotes | **7.1 : 1** (AAA) | **6.6 : 1** (AA+) |
| `--rule-hairline` | `#DCD9D0` | `oklch(88.5% 0.010 88)` | Structural dividers, gridlines, study ledger hairlines | Decorative `1px` | Decorative `1px` |
| `--rule-heavy` | `#161614` | `oklch(19.8% 0.004 95)` | `2px` `booktabs` top/bottom rules, `1px` header rule | **17.3 : 1** | **15.9 : 1** |
| `--accent` | `#1D3557` | `oklch(33.5% 0.068 254)` | Oxford slate-navy: Pareto frontier, active toggle/sort, quiet links | **11.8 : 1** (AAA) | **10.8 : 1** (AAA) |

All foreground text combinations meet or exceed **WCAG 2.1 AA (>= 4.5:1)** and **AAA (>= 7.0:1 on paper)**.

### Archival Dark Mode Palette (`html[data-theme="dark"]` — Strictly Zero Purple)

| Token | Hex Fallback | OKLCH Value | Usage | Contrast vs. Paper | Contrast vs. Surface |
| :--- | :--- | :--- | :--- | :---: | :---: |
| `--bg-paper` | `#141413` | `oklch(19.2% 0.004 85)` | Warm archival carbon-charcoal canvas (never pure `#000000`) | — | — |
| `--bg-surface` | `#1E1E1C` | `oklch(23.5% 0.005 85)` | Elevated warm graphite for row hover & BibTeX block | — | — |
| `--ink` | `#ECE9E1` | `oklch(93.2% 0.010 88)` | Warm parchment off-white primary ink | **13.3 : 1** (AAA) | **10.9 : 1** (AAA) |
| `--ink-muted` | `#A3A097` | `oklch(70.5% 0.010 88)` | Warm stone-pewter secondary captions, CI bounds, ticks | **6.2 : 1** (AA+) | **5.1 : 1** (AA) |
| `--rule-hairline` | `#2E2D2A` | `oklch(29.8% 0.006 85)` | Quiet `1px` archival dividers and plot gridlines | Decorative `1px` | Decorative `1px` |
| `--rule-heavy` | `#D8D4CA` | `oklch(86.8% 0.010 88)` | `2px` `booktabs` top/bottom rules, `1px` header rule | **11.1 : 1** (AAA) | **9.1 : 1** (AAA) |
| `--accent` | `#84B0C2` | `oklch(73.0% 0.055 222)` | Mineral steel-slate (hue 222, zero purple/violet): Pareto, active sort, links | **6.95 : 1** (AA+) | **5.7 : 1** (AA+) |
| `--accent-ink` | `#141413` | `oklch(19.2% 0.004 85)` | Ink on filled active controls (`#84B0C2` background) | **6.95 : 1** (AA+) | — |

Theme selection respects `prefers-color-scheme: dark` by default, allows manual override via the masthead `#theme-toggle` button, and persists to `localStorage` (`mb-theme`) before first paint (zero FOUC).

---

## 3. Three-Role Typography & Scales

### Font Families
- **Display & Section Headings (`--font-serif`):** `Newsreader` (Google Fonts `opsz,wght@6..72,400;6..72,500`, normal roman — zero italic gimmick words in `H1`), fallback `"Source Serif 4", Georgia, "Times New Roman", serif`.
- **Body Prose & Captions (`--font-sans`):** `IBM Plex Sans` (`400`, `500`, `600`, italic `400`), fallback `-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`.
- **Data, Model IDs, Axis Ticks, Ledger, BibTeX (`--font-mono`):** `IBM Plex Mono` (`400`, `500`), fallback `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`.

### Fluid Type Scale (`:root`)
- `--t-xs`: `clamp(0.74rem, 0.72rem + 0.10vw, 0.78rem)` — axis ticks, metadata keys, footnotes
- `--t-sm`: `clamp(0.82rem, 0.80rem + 0.12vw, 0.875rem)` — table cells, figure captions, controls
- `--t-base`: `clamp(0.94rem, 0.91rem + 0.15vw, 1.00rem)` — body prose
- `--t-md`: `clamp(1.06rem, 1.02rem + 0.20vw, 1.15rem)` — lead abstract, figure titles
- `--t-lg`: `clamp(1.25rem, 1.18rem + 0.35vw, 1.45rem)` — section subheadings
- `--t-xl`: `clamp(1.55rem, 1.42rem + 0.60vw, 1.90rem)` — major section headings (`H2`)
- `--t-display`: `clamp(2.15rem, 1.85rem + 1.30vw, 2.95rem)` — monograph `H1`

### Spacing & Layout Rhythm (`:root`)
- `--s-1`: `0.25rem` (`4px`)
- `--s-2`: `0.5rem` (`8px`)
- `--s-3`: `0.75rem` (`12px`)
- `--s-4`: `1rem` (`16px`)
- `--s-5`: `1.5rem` (`24px`)
- `--s-6`: `2.5rem` (`40px`)
- `--s-7`: `clamp(4rem, 3.5rem + 2vw, 5.5rem)` (`64px–88px` vertical section rhythm)
- `--page-max`: `1120px` (flush-left asymmetric 12-column grid)
- `--prose-max`: `62ch` (all prose blocks and footnotes capped at `62ch`)
- `--radius`: `0px` (controls and focus outlines up to `2px` max)

### Print-Grade Micro-Typography
- `html { hanging-punctuation: first; }`
- `h1, h2, h3, h4 { text-wrap: balance; font-optical-sizing: auto; }`
- `p, li, figcaption { text-wrap: pretty; }`
- `font-variant-numeric: tabular-nums;` applied globally to all numeric table cells, ledger values, SVG numeric labels, and tooltips.
- Accessible `:focus-visible` ring: `2px solid var(--accent); outline-offset: 2px;`.

---

## 4. Component Architecture

1. **Quiet Masthead:** Single `1px` bottom hairline; serif `MutantBench` + monospace `v1.1.0` on left; internal anchor links (`Leaderboard`, `Figures`, `Contamination`, `Methodology`, `Cite`) and external links (`GitHub`, `Hugging Face`, `Raw JSON`) on right.
2. **Asymmetric Title Block (12-col Grid):** Cols 1–8 hold roman `H1` + two-sentence abstract; Cols 9–12 hold a hairline-ruled 2-column monospace Study Ledger (`Models`, `Packages`, `Functions / Variants`, `Suites Graded`, `Mutants Executed`, `Cutoff`).
3. **Table 1 (`booktabs` Interactive Leaderboard):** `2px` top/bottom heavy rules, `1px` header rule, zero vertical borders, `table-layout: fixed` across 7 strictly aligned columns: `Model` (left-aligned ID + vertical-aligned `■ PARETO` track), `Scope` (3-track monospace grid: `Split`, `Suites`, `Think`), `Kill Rate (95% CI)` (right-aligned percentage + bracketed CI), a dedicated `212px` calibrated `0%–100%` number-line whisker column with matching axis ticks in the header, `Line Cov`, dynamic `Validity` / `Cov–Mut Gap`, and `Cost / 100`. Right-aligned numeric headers place active `▲`/`▼` indicators *before* the label and hide empty indicators (`display: none`) so every numeric header right-edge flush-aligns to the pixel with cell digits.
4. **Figures 1–3 (Zero-Dependency Inline SVG + Vanilla JS):**
   - **Figure 1:** Cost–Quality Pareto Frontier (log-scale X-axis `$0.20–$6.00`, linear Y-axis `25%–90%`, vertical 95% CIs, dashed Pareto frontier polyline, quadrant-staggered direct labels, accessible hover/focus tooltip).
   - **Figure 2:** Two-panel Coverage–Mutation Illusion (Panel A: horizontal Tufte dumbbell plot for all 8 models on valid suites, sorted by gap descending; Panel B: per-operator kill rate dot-and-stem plot across 29,956 mutants highlighting `CRP` and `ROR`).
   - **Figure 3:** Two-panel Contamination Audit & Efficiency (Panel A: horizontal forest plot of clustered DiD across the 3 full-panel models relative to `0 pp`; Panel B: `booktabs` summary of Empirical-Bernstein Sequential Early Stopping and 5-Fold CV Cost-Aware Router).
5. **Methodology & Citation Footer:** Two-column editorial methodology note + monospace BibTeX block with `Copy BibTeX` button (`Copied` confirmation) and relative/canonical external links.
