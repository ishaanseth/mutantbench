/* MutantBench v1.4.0 — Data-Driven Editorial Leaderboard & Inline SVG Figures
 * Zero external chart dependencies. Reads ./leaderboard.json and ./analysis_summary.json.
 */

(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const OPERATOR_LABELS = {
    CRP: "Constant repl.",
    ROR: "Relational op.",
    LCR: "Logical op.",
    AOR: "Arithmetic op.",
    SDL: "Stmt. deletion",
    RVR: "Return value",
    NEG: "Unary negation",
    OBO: "Off-by-one",
  };

  const SEQUENTIAL_HIGHLIGHT_KEYS = [
    "gemini-3.1-flash-lite_vs_gemini-helium",
    "gemini-3.8-flash_vs_gemini-helium",
    "gemini-4-hydrogen_vs_gemini-helium",
    "gemini-3.1-flash-lite_vs_gemini-4-neon",
    "gemini-3.1-flash-lite_vs_gemini-3.8-flash",
  ];

  const state = {
    rows: [],
    summary: null,
    panel: "main", // "main" (9 low/min models) | "all" (15 configs incl. medium/high)
    view: "unconditional", // "unconditional" | "valid"
    sortKey: "kill_rate",
    sortDir: "desc",
  };

  function getActiveRows() {
    if (state.panel === "all") return state.rows;
    const main = state.rows.filter((r) => !r.is_thinking_variant);
    return main.length > 0 ? main : state.rows;
  }

  function getMainPanelRows() {
    const main = state.rows.filter((r) => !r.is_thinking_variant);
    return main.length > 0 ? main : state.rows;
  }

  /* ---------- Utilities ---------- */

  function el(tag, attrs = {}, text = null) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v !== null && v !== undefined) {
        node.setAttribute(k, String(v));
      }
    }
    if (text !== null) {
      node.textContent = text;
    }
    return node;
  }

  function fmtPct(v, digits = 1) {
    return `${(v * 100).toFixed(digits)}%`;
  }

  function fmtPp(v, signed = false) {
    const val = (v * 100).toFixed(1);
    if (signed && v > 0) return `+${val} pp`;
    return `${val} pp`;
  }

  function fmtUsd(v) {
    return `$${Number(v).toFixed(2)}`;
  }

  function fmtInt(n) {
    return Number(n).toLocaleString("en-US");
  }

  function shortModel(name) {
    return name.replace(/^gemini-/, "");
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function computeParetoSet(rows) {
    const ordered = [...rows].sort(
      (a, b) => a.cost_per_100_tasks_usd - b.cost_per_100_tasks_usd || b.kill_rate - a.kill_rate
    );
    const frontier = new Set();
    let bestKill = -1;
    for (const r of ordered) {
      if (r.kill_rate > bestKill) {
        frontier.add(r.model);
        bestKill = r.kill_rate;
      }
    }
    return frontier;
  }

  /* ---------- Accessible Floating Tooltip ---------- */

  const tooltipEl = document.getElementById("svg-tooltip");

  function showTooltip(title, pairs, clientX, clientY) {
    if (!tooltipEl) return;
    const rowsHtml = pairs
      .map(
        ([k, v]) =>
          `<div class="tooltip-row"><span class="tooltip-key">${escapeHtml(k)}</span><span class="tooltip-val">${escapeHtml(v)}</span></div>`
      )
      .join("");
    tooltipEl.innerHTML = `<div class="tooltip-title">${escapeHtml(title)}</div>${rowsHtml}`;
    tooltipEl.setAttribute("data-visible", "true");
    tooltipEl.setAttribute("aria-hidden", "false");

    const pad = 14;
    const rect = tooltipEl.getBoundingClientRect();
    let left = clientX + pad;
    let top = clientY - rect.height / 2;
    if (left + rect.width > window.innerWidth - 12) {
      left = clientX - rect.width - pad;
    }
    if (left < 12) left = 12;
    if (top < 12) top = 12;
    if (top + rect.height > window.innerHeight - 12) {
      top = window.innerHeight - rect.height - 12;
    }
    tooltipEl.style.left = `${left}px`;
    tooltipEl.style.top = `${top}px`;
  }

  function hideTooltip() {
    if (!tooltipEl) return;
    tooltipEl.setAttribute("data-visible", "false");
    tooltipEl.setAttribute("aria-hidden", "true");
  }

  function bindTooltip(svgNode, title, pairs) {
    svgNode.setAttribute("tabindex", "0");
    svgNode.classList.add("svg-point-hit");
    svgNode.addEventListener("mouseenter", (evt) => {
      showTooltip(title, pairs, evt.clientX, evt.clientY);
    });
    svgNode.addEventListener("mousemove", (evt) => {
      showTooltip(title, pairs, evt.clientX, evt.clientY);
    });
    svgNode.addEventListener("mouseleave", hideTooltip);
    svgNode.addEventListener("focus", () => {
      const box = svgNode.getBoundingClientRect();
      showTooltip(title, pairs, box.right, box.top + box.height / 2);
    });
    svgNode.addEventListener("blur", hideTooltip);
  }

  /* ---------- Study Ledger Hydration ---------- */

  function hydrateStudyLedger(rows, summary) {
    const ledger = document.getElementById("study-ledger");
    if (!ledger) return;

    const corpus = summary && summary.corpus ? summary.corpus : null;
    const rt = summary && summary.runtime_stats ? summary.runtime_stats : null;

    const setField = (key, text) => {
      const node = ledger.querySelector(`[data-ledger="${key}"]`);
      if (node) node.textContent = text;
    };

    if (rows.length > 0) {
      const mainCount = rows.filter((r) => !r.is_thinking_variant).length || rows.length;
      setField(
        "models",
        rows.length > mainCount
          ? `${mainCount} Models \u00b7 ${rows.length} Configs`
          : `${rows.length} (Gemini 3.1\u20134 + Helium)`
      );
      const btnMain = document.getElementById("toggle-panel-main");
      const btnAll = document.getElementById("toggle-panel-all");
      if (btnMain) btnMain.textContent = `Main Panel (${mainCount})`;
      if (btnAll) btnAll.textContent = `All Configs (${rows.length})`;
    }
    if (corpus) {
      setField(
        "packages",
        `${fmtInt(corpus.packages_total)} (${corpus.packages_split_p} Split P \u00b7 ${corpus.packages_split_c} Split C)`
      );
      setField("variants", `${fmtInt(corpus.functions_total)} / ${fmtInt(corpus.variants_total)}`);
      if (corpus.cutoff_date) {
        setField("cutoff", corpus.cutoff_date);
      }
    }
    if (rt) {
      if (rt.total_executions) {
        setField("suites", fmtInt(rt.total_executions));
        const btnAll = document.getElementById("toggle-unconditional");
        if (btnAll) btnAll.textContent = `Unconditional (All ${fmtInt(rt.total_executions)})`;
      }
      if (rt.valid_executions && rt.total_executions) {
        const btnVal = document.getElementById("toggle-valid");
        if (btnVal) {
          btnVal.textContent = `Valid Suites (${fmtInt(rt.valid_executions)} / ${fmtInt(rt.total_executions)})`;
        }
      }
      if (rt.total_mutants_graded) {
        setField("mutants", fmtInt(rt.total_mutants_graded));
      }
    }
  }

  /* ---------- Table 1: Interactive booktabs Leaderboard ---------- */

  function buildInlineWhiskerSvg(mean, low, high, isPareto) {
    const w = 212;
    const h = 22;
    const padX = 14;
    const span = w - padX * 2;
    const x = (v) => padX + Math.max(0, Math.min(1, v)) * span;
    const midY = h / 2;

    const xMean = x(mean).toFixed(1);
    const xLow = x(low).toFixed(1);
    const xHigh = x(high).toFixed(1);
    const whiskerColor = isPareto ? "var(--accent)" : "var(--ink-muted)";
    const dotFill = isPareto ? "var(--accent)" : "var(--bg-paper)";
    const dotStroke = isPareto ? "var(--accent)" : "var(--ink-muted)";

    return `<svg class="inline-whisker" viewBox="0 0 ${w} ${h}" aria-hidden="true">
      <line x1="${x(0).toFixed(1)}" y1="2" x2="${x(0).toFixed(1)}" y2="${h - 2}" stroke="var(--rule-hairline)" stroke-width="1" />
      <line x1="${x(0.25).toFixed(1)}" y1="3" x2="${x(0.25).toFixed(1)}" y2="${h - 3}" stroke="var(--rule-hairline)" stroke-width="1" stroke-dasharray="1 2" />
      <line x1="${x(0.50).toFixed(1)}" y1="2" x2="${x(0.50).toFixed(1)}" y2="${h - 2}" stroke="var(--rule-hairline)" stroke-width="1" />
      <line x1="${x(0.75).toFixed(1)}" y1="3" x2="${x(0.75).toFixed(1)}" y2="${h - 3}" stroke="var(--rule-hairline)" stroke-width="1" stroke-dasharray="1 2" />
      <line x1="${x(1).toFixed(1)}" y1="2" x2="${x(1).toFixed(1)}" y2="${h - 2}" stroke="var(--rule-hairline)" stroke-width="1" />
      <line x1="${padX}" y1="${midY}" x2="${w - padX}" y2="${midY}" stroke="var(--rule-hairline)" stroke-width="1" />
      <line x1="${xLow}" y1="${midY}" x2="${xHigh}" y2="${midY}" stroke="${whiskerColor}" stroke-width="2" />
      <line x1="${xLow}" y1="${midY - 4.5}" x2="${xLow}" y2="${midY + 4.5}" stroke="${whiskerColor}" stroke-width="1.25" />
      <line x1="${xHigh}" y1="${midY - 4.5}" x2="${xHigh}" y2="${midY + 4.5}" stroke="${whiskerColor}" stroke-width="1.25" />
      <circle cx="${xMean}" cy="${midY}" r="3.8" fill="${dotFill}" stroke="${dotStroke}" stroke-width="1.6" />
    </svg>`;
  }

  function getMetricAccessor(row, key, view) {
    if (key === "model") return row.model;
    if (key === "kill_rate") return view === "valid" ? row.valid_kill_rate : row.kill_rate;
    if (key === "line_coverage") return view === "valid" ? row.valid_line_coverage : row.line_coverage;
    if (key === "secondary_metric") {
      return view === "valid" ? row.valid_coverage_mutation_gap : row.validity_rate;
    }
    if (key === "cost_per_100_tasks_usd") return row.cost_per_100_tasks_usd;
    return row.kill_rate;
  }

  function extractScopeParts(row, view) {
    const raw = row.scope_label || "";
    const split = raw.startsWith("P+C+O") ? "P+C+O" : "P";
    const suites =
      view === "valid"
        ? `${fmtInt(row.n_valid)}/${fmtInt(row.n_executions)}`
        : `n=${fmtInt(row.n_executions)}`;
    const think = row.thinking_level === "minimal" ? "min" : row.thinking_level || "low";
    return { split, suites, think };
  }

  function renderLeaderboardTable() {
    const tbody = document.getElementById("leaderboard-tbody");
    const captionEl = document.getElementById("table-mode-caption");
    const secLabelEl = document.getElementById("secondary-col-label");
    const scopeNHeader = document.getElementById("scope-n-header");
    if (!tbody) return;

    const activeRows = getActiveRows();
    const paretoSet = computeParetoSet(activeRows);
    const view = state.view;

    if (secLabelEl) {
      secLabelEl.textContent = view === "valid" ? "Cov\u2013Mut Gap" : "Validity";
    }
    if (scopeNHeader) {
      scopeNHeader.textContent = view === "valid" ? "Valid" : "Suites";
    }
    if (captionEl) {
      const totExec = activeRows.reduce((acc, r) => acc + (r.n_executions || 0), 0);
      const totVal = activeRows.reduce((acc, r) => acc + (r.n_valid || 0), 0);
      const tot = fmtInt(totExec);
      const val = fmtInt(totVal);
      const panelDesc =
        state.panel === "all"
          ? `all ${activeRows.length} model/thinking configurations`
          : `the ${activeRows.length}-model main panel (matched low/min thinking)`;
      captionEl.textContent =
        view === "valid"
          ? `Conditional means across ${val} of ${tot} valid suites in ${panelDesc}. Cov\u2013Mut Gap reports line coverage minus mutation kill rate.`
          : `Unconditional means across ${tot} graded suites in ${panelDesc}; invalid or flaky suites are scored as 0.0%. Switch to valid-suite conditioning to inspect the coverage\u2013mutation gap directly.`;
    }

    const sorted = [...activeRows].sort((a, b) => {
      const va = getMetricAccessor(a, state.sortKey, view);
      const vb = getMetricAccessor(b, state.sortKey, view);
      if (typeof va === "string" && typeof vb === "string") {
        return state.sortDir === "asc" ? va.localeCompare(vb) : vb.localeCompare(va);
      }
      return state.sortDir === "asc" ? va - vb : vb - va;
    });

    tbody.innerHTML = sorted
      .map((r) => {
        const isPareto = paretoSet.has(r.model);
        const kill = view === "valid" ? r.valid_kill_rate : r.kill_rate;
        const ciLo = view === "valid" ? r.valid_ci_low : r.ci_low;
        const ciHi = view === "valid" ? r.valid_ci_high : r.ci_high;
        const lineCov = view === "valid" ? r.valid_line_coverage : r.line_coverage;
        const scope = extractScopeParts(r, view);

        let fnMark = "";
        if (r.model === "gemini-4-carbon") fnMark = `<sup class="model-fn">1</sup>`;
        else if (r.thinking_level === "minimal") fnMark = `<sup class="model-fn">2</sup>`;
        else if (r.n_executions > 500) fnMark = `<sup class="model-fn">3</sup>`;

        const paretoHtml = isPareto
          ? `<span class="pareto-mark" title="Pareto-optimal on unconditional kill rate and Batch cost"><span class="pareto-square" aria-hidden="true"></span>Pareto</span>`
          : "";

        let secHtml = "";
        if (view === "valid") {
          const gap = r.valid_coverage_mutation_gap;
          const emph = gap >= 0.08 ? ' class="gap-emphasis"' : "";
          secHtml = `<span${emph}>+${(gap * 100).toFixed(1)} pp</span>`;
        } else {
          secHtml = fmtPct(r.validity_rate);
        }

        return `<tr>
          <td>
            <div class="model-cell">
              <span class="model-name">${escapeHtml(r.model)}${fnMark}</span>
              ${paretoHtml}
            </div>
          </td>
          <td class="scope-cell">
            <div class="scope-grid">
              <span class="scope-split">${escapeHtml(scope.split)}</span>
              <span class="scope-n">${escapeHtml(scope.suites)}</span>
              <span class="scope-think">${escapeHtml(scope.think)}</span>
            </div>
          </td>
          <td data-numeric="true">
            <span class="kill-readout">
              <span class="kill-primary">${fmtPct(kill)}</span>
              <span class="kill-ci">[${(ciLo * 100).toFixed(1)}, ${(ciHi * 100).toFixed(1)}]</span>
            </span>
          </td>
          <td class="whisker-col">
            ${buildInlineWhiskerSvg(kill, ciLo, ciHi, isPareto)}
          </td>
          <td data-numeric="true">${fmtPct(lineCov)}</td>
          <td data-numeric="true">${secHtml}</td>
          <td data-numeric="true">${fmtUsd(r.cost_per_100_tasks_usd)}</td>
        </tr>`;
      })
      .join("");

    // Update header sort indicators and aria-sort
    document.querySelectorAll("#leaderboard-table thead th").forEach((th) => {
      const btn = th.querySelector(".sort-btn");
      if (!btn) return;
      const key = btn.getAttribute("data-sort");
      const ind = btn.querySelector(".sort-indicator");
      if (key === state.sortKey) {
        th.setAttribute("aria-sort", state.sortDir === "asc" ? "ascending" : "descending");
        btn.setAttribute("data-active", "true");
        if (ind) ind.textContent = state.sortDir === "asc" ? "\u25b2" : "\u25bc";
      } else {
        th.setAttribute("aria-sort", "none");
        btn.setAttribute("data-active", "false");
        if (ind) ind.textContent = "";
      }
    });
  }

  /* ---------- Figure 1: Cost-Quality Pareto Frontier (Log-X SVG) ---------- */

  function renderFigure1(rows) {
    const container = document.getElementById("fig1-container");
    if (!container || rows.length === 0) return;

    const W = 880;
    const H = 410;
    const padL = 64;
    const padR = 36;
    const padT = 26;
    const padB = 52;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const minCost = 0.20;
    const maxCost = 6.00;
    const minY = 0.25;
    const maxY = 0.90;

    const logMin = Math.log10(minCost);
    const logMax = Math.log10(maxCost);

    const xScale = (cost) => padL + ((Math.log10(Math.max(cost, minCost)) - logMin) / (logMax - logMin)) * plotW;
    const yScale = (kill) => padT + ((maxY - kill) / (maxY - minY)) * plotH;

    const svg = el("svg", {
      class: "figure-svg",
      viewBox: `0 0 ${W} ${H}`,
      role: "img",
      "aria-label":
        "Scatter plot of unconditional mutation kill rate with 95% confidence intervals versus Batch API cost per 100 tasks on a logarithmic scale across eight Gemini models.",
    });

    // Horizontal Y gridlines (30%..90%)
    for (let pct = 30; pct <= 90; pct += 10) {
      const y = yScale(pct / 100);
      svg.appendChild(
        el("line", {
          x1: padL,
          y1: y,
          x2: W - padR,
          y2: y,
          stroke: "var(--rule-hairline)",
          "stroke-width": 1,
        })
      );
      svg.appendChild(
        el(
          "text",
          {
            x: padL - 10,
            y: y + 4,
            "text-anchor": "end",
            class: "svg-tick",
          },
          `${pct}%`
        )
      );
    }

    // Vertical log-X ticks
    const xTicks = [0.25, 0.50, 1.00, 2.00, 4.00, 6.00];
    for (const tick of xTicks) {
      const x = xScale(tick);
      svg.appendChild(
        el("line", {
          x1: x,
          y1: padT,
          x2: x,
          y2: H - padB,
          stroke: "var(--rule-hairline)",
          "stroke-width": 1,
          "stroke-dasharray": "2 3",
        })
      );
      svg.appendChild(
        el("line", {
          x1: x,
          y1: H - padB,
          x2: x,
          y2: H - padB + 5,
          stroke: "var(--ink)",
          "stroke-width": 1,
        })
      );
      svg.appendChild(
        el(
          "text",
          {
            x,
            y: H - padB + 19,
            "text-anchor": "middle",
            class: "svg-tick",
          },
          `$${tick.toFixed(2)}`
        )
      );
    }

    // Axes rules
    svg.appendChild(
      el("line", {
        x1: padL,
        y1: H - padB,
        x2: W - padR,
        y2: H - padB,
        stroke: "var(--ink)",
        "stroke-width": 1.25,
      })
    );
    svg.appendChild(
      el("line", {
        x1: padL,
        y1: padT,
        x2: padL,
        y2: H - padB,
        stroke: "var(--ink)",
        "stroke-width": 1.25,
      })
    );

    // Axis titles
    svg.appendChild(
      el(
        "text",
        {
          x: padL + plotW / 2,
          y: H - 10,
          "text-anchor": "middle",
          class: "svg-axis-label",
        },
        "Batch API Cost per 100 Tasks (USD, log scale)"
      )
    );
    svg.appendChild(
      el(
        "text",
        {
          x: 16,
          y: padT + plotH / 2,
          "text-anchor": "middle",
          transform: `rotate(-90 16 ${padT + plotH / 2})`,
          class: "svg-axis-label",
        },
        "Unconditional Mutation Kill Rate (%)"
      )
    );

    // Pareto frontier polyline + dynamic inline key
    const paretoSet = computeParetoSet(rows);
    const frontierRows = rows
      .filter((r) => paretoSet.has(r.model))
      .sort((a, b) => a.cost_per_100_tasks_usd - b.cost_per_100_tasks_usd);
    const dominatedCount = rows.length - frontierRows.length;

    const keyG = el("g", { transform: `translate(${padL + 14}, ${padT + 14})` });
    keyG.appendChild(el("circle", { cx: 0, cy: 0, r: 4.2, fill: "var(--accent)" }));
    keyG.appendChild(
      el("text", { x: 10, y: 4, class: "svg-tick" }, `Pareto frontier (${frontierRows.length} models)`)
    );
    keyG.appendChild(
      el("circle", {
        cx: 196,
        cy: 0,
        r: 4.2,
        fill: "var(--bg-paper)",
        stroke: "var(--ink-muted)",
        "stroke-width": 1.75,
      })
    );
    keyG.appendChild(
      el("text", { x: 206, y: 4, class: "svg-tick" }, `Dominated (${dominatedCount} models)`)
    );
    svg.appendChild(keyG);

    if (frontierRows.length >= 2) {
      const pts = frontierRows
        .map((r) => `${xScale(r.cost_per_100_tasks_usd).toFixed(1)},${yScale(r.kill_rate).toFixed(1)}`)
        .join(" ");
      svg.appendChild(
        el("polyline", {
          points: pts,
          fill: "none",
          stroke: "var(--accent)",
          "stroke-width": 1.6,
          "stroke-dasharray": "5 3",
        })
      );
    }

    // Deterministic non-overlapping label placement per model
    const LABEL_OFFSETS = {
      "gemini-3.1-flash-lite": { lx: 38, ly: 20, anchor: "start", leader: true },
      "gemini-3.5-flash-lite": { lx: 16, ly: -20, anchor: "start", leader: true },
      "gemini-3.6-flash": { lx: -14, ly: -14, anchor: "end", leader: false },
      "gemini-3.7-flash": { lx: 24, ly: -24, anchor: "start", leader: true },
      "gemini-3.8-flash": { lx: 18, ly: 24, anchor: "start", leader: true },
      "gemini-helium": { lx: -14, ly: -12, anchor: "end", leader: false },
      "gemini-4-hydrogen": { lx: -14, ly: 20, anchor: "end", leader: true },
      "gemini-4-neon": { lx: -14, ly: -12, anchor: "end", leader: false },
      "gemini-4-carbon": { lx: -22, ly: 32, anchor: "end", leader: true },
    };

    // Draw whiskers, markers, and direct labels
    for (const r of rows) {
      const isPareto = paretoSet.has(r.model);
      const cx = xScale(r.cost_per_100_tasks_usd);
      const cy = yScale(r.kill_rate);
      const yLo = yScale(Math.max(minY, r.ci_low));
      const yHi = yScale(Math.min(maxY, r.ci_high));

      const g = el("g", {
        "aria-label": `${r.model}: ${fmtPct(r.kill_rate)} kill rate, ${fmtUsd(r.cost_per_100_tasks_usd)} per 100 tasks`,
      });

      // Vertical 95% CI whisker
      const whiskerColor = isPareto ? "var(--accent)" : "var(--ink-muted)";
      g.appendChild(
        el("line", {
          x1: cx,
          y1: yHi,
          x2: cx,
          y2: yLo,
          stroke: whiskerColor,
          "stroke-width": 1.1,
          opacity: isPareto ? "0.65" : "0.55",
        })
      );
      g.appendChild(
        el("line", {
          x1: cx - 3.5,
          y1: yHi,
          x2: cx + 3.5,
          y2: yHi,
          stroke: whiskerColor,
          "stroke-width": 1.1,
          opacity: isPareto ? "0.65" : "0.55",
        })
      );
      g.appendChild(
        el("line", {
          x1: cx - 3.5,
          y1: yLo,
          x2: cx + 3.5,
          y2: yLo,
          stroke: whiskerColor,
          "stroke-width": 1.1,
          opacity: isPareto ? "0.65" : "0.55",
        })
      );

      // Direct non-overlapping label
      const cfg = LABEL_OFFSETS[r.model] || { lx: 12, ly: -8, anchor: "start", leader: false };
      const tx = cx + cfg.lx;
      const ty = cy + cfg.ly;
      if (cfg.leader) {
        const endX = cfg.anchor === "start" ? tx - 4 : tx + 4;
        const endY = ty - 3;
        g.appendChild(
          el("line", {
            x1: cx,
            y1: cy,
            x2: endX,
            y2: endY,
            stroke: "var(--rule-hairline)",
            "stroke-width": 1,
          })
        );
      }

      const tag =
        r.model === "gemini-4-carbon"
          ? `${shortModel(r.model)} (n=50)`
          : `${shortModel(r.model)}`;

      g.appendChild(
        el(
          "text",
          {
            x: tx,
            y: ty,
            "text-anchor": cfg.anchor,
            class: isPareto ? "svg-data-label" : "svg-data-label-muted",
          },
          `${tag} \u00b7 ${(r.kill_rate * 100).toFixed(1)}%`
        )
      );

      // Interactive point marker (+ generous invisible hit target)
      g.appendChild(
        el("circle", {
          cx,
          cy,
          r: 12,
          fill: "transparent",
        })
      );
      g.appendChild(
        el("circle", {
          cx,
          cy,
          r: 5,
          fill: isPareto ? "var(--accent)" : "var(--bg-paper)",
          stroke: isPareto ? "var(--accent)" : "var(--ink-muted)",
          "stroke-width": 1.8,
        })
      );

      bindTooltip(g, r.model, [
        ["Status", isPareto ? "Pareto frontier" : "Dominated"],
        ["Scope", `${r.scope_label || `n=${r.n_executions}`} (${r.thinking_level || "low"})`],
        ["Kill Rate", `${fmtPct(r.kill_rate)} [${(r.ci_low * 100).toFixed(1)}, ${(r.ci_high * 100).toFixed(1)}]`],
        ["Line Cov", fmtPct(r.line_coverage)],
        ["Validity", fmtPct(r.validity_rate)],
        ["Batch Cost / 100", fmtUsd(r.cost_per_100_tasks_usd)],
      ]);

      svg.appendChild(g);
    }

    container.innerHTML = "";
    container.appendChild(svg);
  }

  /* ---------- Figure 2a: Coverage-Mutation Illusion Dumbbell Plot ---------- */

  function renderFigure2a(rows) {
    const container = document.getElementById("fig2a-container");
    if (!container || rows.length === 0) return;

    const ordered = [...rows].sort(
      (a, b) => b.valid_coverage_mutation_gap - a.valid_coverage_mutation_gap
    );

    const W = 560;
    const rowH = 31;
    const padL = 162;
    const padR = 76;
    const padT = 34;
    const padB = 38;
    const H = padT + ordered.length * rowH + padB;
    const plotW = W - padL - padR;

    const minX = 0.75;
    const maxX = 1.00;
    const xScale = (v) => padL + ((Math.max(minX, Math.min(maxX, v)) - minX) / (maxX - minX)) * plotW;

    const svg = el("svg", {
      class: "figure-svg",
      viewBox: `0 0 ${W} ${H}`,
      role: "img",
      "aria-label":
        "Horizontal dumbbell chart comparing line coverage and mutation kill rate across valid suites for all eight Gemini models.",
    });

    // Top inline key
    const keyG = el("g", { transform: `translate(${padL}, 14)` });
    keyG.appendChild(el("circle", { cx: 0, cy: 0, r: 4, fill: "var(--accent)" }));
    keyG.appendChild(el("text", { x: 9, y: 4, class: "svg-tick" }, "Mutation kill rate"));
    keyG.appendChild(
      el("circle", {
        cx: 152,
        cy: 0,
        r: 4,
        fill: "var(--bg-paper)",
        stroke: "var(--ink)",
        "stroke-width": 1.6,
      })
    );
    keyG.appendChild(el("text", { x: 161, y: 4, class: "svg-tick" }, "Line coverage"));
    svg.appendChild(keyG);

    svg.appendChild(
      el("text", { x: W - 4, y: 18, "text-anchor": "end", class: "svg-tick" }, "Gap")
    );

    // Vertical gridlines (75%..100%)
    for (let pct = 75; pct <= 100; pct += 5) {
      const x = xScale(pct / 100);
      svg.appendChild(
        el("line", {
          x1: x,
          y1: padT - 4,
          x2: x,
          y2: H - padB,
          stroke: "var(--rule-hairline)",
          "stroke-width": 1,
        })
      );
      svg.appendChild(
        el(
          "text",
          {
            x,
            y: H - padB + 16,
            "text-anchor": "middle",
            class: "svg-tick",
          },
          `${pct}%`
        )
      );
    }

    // Bottom axis rule
    svg.appendChild(
      el("line", {
        x1: padL,
        y1: H - padB,
        x2: W - padR,
        y2: H - padB,
        stroke: "var(--ink)",
        "stroke-width": 1.1,
      })
    );
    svg.appendChild(
      el(
        "text",
        {
          x: padL + plotW / 2,
          y: H - 4,
          "text-anchor": "middle",
          class: "svg-axis-label",
        },
        "Valid-Suite Metric (% , axis truncated at 75%)"
      )
    );

    ordered.forEach((r, idx) => {
      const y = padT + idx * rowH + rowH / 2;
      const xKill = xScale(r.valid_kill_rate);
      const xCov = xScale(r.valid_line_coverage);
      const gapPp = r.valid_coverage_mutation_gap * 100;
      const wideGap = gapPp >= 8.0;

      const g = el("g", {
        "aria-label": `${r.model}: ${fmtPct(r.valid_line_coverage)} line coverage vs ${fmtPct(r.valid_kill_rate)} kill rate (${gapPp.toFixed(1)} pp gap)`,
      });

      // Row hairline guide
      g.appendChild(
        el("line", {
          x1: padL,
          y1: y,
          x2: W - padR,
          y2: y,
          stroke: "var(--rule-hairline)",
          "stroke-width": 0.75,
          "stroke-dasharray": "1 3",
        })
      );

      // Model label
      g.appendChild(
        el(
          "text",
          {
            x: padL - 10,
            y: y + 4,
            "text-anchor": "end",
            class: wideGap ? "svg-data-label" : "svg-data-label-muted",
          },
          r.model
        )
      );

      // Dumbbell connecting span
      g.appendChild(
        el("line", {
          x1: xKill,
          y1: y,
          x2: xCov,
          y2: y,
          stroke: wideGap ? "var(--accent)" : "var(--ink-muted)",
          "stroke-width": wideGap ? 2.2 : 1.5,
        })
      );

      // Hollow circle for line coverage
      g.appendChild(
        el("circle", {
          cx: xCov,
          cy: y,
          r: 4.5,
          fill: "var(--bg-paper)",
          stroke: "var(--ink)",
          "stroke-width": 1.6,
        })
      );

      // Filled accent circle for mutation kill rate
      g.appendChild(
        el("circle", {
          cx: xKill,
          cy: y,
          r: 4.5,
          fill: "var(--accent)",
        })
      );

      // Right-margin gap callout
      g.appendChild(
        el(
          "text",
          {
            x: W - 4,
            y: y + 4,
            "text-anchor": "end",
            class: wideGap ? "svg-data-label-accent" : "svg-data-label-muted",
          },
          `+${gapPp.toFixed(1)} pp`
        )
      );

      // Invisible hit strip across the full row
      g.appendChild(
        el("rect", {
          x: 0,
          y: y - rowH / 2,
          width: W,
          height: rowH,
          fill: "transparent",
        })
      );

      bindTooltip(g, `${r.model} (Valid Suites)`, [
        ["Valid Suites", `${fmtInt(r.n_valid)} / ${fmtInt(r.n_executions)}`],
        ["Line Coverage", fmtPct(r.valid_line_coverage)],
        ["Mutation Kill Rate", fmtPct(r.valid_kill_rate)],
        ["Cov\u2013Mut Gap", `+${gapPp.toFixed(1)} pp`],
      ]);

      svg.appendChild(g);
    });

    container.innerHTML = "";
    container.appendChild(svg);
  }

  /* ---------- Figure 2b: Per-Operator Kill Rate Dot-and-Stem ---------- */

  function renderFigure2b(summary) {
    const container = document.getElementById("fig2b-container");
    if (!container) return;

    const rt = summary && summary.runtime_stats ? summary.runtime_stats : null;
    const details = rt && rt.operator_details ? rt.operator_details : null;
    const rates = rt && rt.operator_kill_rates ? rt.operator_kill_rates : null;

    if (!details && !rates) {
      container.innerHTML = `<p class="mono" style="color:var(--ink-muted)">Operator kill rates unavailable in summary JSON.</p>`;
      return;
    }

    const entries = Object.keys(details || rates).map((op) => {
      if (details && details[op]) {
        return {
          op,
          kill_rate: details[op].kill_rate,
          killed: details[op].killed,
          total: details[op].total,
        };
      }
      return { op, kill_rate: rates[op], killed: null, total: null };
    });
    entries.sort((a, b) => a.kill_rate - b.kill_rate);

    const W = 390;
    const rowH = 31;
    const padL = 136;
    const padR = 54;
    const padT = 34;
    const padB = 38;
    const H = padT + entries.length * rowH + padB;
    const plotW = W - padL - padR;

    const minX = 0.65;
    const maxX = 1.00;
    const xScale = (v) => padL + ((Math.max(minX, Math.min(maxX, v)) - minX) / (maxX - minX)) * plotW;

    const svg = el("svg", {
      class: "figure-svg",
      viewBox: `0 0 ${W} ${H}`,
      role: "img",
      "aria-label":
        "Horizontal dot-and-stem chart of mutation kill rate by operator across 29,956 executed mutants, ordered hardest to easiest.",
    });

    svg.appendChild(el("text", { x: 0, y: 18, class: "svg-tick" }, "Operator"));
    svg.appendChild(
      el("text", { x: W - 4, y: 18, "text-anchor": "end", class: "svg-tick" }, "Killed")
    );

    for (const pct of [70, 80, 90, 100]) {
      const x = xScale(pct / 100);
      svg.appendChild(
        el("line", {
          x1: x,
          y1: padT - 4,
          x2: x,
          y2: H - padB,
          stroke: "var(--rule-hairline)",
          "stroke-width": 1,
        })
      );
      svg.appendChild(
        el("text", { x, y: H - padB + 16, "text-anchor": "middle", class: "svg-tick" }, `${pct}%`)
      );
    }

    svg.appendChild(
      el("line", {
        x1: padL,
        y1: H - padB,
        x2: W - padR,
        y2: H - padB,
        stroke: "var(--ink)",
        "stroke-width": 1.1,
      })
    );
    svg.appendChild(
      el(
        "text",
        {
          x: padL + plotW / 2,
          y: H - 4,
          "text-anchor": "middle",
          class: "svg-axis-label",
        },
        "Operator Kill Rate (%, hardest at top)"
      )
    );

    entries.forEach((entry, idx) => {
      const y = padT + idx * rowH + rowH / 2;
      const x = xScale(entry.kill_rate);
      const hardest = entry.kill_rate < 0.82;

      const g = el("g", {
        "aria-label": `${entry.op} (${OPERATOR_LABELS[entry.op] || entry.op}): ${fmtPct(entry.kill_rate)} killed`,
      });

      g.appendChild(
        el(
          "text",
          {
            x: 0,
            y: y + 4,
            class: hardest ? "svg-data-label-accent" : "svg-data-label",
          },
          entry.op
        )
      );
      g.appendChild(
        el(
          "text",
          {
            x: 34,
            y: y + 4,
            class: "svg-tick",
          },
          OPERATOR_LABELS[entry.op] || ""
        )
      );

      // Stem line from axis baseline to dot
      g.appendChild(
        el("line", {
          x1: padL,
          y1: y,
          x2: x,
          y2: y,
          stroke: hardest ? "var(--accent)" : "var(--ink-muted)",
          "stroke-width": hardest ? 1.8 : 1.25,
        })
      );

      // Dot
      g.appendChild(
        el("circle", {
          cx: x,
          cy: y,
          r: 4.2,
          fill: hardest ? "var(--accent)" : "var(--ink)",
        })
      );

      // Right percentage label
      g.appendChild(
        el(
          "text",
          {
            x: W - 4,
            y: y + 4,
            "text-anchor": "end",
            class: hardest ? "svg-data-label-accent" : "svg-data-label",
          },
          fmtPct(entry.kill_rate)
        )
      );

      g.appendChild(
        el("rect", {
          x: 0,
          y: y - rowH / 2,
          width: W,
          height: rowH,
          fill: "transparent",
        })
      );

      const tipPairs = [
        ["Class", OPERATOR_LABELS[entry.op] || entry.op],
        ["Kill Rate", fmtPct(entry.kill_rate)],
      ];
      if (entry.killed !== null && entry.total !== null) {
        tipPairs.push(["Mutants Killed", `${fmtInt(entry.killed)} / ${fmtInt(entry.total)}`]);
        tipPairs.push(["Survived", fmtInt(entry.total - entry.killed)]);
      }
      bindTooltip(g, `Operator ${entry.op}`, tipPairs);

      svg.appendChild(g);
    });

    container.innerHTML = "";
    container.appendChild(svg);
  }

  /* ---------- Figure 3: Contamination Audit Forest Plot ---------- */

  function renderFigure3(rows, summary) {
    const container = document.getElementById("fig3-container");
    if (!container) return;

    const didRows = rows
      .filter((r) => r.contamination_did !== null && r.contamination_did !== undefined)
      .map((r) => {
        const extra =
          summary && summary.contamination && summary.contamination[r.model]
            ? summary.contamination[r.model]
            : {};
        return {
          model: r.model,
          did: r.contamination_did,
          ci_low: r.contamination_ci_low ?? extra.ci_low ?? r.contamination_did,
          ci_high: r.contamination_ci_high ?? extra.ci_high ?? r.contamination_did,
          c_drop: r.contamination_c_drop ?? extra.c_drop ?? null,
          p_drop: r.contamination_p_drop ?? extra.p_drop ?? null,
          n_c: r.contamination_n_c ?? extra.n_c ?? 70,
          n_p: r.contamination_n_p ?? extra.n_p ?? 75,
        };
      });

    // Order top-to-bottom: Gemini 4 -> 3.8 -> 3.1 (most negative to highest)
    didRows.sort((a, b) => a.did - b.did);

    if (didRows.length === 0) {
      container.innerHTML = `<p class="mono" style="color:var(--ink-muted)">No full-panel DiD observations found.</p>`;
      return;
    }

    const W = 560;
    const rowH = 56;
    const padL = 168;
    const padR = 136;
    const padT = 38;
    const padB = 42;
    const H = padT + didRows.length * rowH + padB;
    const plotW = W - padL - padR;

    const minX = -0.38;
    const maxX = 0.22;
    const xScale = (v) => padL + ((Math.max(minX, Math.min(maxX, v)) - minX) / (maxX - minX)) * plotW;

    const svg = el("svg", {
      class: "figure-svg",
      viewBox: `0 0 ${W} ${H}`,
      role: "img",
      "aria-label":
        "Forest plot of package-clustered difference-in-differences contamination estimates and 95% confidence intervals for three full-panel Gemini models.",
    });

    const xZero = xScale(0);

    // Directional cues above plot
    svg.appendChild(
      el(
        "text",
        { x: xZero - 8, y: 16, "text-anchor": "end", class: "svg-tick" },
        "\u2190 Larger post-cutoff drop"
      )
    );
    svg.appendChild(
      el(
        "text",
        { x: xZero + 8, y: 16, "text-anchor": "start", class: "svg-tick" },
        "Memorization \u2192"
      )
    );
    svg.appendChild(
      el("text", { x: W - 4, y: 16, "text-anchor": "end", class: "svg-tick" }, "DiD [95% CI]")
    );

    // Gridlines at -30, -20, -10, 0, +10, +20 pp
    for (const pp of [-30, -20, -10, 0, 10, 20]) {
      const x = xScale(pp / 100);
      const isZero = pp === 0;
      svg.appendChild(
        el("line", {
          x1: x,
          y1: padT - 6,
          x2: x,
          y2: H - padB,
          stroke: isZero ? "var(--ink)" : "var(--rule-hairline)",
          "stroke-width": isZero ? 1.25 : 1,
          "stroke-dasharray": isZero ? "4 3" : null,
        })
      );
      svg.appendChild(
        el(
          "text",
          { x, y: H - padB + 16, "text-anchor": "middle", class: "svg-tick" },
          pp > 0 ? `+${pp}` : `${pp}`
        )
      );
    }

    // Bottom axis rule
    svg.appendChild(
      el("line", {
        x1: padL,
        y1: H - padB,
        x2: W - padR,
        y2: H - padB,
        stroke: "var(--ink)",
        "stroke-width": 1.1,
      })
    );
    svg.appendChild(
      el(
        "text",
        {
          x: padL + plotW / 2,
          y: H - 4,
          "text-anchor": "middle",
          class: "svg-axis-label",
        },
        "Difference-in-Differences \u0394 = Split C Drop \u2212 Split P Drop (percentage points)"
      )
    );

    didRows.forEach((d, idx) => {
      const y = padT + idx * rowH + rowH / 2 - 2;
      const xEst = xScale(d.did);
      const xLo = xScale(d.ci_low);
      const xHi = xScale(d.ci_high);

      const g = el("g", {
        "aria-label": `${d.model}: DiD ${fmtPp(d.did, true)}, 95% CI [${(d.ci_low * 100).toFixed(1)}, ${(d.ci_high * 100).toFixed(1)}] pp`,
      });

      // Model name + Split C vs P drop sublabel
      g.appendChild(
        el("text", { x: padL - 12, y: y - 4, "text-anchor": "end", class: "svg-data-label" }, d.model)
      );
      if (d.c_drop !== null && d.p_drop !== null) {
        g.appendChild(
          el(
            "text",
            { x: padL - 12, y: y + 14, "text-anchor": "end", class: "svg-tick" },
            `C: ${(d.c_drop * 100).toFixed(1)} \u00b7 P: ${(d.p_drop * 100).toFixed(1)} pp`
          )
        );
      }

      // Horizontal 95% CI whisker + end-caps
      g.appendChild(
        el("line", {
          x1: xLo,
          y1: y,
          x2: xHi,
          y2: y,
          stroke: "var(--accent)",
          "stroke-width": 1.75,
        })
      );
      g.appendChild(
        el("line", {
          x1: xLo,
          y1: y - 5,
          x2: xLo,
          y2: y + 5,
          stroke: "var(--accent)",
          "stroke-width": 1.25,
        })
      );
      g.appendChild(
        el("line", {
          x1: xHi,
          y1: y - 5,
          x2: xHi,
          y2: y + 5,
          stroke: "var(--accent)",
          "stroke-width": 1.25,
        })
      );

      // Square point estimate
      g.appendChild(
        el("rect", {
          x: xEst - 4.5,
          y: y - 4.5,
          width: 9,
          height: 9,
          fill: "var(--accent)",
        })
      );

      // Right-hand tabular numeric readout
      const ciStr = `[${(d.ci_low * 100).toFixed(1)}, ${d.ci_high > 0 ? "+" : ""}${(d.ci_high * 100).toFixed(1)}]`;
      g.appendChild(
        el(
          "text",
          { x: W - 4, y: y - 4, "text-anchor": "end", class: "svg-data-label" },
          fmtPp(d.did, true)
        )
      );
      g.appendChild(
        el("text", { x: W - 4, y: y + 15, "text-anchor": "end", class: "svg-tick" }, ciStr)
      );

      g.appendChild(
        el("rect", {
          x: 0,
          y: y - rowH / 2 + 2,
          width: W,
          height: rowH,
          fill: "transparent",
        })
      );

      bindTooltip(g, `${d.model} \u00b7 Contamination DiD`, [
        ["DiD (\u0394)", fmtPp(d.did, true)],
        ["95% Clustered CI", `${ciStr} pp`],
        ["Split C Drop", d.c_drop !== null ? `${(d.c_drop * 100).toFixed(1)} pp (n=${d.n_c})` : "\u2014"],
        ["Split P Drop", d.p_drop !== null ? `${(d.p_drop * 100).toFixed(1)} pp (n=${d.n_p})` : "\u2014"],
      ]);

      svg.appendChild(g);
    });

    container.innerHTML = "";
    container.appendChild(svg);
  }

  /* ---------- Table 2 Companion: Sequential Stopping & 5-Fold CV Router ---------- */

  function renderEfficiencyPanel(summary) {
    const container = document.getElementById("efficiency-panel");
    if (!container) return;

    const seq = summary && summary.sequential_comparisons ? summary.sequential_comparisons : null;
    const router = summary && summary.router ? summary.router : null;

    let html = "";

    if (seq) {
      const picked = SEQUENTIAL_HIGHLIGHT_KEYS.filter((k) => seq[k]).map((k) => {
        const [a, b] = k.split("_vs_");
        const rec = seq[k];
        const winner = rec.winner === "B" ? shortModel(b) : shortModel(a);
        const loser = rec.winner === "B" ? shortModel(a) : shortModel(b);
        return {
          pair: `${winner} > ${loser}`,
          stopped: `${rec.stopped_at} / ${rec.n_total}`,
          saved: `${(rec.api_calls_saved_fraction * 100).toFixed(1)}%`,
        };
      });

      if (picked.length > 0) {
        html += `<table class="compact-booktabs" aria-label="Anytime-valid sequential early stopping savings">
          <thead>
            <tr>
              <th scope="col">Pairwise Separation (<span class="math-sym">&alpha;</span> = 0.05)</th>
              <th scope="col" data-numeric="true">Stopped</th>
              <th scope="col" data-numeric="true">Saved</th>
            </tr>
          </thead>
          <tbody>
            ${picked
              .map(
                (p) => `<tr>
                  <td class="mono">${escapeHtml(p.pair)}</td>
                  <td data-numeric="true">${escapeHtml(p.stopped)}</td>
                  <td data-numeric="true" class="gap-emphasis">${escapeHtml(p.saved)}</td>
                </tr>`
              )
              .join("")}
          </tbody>
        </table>`;
      }
    }

    if (router) {
      const counts = router.model_selection_counts || {};
      const splitStr = Object.entries(counts)
        .sort((a, b) => b[1] - a[1])
        .map(([m, c]) => `${shortModel(m)}: ${c}`)
        .join(" \u00b7 ");

      html += `<div class="router-ledger">
        <p class="subpanel-title" style="border-bottom:none;margin-bottom:var(--s-2);padding-bottom:0;">
          5-Fold Package-Grouped CV Ridge Router (<span class="math-sym">&epsilon;</span> = ${router.epsilon})
        </p>
        <dl class="router-stats-dl">
          <dt>Router Mean Kill Rate</dt>
          <dd>${fmtPct(router.router_mean_score)} (vs. ${fmtPct(router.best_single_model_score)} ${escapeHtml(shortModel(router.best_single_model))})</dd>
          <dt>Evaluation Spend Saved</dt>
          <dd>${fmtPct(router.cost_savings_fraction)} (${fmtUsd(router.router_total_cost_usd)} vs. ${fmtUsd(router.best_single_total_cost_usd)})</dd>
          <dt>Task Allocation (n = 281)</dt>
          <dd>${escapeHtml(splitStr)}</dd>
        </dl>
      </div>`;
    }

    container.innerHTML =
      html || `<p class="mono" style="color:var(--ink-muted)">Efficiency summary unavailable.</p>`;
  }

  /* ---------- Figure 4: Test-Time Compute Scaling (3 x 3 Matrix & Trajectories) ---------- */

  function renderFigure4(summary) {
    const svgContainer = document.getElementById("fig4-container");
    const tableContainer = document.getElementById("thinking-matrix-panel");
    const ts = summary && summary.thinking_scaling ? summary.thinking_scaling : null;
    if (!ts || !Array.isArray(ts.rows) || ts.rows.length === 0) return;

    // Panel A: Connected Cost-Quality Trajectories SVG
    if (svgContainer) {
      const W = 560;
      const H = 350;
      const padL = 56;
      const padR = 30;
      const padT = 36;
      const padB = 48;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;

      const minCost = 1.2;
      const maxCost = 12.0;
      const minY = 0.55;
      const maxY = 0.90;
      const logMin = Math.log10(minCost);
      const logMax = Math.log10(maxCost);

      const xScale = (c) => padL + ((Math.log10(Math.max(c, minCost)) - logMin) / (logMax - logMin)) * plotW;
      const yScale = (k) => padT + ((maxY - k) / (maxY - minY)) * plotH;

      const svg = el("svg", {
        class: "figure-svg",
        viewBox: `0 0 ${W} ${H}`,
        role: "img",
        "aria-label":
          "Connected cost-quality trajectories for gemini-helium, gemini-4-hydrogen, and gemini-4-neon across low, medium, and high thinking effort on 90 matched Split P tasks.",
      });

      // Horizontal Y gridlines (60%..90%)
      for (const pct of [60, 70, 80, 90]) {
        const y = yScale(pct / 100);
        svg.appendChild(
          el("line", { x1: padL, y1: y, x2: W - padR, y2: y, stroke: "var(--rule-hairline)", "stroke-width": 1 })
        );
        svg.appendChild(
          el("text", { x: padL - 9, y: y + 4, "text-anchor": "end", class: "svg-tick" }, `${pct}%`)
        );
      }

      // Vertical log-X ticks
      for (const tick of [1.5, 2.0, 3.0, 5.0, 10.0]) {
        const x = xScale(tick);
        svg.appendChild(
          el("line", {
            x1: x,
            y1: padT,
            x2: x,
            y2: H - padB,
            stroke: "var(--rule-hairline)",
            "stroke-width": 1,
            "stroke-dasharray": "2 3",
          })
        );
        svg.appendChild(
          el("text", { x, y: H - padB + 17, "text-anchor": "middle", class: "svg-tick" }, `$${tick.toFixed(tick >= 10 ? 0 : 2)}`)
        );
      }

      // Axes
      svg.appendChild(
        el("line", { x1: padL, y1: H - padB, x2: W - padR, y2: H - padB, stroke: "var(--ink)", "stroke-width": 1.2 })
      );
      svg.appendChild(
        el("line", { x1: padL, y1: padT, x2: padL, y2: H - padB, stroke: "var(--ink)", "stroke-width": 1.2 })
      );
      svg.appendChild(
        el(
          "text",
          { x: padL + plotW / 2, y: H - 8, "text-anchor": "middle", class: "svg-axis-label" },
          "Batch API Cost per 100 Tasks (USD, log scale)"
        )
      );
      svg.appendChild(
        el(
          "text",
          {
            x: 15,
            y: padT + plotH / 2,
            "text-anchor": "middle",
            transform: `rotate(-90 15 ${padT + plotH / 2})`,
            class: "svg-axis-label",
          },
          "Matched Kill Rate (%, n = 90)"
        )
      );

      // Model series styling (anti-slop editorial encoding: accent solid, ink dashed, muted dotted)
      const SERIES = [
        {
          id: "gemini-helium",
          label: "helium",
          stroke: "var(--accent)",
          dash: null,
          shape: "circle",
          fill: "var(--accent)",
        },
        {
          id: "gemini-4-neon",
          label: "4-neon",
          stroke: "var(--ink)",
          dash: "5 3",
          shape: "square",
          fill: "var(--ink)",
        },
        {
          id: "gemini-4-hydrogen",
          label: "4-hydrogen",
          stroke: "var(--ink-muted)",
          dash: "2 2",
          shape: "hollow",
          fill: "var(--bg-paper)",
        },
      ];

      // Compact top inline key
      const keyG = el("g", { transform: `translate(${padL + 6}, 16)` });
      SERIES.forEach((s, i) => {
        const ox = i * 150;
        keyG.appendChild(
          el("line", {
            x1: ox,
            y1: 0,
            x2: ox + 20,
            y2: 0,
            stroke: s.stroke,
            "stroke-width": 1.8,
            "stroke-dasharray": s.dash,
          })
        );
        if (s.shape === "square") {
          keyG.appendChild(el("rect", { x: ox + 7, y: -3.5, width: 7, height: 7, fill: s.fill }));
        } else {
          keyG.appendChild(
            el("circle", {
              cx: ox + 10,
              cy: 0,
              r: 3.8,
              fill: s.fill,
              stroke: s.stroke,
              "stroke-width": 1.6,
            })
          );
        }
        keyG.appendChild(el("text", { x: ox + 26, y: 4, class: "svg-tick" }, s.label));
      });
      svg.appendChild(keyG);

      // Deterministic non-overlapping point label offsets
      const PT_OFFSETS = {
        "gemini-helium:low": { dx: 0, dy: -12, anchor: "middle" },
        "gemini-helium:medium": { dx: 8, dy: -12, anchor: "start" },
        "gemini-helium:high": { dx: -8, dy: -12, anchor: "end" },
        "gemini-4-neon:low": { dx: 0, dy: -12, anchor: "middle" },
        "gemini-4-neon:medium": { dx: 4, dy: -14, anchor: "middle" },
        "gemini-4-neon:high": { dx: 0, dy: 18, anchor: "end" },
        "gemini-4-hydrogen:low": { dx: 0, dy: 18, anchor: "middle" },
        "gemini-4-hydrogen:medium": { dx: 0, dy: 18, anchor: "middle" },
        "gemini-4-hydrogen:high": { dx: -6, dy: 18, anchor: "end" },
      };

      const LEVEL_SHORT = { low: "low", medium: "med", high: "high" };

      for (const s of SERIES) {
        const pts = ts.rows
          .filter((r) => r.base_model === s.id)
          .sort((a, b) => (a.level_rank || 0) - (b.level_rank || 0));
        if (pts.length === 0) continue;

        // Connecting trajectory polyline
        const polyPts = pts
          .map((r) => `${xScale(r.cost_per_100_tasks_usd).toFixed(1)},${yScale(r.kill_rate).toFixed(1)}`)
          .join(" ");
        svg.appendChild(
          el("polyline", {
            points: polyPts,
            fill: "none",
            stroke: s.stroke,
            "stroke-width": 1.75,
            "stroke-dasharray": s.dash,
          })
        );

        for (const r of pts) {
          const cx = xScale(r.cost_per_100_tasks_usd);
          const cy = yScale(r.kill_rate);
          const g = el("g", {
            "aria-label": `${r.base_model} (${r.thinking_level}): ${fmtPct(r.kill_rate)} kill rate at ${fmtUsd(r.cost_per_100_tasks_usd)} per 100 tasks`,
          });

          // Subtle vertical CI bar
          const yLo = yScale(Math.max(minY, r.ci_low));
          const yHi = yScale(Math.min(maxY, r.ci_high));
          g.appendChild(
            el("line", {
              x1: cx,
              y1: yHi,
              x2: cx,
              y2: yLo,
              stroke: s.stroke,
              "stroke-width": 1,
              opacity: "0.35",
            })
          );

          // Invisible hit target + marker
          g.appendChild(el("circle", { cx, cy, r: 12, fill: "transparent" }));
          if (s.shape === "square") {
            g.appendChild(
              el("rect", {
                x: cx - 4.2,
                y: cy - 4.2,
                width: 8.4,
                height: 8.4,
                fill: s.fill,
                stroke: s.stroke,
                "stroke-width": 1.2,
              })
            );
          } else {
            g.appendChild(
              el("circle", {
                cx,
                cy,
                r: 4.5,
                fill: s.fill,
                stroke: s.stroke,
                "stroke-width": 1.7,
              })
            );
          }

          const off = PT_OFFSETS[`${r.base_model}:${r.thinking_level}`] || { dx: 0, dy: -10, anchor: "middle" };
          const shortLvl = LEVEL_SHORT[r.thinking_level] || r.thinking_level;
          g.appendChild(
            el(
              "text",
              {
                x: cx + off.dx,
                y: cy + off.dy,
                "text-anchor": off.anchor,
                class: s.id === "gemini-helium" ? "svg-data-label-accent" : "svg-data-label-muted",
              },
              `${shortLvl} ${(r.kill_rate * 100).toFixed(1)}%`
            )
          );

          bindTooltip(g, `${r.base_model} @ ${r.thinking_level}`, [
            ["Matched Kill Rate", `${fmtPct(r.kill_rate)} [${(r.ci_low * 100).toFixed(1)}, ${(r.ci_high * 100).toFixed(1)}]`],
            ["Validity Rate", `${fmtPct(r.validity_rate)} (${r.n_valid}/${r.n_matched})`],
            ["Valid Kill Rate", fmtPct(r.valid_kill_rate)],
            ["Valid Cov\u2013Mut Gap", `+${(r.valid_coverage_mutation_gap * 100).toFixed(1)} pp`],
            ["Avg Thoughts", `${fmtInt(Math.round(r.avg_thoughts_tokens || 0))} tok`],
            ["Batch Cost / 100", fmtUsd(r.cost_per_100_tasks_usd)],
          ]);

          svg.appendChild(g);
        }
      }

      svgContainer.innerHTML = "";
      svgContainer.appendChild(svg);
    }

    // Panel B: Crisp booktabs 3x3 Thinking-Effort Matrix
    if (tableContainer) {
      const modelOrder = ["gemini-4-neon", "gemini-helium", "gemini-4-hydrogen"];
      const ordered = [...ts.rows].sort((a, b) => {
        const ia = modelOrder.indexOf(a.base_model);
        const ib = modelOrder.indexOf(b.base_model);
        return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib) || (a.level_rank || 0) - (b.level_rank || 0);
      });

      const rowsHtml = ordered
        .map((r) => {
          const isLow = r.thinking_level === "low";
          const tightGap = r.valid_coverage_mutation_gap <= 0.03;
          return `<tr>
            <td class="mono">${escapeHtml(shortModel(r.base_model))}</td>
            <td class="mono">${escapeHtml(r.thinking_level === "medium" ? "med" : r.thinking_level)}</td>
            <td data-numeric="true">${fmtInt(Math.round(r.avg_thoughts_tokens || 0))}</td>
            <td data-numeric="true"${isLow ? ' class="gap-emphasis"' : ""}>${fmtPct(r.kill_rate)}</td>
            <td data-numeric="true">${fmtPct(r.validity_rate)}</td>
            <td data-numeric="true"${tightGap ? ' class="gap-emphasis"' : ""}>+${(r.valid_coverage_mutation_gap * 100).toFixed(1)} pp</td>
            <td data-numeric="true">${fmtUsd(r.cost_per_100_tasks_usd)}</td>
          </tr>`;
        })
        .join("");

      tableContainer.innerHTML = `<table class="compact-booktabs" aria-label="Matched 3 by 3 thinking-effort scaling matrix">
        <thead>
          <tr>
            <th scope="col">Model</th>
            <th scope="col">Think</th>
            <th scope="col" data-numeric="true">Thoughts</th>
            <th scope="col" data-numeric="true">Kill</th>
            <th scope="col" data-numeric="true">Valid</th>
            <th scope="col" data-numeric="true">Gap</th>
            <th scope="col" data-numeric="true">$/100</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>`;
    }
  }

  /* ---------- Figure 5: Exhaustive FOM vs SOM & Dynamic Subsumption ---------- */

  function renderFigure5(summary) {
    const svgContainer = document.getElementById("fig5-container");
    const ledgerContainer = document.getElementById("exhaustive-ledger-panel");
    const ex = summary && summary.exhaustive_study ? summary.exhaustive_study : null;
    if (!ex || !Array.isArray(ex.per_model) || ex.per_model.length === 0) return;

    // Panel A: Horizontal dumbbell comparing Exhaustive FOM vs Coupled SOM kill rates
    if (svgContainer) {
      const rows = [...ex.per_model].sort(
        (a, b) => b.exhaustive_fom_kill_rate - a.exhaustive_fom_kill_rate
      );
      const W = 560;
      const rowH = 25;
      const padL = 172;
      const padR = 64;
      const padT = 36;
      const padB = 38;
      const H = padT + rows.length * rowH + padB;
      const plotW = W - padL - padR;

      const minX = 0.80;
      const maxX = 1.00;
      const xScale = (v) => padL + ((Math.max(minX, Math.min(maxX, v)) - minX) / (maxX - minX)) * plotW;

      const svg = el("svg", {
        class: "figure-svg",
        viewBox: `0 0 ${W} ${H}`,
        role: "img",
        "aria-label":
          "Horizontal dumbbell chart comparing exhaustive first-order mutation kill rate and coupled second-order mutation kill rate across all 15 model configurations.",
      });

      // Inline key
      const keyG = el("g", { transform: `translate(${padL}, 14)` });
      keyG.appendChild(
        el("circle", {
          cx: 0,
          cy: 0,
          r: 3.8,
          fill: "var(--bg-paper)",
          stroke: "var(--ink)",
          "stroke-width": 1.6,
        })
      );
      keyG.appendChild(el("text", { x: 9, y: 4, class: "svg-tick" }, "Exhaustive FOM"));
      keyG.appendChild(el("circle", { cx: 132, cy: 0, r: 3.8, fill: "var(--accent)" }));
      keyG.appendChild(el("text", { x: 141, y: 4, class: "svg-tick" }, "Coupled SOM"));
      svg.appendChild(keyG);

      svg.appendChild(
        el("text", { x: W - 4, y: 18, "text-anchor": "end", class: "svg-tick" }, "FOM")
      );

      for (const pct of [80, 85, 90, 95, 100]) {
        const x = xScale(pct / 100);
        svg.appendChild(
          el("line", {
            x1: x,
            y1: padT - 4,
            x2: x,
            y2: H - padB,
            stroke: "var(--rule-hairline)",
            "stroke-width": 1,
          })
        );
        svg.appendChild(
          el("text", { x, y: H - padB + 16, "text-anchor": "middle", class: "svg-tick" }, `${pct}%`)
        );
      }

      svg.appendChild(
        el("line", {
          x1: padL,
          y1: H - padB,
          x2: W - padR,
          y2: H - padB,
          stroke: "var(--ink)",
          "stroke-width": 1.1,
        })
      );
      svg.appendChild(
        el(
          "text",
          { x: padL + plotW / 2, y: H - 4, "text-anchor": "middle", class: "svg-axis-label" },
          `Kill Rate (%, \u03c1 = ${Number(ex.sampled_vs_exhaustive_spearman_rho).toFixed(3)}, r = ${Number(ex.sampled_vs_exhaustive_pearson_r).toFixed(4)}, MAE = ${(Number(ex.sampled_vs_exhaustive_mae) * 100).toFixed(2)} pp)`
        )
      );

      rows.forEach((r, idx) => {
        const y = padT + idx * rowH + rowH / 2;
        const xFom = xScale(r.exhaustive_fom_kill_rate);
        const xSom = xScale(r.second_order_kill_rate);
        const topTier = r.exhaustive_fom_kill_rate >= 0.94;

        const g = el("g", {
          "aria-label": `${r.model}: ${fmtPct(r.exhaustive_fom_kill_rate)} exhaustive FOM, ${fmtPct(r.second_order_kill_rate)} coupled SOM`,
        });

        g.appendChild(
          el("line", {
            x1: padL,
            y1: y,
            x2: W - padR,
            y2: y,
            stroke: "var(--rule-hairline)",
            "stroke-width": 0.7,
            "stroke-dasharray": "1 3",
          })
        );

        g.appendChild(
          el(
            "text",
            {
              x: padL - 10,
              y: y + 4,
              "text-anchor": "end",
              class: topTier ? "svg-data-label" : "svg-data-label-muted",
            },
            shortModel(r.model)
          )
        );

        g.appendChild(
          el("line", {
            x1: xFom,
            y1: y,
            x2: xSom,
            y2: y,
            stroke: "var(--ink-muted)",
            "stroke-width": 1.4,
          })
        );

        g.appendChild(
          el("circle", {
            cx: xFom,
            cy: y,
            r: 3.8,
            fill: "var(--bg-paper)",
            stroke: "var(--ink)",
            "stroke-width": 1.5,
          })
        );

        g.appendChild(
          el("circle", {
            cx: xSom,
            cy: y,
            r: 3.8,
            fill: "var(--accent)",
          })
        );

        g.appendChild(
          el(
            "text",
            {
              x: W - 4,
              y: y + 4,
              "text-anchor": "end",
              class: topTier ? "svg-data-label-accent" : "svg-data-label-muted",
            },
            fmtPct(r.exhaustive_fom_kill_rate)
          )
        );

        g.appendChild(
          el("rect", {
            x: 0,
            y: y - rowH / 2,
            width: W,
            height: rowH,
            fill: "transparent",
          })
        );

        const deltaPp =
          r.delta_exhaustive_minus_sampled !== null && r.delta_exhaustive_minus_sampled !== undefined
            ? `${r.delta_exhaustive_minus_sampled >= 0 ? "+" : ""}${(r.delta_exhaustive_minus_sampled * 100).toFixed(2)} pp`
            : "\u2014";

        bindTooltip(g, `${r.model} \u00b7 Exhaustive Study`, [
          ["Valid Suites", fmtInt(r.n_valid_suites)],
          ["Sampled FOM Kill", r.sampled_valid_kill_rate != null ? fmtPct(r.sampled_valid_kill_rate, 2) : "\u2014"],
          ["Exhaustive FOM Kill", fmtPct(r.exhaustive_fom_kill_rate, 2)],
          ["Delta (Exh \u2212 Samp)", deltaPp],
          ["Coupled SOM Kill", fmtPct(r.second_order_kill_rate, 2)],
        ]);

        svg.appendChild(g);
      });

      svgContainer.innerHTML = "";
      svgContainer.appendChild(svg);
    }

    // Panel B: Subsumption Summary Ledger + Per-Operator Equivalent-Mutant Upper Bounds
    if (ledgerContainer) {
      const opBounds = ex.operator_equivalent_bounds || {};
      const opRows = Object.entries(opBounds)
        .map(([op, st]) => ({ op, ...st }))
        .sort((a, b) => b.equiv_upper_bound - a.equiv_upper_bound);

      const opHtml = opRows
        .map((r) => {
          const high = r.equiv_upper_bound >= 0.10;
          return `<tr>
            <td class="mono">${escapeHtml(r.op)}</td>
            <td>${escapeHtml(OPERATOR_LABELS[r.op] || r.op)}</td>
            <td data-numeric="true">${fmtInt(r.unkilled_foms)} / ${fmtInt(r.total_foms)}</td>
            <td data-numeric="true"${high ? ' class="gap-emphasis"' : ""}>${fmtPct(r.equiv_upper_bound)}</td>
          </tr>`;
        })
        .join("");

      ledgerContainer.innerHTML = `<div class="router-ledger" style="margin-top:0;border-top:none;padding-top:0;">
        <dl class="router-stats-dl">
          <dt>Exhaustive Executions</dt>
          <dd>${fmtInt(ex.total_mutant_executions)} (${fmtInt(ex.total_fom_executions)} FOM &middot; ${fmtInt(ex.total_som_executions)} SOM)</dd>
          <dt>Minimal Dominator Ratio</dt>
          <dd class="gap-emphasis">${fmtPct(ex.dominator_ratio, 2)} (${fmtInt(ex.minimal_dominators_total)} / ${fmtInt(ex.unique_foms_killed)} killed FOMs)</dd>
          <dt>Equiv. Mutant Upper Bound</dt>
          <dd>${fmtPct(ex.equivalent_mutant_upper_bound, 2)} (${fmtInt(ex.unique_foms_total - ex.unique_foms_killed)} / ${fmtInt(ex.unique_foms_total)} unkilled)</dd>
          <dt>SOM Fault Masking Rate</dt>
          <dd>${fmtPct(ex.som_fault_masking_rate, 2)} (0 / ${fmtInt(ex.som_both_parents_killed_pairs)} pairs)</dd>
        </dl>
      </div>
      <div style="margin-top:var(--s-4);">
        <p class="subpanel-title" style="border-bottom:none;margin-bottom:var(--s-2);padding-bottom:0;">
          Empirical Equivalent-Mutant Upper Bound by Operator
        </p>
        <table class="compact-booktabs" aria-label="Empirical equivalent-mutant upper bound by operator">
          <thead>
            <tr>
              <th scope="col">Op</th>
              <th scope="col">Class</th>
              <th scope="col" data-numeric="true">Unkilled / Total</th>
              <th scope="col" data-numeric="true">Upper Bound</th>
            </tr>
          </thead>
          <tbody>${opHtml}</tbody>
        </table>
      </div>`;
    }
  }

  /* ---------- Theme Toggle (Paper / Archival Dark) ---------- */

  function syncThemeButton() {
    const btn = document.getElementById("theme-toggle");
    if (!btn) return;
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    btn.setAttribute("aria-pressed", String(isDark));
    const lbl = btn.querySelector(".theme-label");
    if (lbl) lbl.textContent = isDark ? "Paper" : "Dark";
    btn.setAttribute("title", isDark ? "Switch to warm paper light mode" : "Switch to archival dark mode");
  }

  function bindThemeToggle() {
    syncThemeButton();
    const btn = document.getElementById("theme-toggle");
    if (btn) {
      btn.addEventListener("click", () => {
        const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", next);
        try {
          localStorage.setItem("mb-theme", next);
        } catch (_) {}
        syncThemeButton();
      });
    }
    if (window.matchMedia) {
      const mq = window.matchMedia("(prefers-color-scheme: dark)");
      mq.addEventListener("change", (evt) => {
        try {
          if (localStorage.getItem("mb-theme")) return;
        } catch (_) {}
        document.documentElement.setAttribute("data-theme", evt.matches ? "dark" : "light");
        syncThemeButton();
      });
    }
  }

  /* ---------- Interactive Wiring ---------- */

  function bindControls() {
    bindThemeToggle();
    document.querySelectorAll(".panel-toggle button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextPanel = btn.getAttribute("data-panel");
        if (!nextPanel || nextPanel === state.panel) return;
        state.panel = nextPanel;
        document.querySelectorAll(".panel-toggle button").forEach((b) => {
          b.setAttribute("aria-pressed", String(b === btn));
        });
        renderLeaderboardTable();
      });
    });

    document.querySelectorAll(".view-toggle button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextView = btn.getAttribute("data-view");
        if (!nextView || nextView === state.view) return;
        state.view = nextView;
        document.querySelectorAll(".view-toggle button").forEach((b) => {
          b.setAttribute("aria-pressed", String(b === btn));
        });
        renderLeaderboardTable();
      });
    });

    document.querySelectorAll("#leaderboard-table .sort-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-sort");
        if (!key) return;
        if (state.sortKey === key) {
          state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
        } else {
          state.sortKey = key;
          state.sortDir = key === "model" || key === "cost_per_100_tasks_usd" ? "asc" : "desc";
        }
        renderLeaderboardTable();
      });
    });

    const copyBtn = document.getElementById("copy-bibtex-btn");
    const bibtexEl = document.getElementById("bibtex-source");
    if (copyBtn && bibtexEl) {
      let timer = null;
      copyBtn.addEventListener("click", async () => {
        const text = bibtexEl.textContent || "";
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
          } else {
            const ta = document.createElement("textarea");
            ta.value = text;
            ta.style.position = "fixed";
            ta.style.opacity = "0";
            document.body.appendChild(ta);
            ta.select();
            document.execCommand("copy");
            document.body.removeChild(ta);
          }
          copyBtn.textContent = "Copied";
          copyBtn.setAttribute("data-copied", "true");
          if (timer) clearTimeout(timer);
          timer = setTimeout(() => {
            copyBtn.textContent = "Copy BibTeX";
            copyBtn.setAttribute("data-copied", "false");
          }, 2000);
        } catch {
          copyBtn.textContent = "Copy failed";
        }
      });
    }
  }

  async function init() {
    bindControls();
    try {
      const [lbResp, sumResp] = await Promise.all([
        fetch("./leaderboard.json"),
        fetch("./analysis_summary.json").catch(() => null),
      ]);
      if (!lbResp.ok) throw new Error(`HTTP ${lbResp.status} loading leaderboard.json`);
      const rows = await lbResp.json();
      const summary = sumResp && sumResp.ok ? await sumResp.json() : null;

      state.rows = Array.isArray(rows) ? rows : [];
      state.summary = summary;

      hydrateStudyLedger(state.rows, state.summary);
      renderLeaderboardTable();
      const mainRows = getMainPanelRows();
      renderFigure1(mainRows);
      renderFigure2a(mainRows);
      renderFigure2b(state.summary);
      renderFigure3(mainRows, state.summary);
      renderEfficiencyPanel(state.summary);
      renderFigure4(state.summary);
      renderFigure5(state.summary);
    } catch (err) {
      const tbody = document.getElementById("leaderboard-tbody");
      if (tbody) {
        tbody.innerHTML = `<tr><td colspan="7" class="mono">Failed to load benchmark data (${escapeHtml(err.message)}). Run <code>mb export</code> to generate site/leaderboard.json.</td></tr>`;
      }
    }
  }

  init();
})();
