/* Krikbuzz Live — Crisp Zero-Dependency Responsive SVG Analytics Charts
 * Strictly derived from real persisted match deliveries. Zero fabricated data.
 */
(function (global) {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  function el(tag, attrs = {}, text = "") {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      node.setAttribute(k, String(v));
    }
    if (text) node.textContent = text;
    return node;
  }

  function svgBase(w, h, ariaLabel) {
    return el("svg", {
      viewBox: `0 0 ${w} ${h}`,
      class: "chart-svg",
      role: "img",
      "aria-label": ariaLabel,
    });
  }

  function emptyState(container, msg) {
    const d = document.createElement("div");
    d.className = "chart-empty";
    d.textContent = msg;
    container.replaceChildren(d);
  }

  function runsPerOver(container, ball) {
    const totals = (ball && ball.overTotals) || [];
    if (!totals.length) return emptyState(container, "Waiting for completed deliveries…");
    const W = 420, H = 188, padL = 32, padR = 12, padT = 18, padB = 28;
    const innerW = W - padL - padR, innerH = H - padT - padB;
    const maxR = Math.max(12, ...totals.map((t) => t[1]));
    const slotW = innerW / Math.max(6, totals.length);
    const barW = Math.max(6, Math.min(26, slotW * 0.68));
    const svg = svgBase(W, H, "Runs per over bar chart");

    // Gridlines
    for (let g = 0; g <= 3; g++) {
      const val = Math.round((maxR * g) / 3);
      const y = padT + innerH - (val / maxR) * innerH;
      svg.append(el("line", { x1: padL, x2: W - padR, y1: y, y2: y, class: "chart-grid" }));
      svg.append(el("text", { x: padL - 6, y: y + 4, "text-anchor": "end", class: "chart-label" }, String(val)));
    }

    totals.forEach(([ov, runs, wkts], idx) => {
      const x = padL + idx * slotW + (slotW - barW) / 2;
      const bh = Math.max(2, (runs / maxR) * innerH);
      const y = padT + innerH - bh;
      const cls = ov <= 6 ? "bar-pp" : ov <= 15 ? "bar-mid" : "bar-death";
      const rect = el("rect", { x, y, width: barW, height: bh, rx: 4, class: `chart-bar ${cls}` });
      rect.append(el("title", {}, `Over ${ov}: ${runs} runs, ${wkts} wicket${wkts !== 1 ? "s" : ""}`));
      svg.append(rect);

      // Wicket markers stacked on top
      for (let wi = 0; wi < wkts; wi++) {
        svg.append(el("circle", { cx: x + barW / 2, cy: Math.max(padT - 5, y - 6 - wi * 8), r: 3.6, class: "chart-wkt-dot" }));
      }
      if (totals.length <= 12 || ov === 1 || ov % 2 === 0) {
        svg.append(el("text", { x: x + barW / 2, y: H - 10, "text-anchor": "middle", class: "chart-label" }, String(ov)));
      }
    });
    container.replaceChildren(svg);
  }

  function wormChart(container, ball) {
    const totals = (ball && ball.overTotals) || [];
    if (!totals.length) return emptyState(container, "No over progression yet.");
    const prevTotals = (ball.prevInnings && ball.prevInnings.overTotals) || [];
    const W = 420, H = 188, padL = 36, padR = 14, padT = 16, padB = 28;
    const innerW = W - padL - padR, innerH = H - padT - padB;

    const toCum = (arr) => {
      let sum = 0;
      return [{ ov: 0, runs: 0, wkts: 0 }, ...arr.map(([ov, r, w]) => {
        sum += r;
        return { ov, runs: sum, wkts: w };
      })];
    };
    const curPts = toCum(totals);
    const prevPts = prevTotals.length ? toCum(prevTotals) : [];
    const maxOv = Math.max(6, ...curPts.map((p) => p.ov), ...prevPts.map((p) => p.ov));
    const maxRuns = Math.max(40, ...curPts.map((p) => p.runs), ...prevPts.map((p) => p.runs));

    const sx = (ov) => padL + (ov / maxOv) * innerW;
    const sy = (runs) => padT + innerH - (runs / maxRuns) * innerH;
    const svg = svgBase(W, H, "Cumulative score worm chart");

    for (let g = 0; g <= 3; g++) {
      const val = Math.round((maxRuns * g) / 3);
      const y = sy(val);
      svg.append(el("line", { x1: padL, x2: W - padR, y1: y, y2: y, class: "chart-grid" }));
      svg.append(el("text", { x: padL - 6, y: y + 4, "text-anchor": "end", class: "chart-label" }, String(val)));
    }
    [0, Math.round(maxOv / 2), maxOv].forEach((ov) => {
      svg.append(el("text", { x: sx(ov), y: H - 10, "text-anchor": "middle", class: "chart-label" }, String(ov)));
    });

    if (prevPts.length > 1) {
      const d = prevPts.map((p, i) => `${i === 0 ? "M" : "L"}${sx(p.ov).toFixed(1)},${sy(p.runs).toFixed(1)}`).join(" ");
      svg.append(el("path", { d, fill: "none", class: "chart-line-prev" }));
    }
    if (curPts.length > 1) {
      const d = curPts.map((p, i) => `${i === 0 ? "M" : "L"}${sx(p.ov).toFixed(1)},${sy(p.runs).toFixed(1)}`).join(" ");
      const areaD = `${d} L${sx(curPts[curPts.length - 1].ov).toFixed(1)},${sy(0).toFixed(1)} L${sx(0).toFixed(1)},${sy(0).toFixed(1)} Z`;
      svg.append(el("path", { d: areaD, class: "chart-area-cur" }));
      svg.append(el("path", { d, fill: "none", class: "chart-line-cur" }));
      curPts.forEach((p) => {
        if (p.wkts > 0) {
          const c = el("circle", { cx: sx(p.ov), cy: sy(p.runs), r: 4, class: "chart-wkt-dot" });
          c.append(el("title", {}, `Over ${p.ov}: ${p.runs} (${p.wkts} wkt)`));
          svg.append(c);
        }
      });
    }
    container.replaceChildren(svg);
  }

  function runRateChart(container, ball) {
    const totals = (ball && ball.overTotals) || [];
    if (!totals.length) return emptyState(container, "No run-rate trend yet.");
    const W = 420, H = 180, padL = 34, padR = 14, padT = 16, padB = 26;
    const innerW = W - padL - padR, innerH = H - padT - padB;
    let cum = 0;
    const points = totals.map(([ov, r]) => {
      cum += r;
      return { ov, rr: +(cum / ov).toFixed(2) };
    });
    const target = ball.target;
    const rrrPts = [];
    if (target) {
      let c2 = 0;
      totals.forEach(([ov, r]) => {
        c2 += r;
        const left = Math.max(1, 20 - ov);
        if (ov < 20) rrrPts.push({ ov, rr: +(Math.max(0, target - c2) / left).toFixed(2) });
      });
    }
    const maxRR = Math.max(12, ...points.map((p) => p.rr), ...rrrPts.map((p) => p.rr));
    const maxOv = Math.max(6, ...points.map((p) => p.ov));
    const sx = (ov) => padL + ((ov - 1) / Math.max(1, maxOv - 1)) * innerW;
    const sy = (rr) => padT + innerH - (rr / maxRR) * innerH;
    const svg = svgBase(W, H, "Run rate progression chart");

    for (let g = 0; g <= 3; g++) {
      const val = +(maxRR * g / 3).toFixed(1);
      const y = sy(val);
      svg.append(el("line", { x1: padL, x2: W - padR, y1: y, y2: y, class: "chart-grid" }));
      svg.append(el("text", { x: padL - 6, y: y + 4, "text-anchor": "end", class: "chart-label" }, String(val)));
    }
    if (rrrPts.length > 1) {
      const d = rrrPts.map((p, i) => `${i === 0 ? "M" : "L"}${sx(p.ov).toFixed(1)},${sy(p.rr).toFixed(1)}`).join(" ");
      svg.append(el("path", { d, fill: "none", class: "chart-line-rrr" }));
    }
    const dCur = points.map((p, i) => `${i === 0 ? "M" : "L"}${sx(p.ov).toFixed(1)},${sy(p.rr).toFixed(1)}`).join(" ");
    svg.append(el("path", { d: dCur, fill: "none", class: "chart-line-cur" }));
    points.forEach((p) => {
      const dot = el("circle", { cx: sx(p.ov), cy: sy(p.rr), r: 3, class: "chart-pt" });
      dot.append(el("title", {}, `Over ${p.ov}: CRR ${p.rr}`));
      svg.append(dot);
    });
    container.replaceChildren(svg);
  }

  function momentumChart(container, ball) {
    const totals = (ball && ball.overTotals) || [];
    if (!totals.length) return emptyState(container, "No momentum history yet.");
    const baseline = ball.target ? ball.target / 20 : 8.0;
    const items = totals.map(([ov, r, w]) => ({
      ov,
      m: +((r - baseline) - w * 6.0).toFixed(1),
      r,
      w,
    }));
    const W = 420, H = 176, padL = 32, padR = 12, padT = 16, padB = 26;
    const innerW = W - padL - padR, innerH = H - padT - padB;
    const maxAbs = Math.max(8, ...items.map((x) => Math.abs(x.m)));
    const midY = padT + innerH / 2;
    const slotW = innerW / Math.max(6, items.length);
    const barW = Math.max(6, Math.min(24, slotW * 0.65));
    const svg = svgBase(W, H, "Match momentum index per over");

    svg.append(el("line", { x1: padL, x2: W - padR, y1: midY, y2: midY, class: "chart-zero" }));
    svg.append(el("text", { x: padL - 5, y: padT + 8, "text-anchor": "end", class: "chart-label" }, `+${Math.round(maxAbs)}`));
    svg.append(el("text", { x: padL - 5, y: midY + 4, "text-anchor": "end", class: "chart-label" }, "0"));
    svg.append(el("text", { x: padL - 5, y: padT + innerH, "text-anchor": "end", class: "chart-label" }, `-${Math.round(maxAbs)}`));

    items.forEach((it, idx) => {
      const x = padL + idx * slotW + (slotW - barW) / 2;
      const h = (Math.abs(it.m) / maxAbs) * (innerH / 2 - 2);
      const y = it.m >= 0 ? midY - h : midY;
      const rect = el("rect", {
        x,
        y,
        width: barW,
        height: Math.max(2, h),
        rx: 3,
        class: it.m >= 0 ? "chart-mom-pos" : "chart-mom-neg",
      });
      rect.append(el("title", {}, `Over ${it.ov}: Momentum ${it.m >= 0 ? "+" : ""}${it.m} (${it.r}r, ${it.w}w)`));
      svg.append(rect);
      if (items.length <= 12 || it.ov % 2 === 0) {
        svg.append(el("text", { x: x + barW / 2, y: H - 9, "text-anchor": "middle", class: "chart-label" }, String(it.ov)));
      }
    });
    container.replaceChildren(svg);
  }

  function wicketTimeline(container, ball) {
    const fow = (ball && ball.fow) || [];
    if (!fow.length) return emptyState(container, "No wickets have fallen yet.");
    const wrap = document.createElement("div");
    wrap.className = "fow-timeline";
    fow.forEach((w) => {
      const pill = document.createElement("div");
      pill.className = "fow-node";
      const badge = document.createElement("span");
      badge.className = "fow-badge";
      badge.textContent = `W${w.wicket}`;
      const info = document.createElement("div");
      const top = document.createElement("strong");
      top.textContent = `${w.score}/${w.wicket} (${w.overs} ov)`;
      const sub = document.createElement("small");
      sub.textContent = `${w.batter} · ${w.dismissal}`;
      info.append(top, sub);
      pill.append(badge, info);
      wrap.append(pill);
    });
    container.replaceChildren(wrap);
  }

  function boundaryBreakdown(container, ball, inningsBalls) {
    const currentInn = (ball && ball.innings) || 1;
    const list = (inningsBalls || []).filter((x) => x.innings === currentInn);
    if (!list.length) {
      // Derive from batterStats + extras if full ball history wasn't loaded
      const bs = Object.values((ball && ball.batterStats) || {});
      const fours = bs.reduce((a, b) => a + (b.fours || 0), 0);
      const sixes = bs.reduce((a, b) => a + (b.sixes || 0), 0);
      const ex = (ball && ball.extras && ball.extras.total) || 0;
      const runTotal = (ball && ball.runs) || 0;
      const other = Math.max(0, runTotal - fours * 4 - sixes * 6 - ex);
      return renderStackedBar(container, [
        { label: "4s", value: fours * 4, count: `${fours}x4`, cls: "seg-4" },
        { label: "6s", value: sixes * 6, count: `${sixes}x6`, cls: "seg-6" },
        { label: "1s-3s", value: other, count: `${other}r`, cls: "seg-run" },
        { label: "Extras", value: ex, count: `${ex}r`, cls: "seg-ex" },
      ]);
    }
    let dots = 0, ones = 0, twos = 0, fours = 0, sixes = 0, extras = 0;
    list.forEach((b) => {
      if (b.isExtra || b.event === "Wd" || String(b.event).startsWith("Nb") || b.event === "Lb1" || b.event === "B1") extras += b.extraRuns || 1;
      if (b.event === 0) dots += 1;
      else if (b.event === 1 || b.event === 2 || b.event === 3) ones += b.batRuns || b.event;
      else if (b.event === 4 || b.event === "Nb+4") fours += 4;
      else if (b.event === 6) sixes += 6;
    });
    renderStackedBar(container, [
      { label: "4s", value: fours, count: `${fours / 4}x4`, cls: "seg-4" },
      { label: "6s", value: sixes, count: `${sixes / 6}x6`, cls: "seg-6" },
      { label: "1s-3s", value: ones, count: `${ones}r`, cls: "seg-run" },
      { label: "Extras", value: extras, count: `${extras}r`, cls: "seg-ex" },
    ], `${dots} dot balls recorded in current sample`);
  }

  function renderStackedBar(container, segments, note = "") {
    const total = Math.max(1, segments.reduce((a, s) => a + s.value, 0));
    const wrap = document.createElement("div");
    wrap.className = "dist-wrap";
    const bar = document.createElement("div");
    bar.className = "dist-bar";
    const legend = document.createElement("div");
    legend.className = "dist-legend";
    segments.forEach((seg) => {
      if (seg.value > 0) {
        const piece = document.createElement("div");
        piece.className = `dist-seg ${seg.cls}`;
        piece.style.width = `${((seg.value / total) * 100).toFixed(1)}%`;
        piece.title = `${seg.label}: ${seg.value} runs (${seg.count})`;
        bar.append(piece);
      }
      const item = document.createElement("span");
      item.className = "dist-item";
      const sw = document.createElement("i");
      sw.className = seg.cls;
      item.append(sw, document.createTextNode(`${seg.label}: ${seg.count}`));
      legend.append(item);
    });
    wrap.append(bar, legend);
    if (note) {
      const cap = document.createElement("small");
      cap.className = "chart-note";
      cap.textContent = note;
      wrap.append(cap);
    }
    container.replaceChildren(wrap);
  }

  function batterBars(container, ball) {
    const list = Object.values((ball && ball.batterStats) || {})
      .sort((a, b) => b.runs - a.runs || a.balls - b.balls)
      .slice(0, 6);
    if (!list.length) return emptyState(container, "No batting data yet.");
    const maxR = Math.max(10, ...list.map((b) => b.runs));
    const wrap = document.createElement("div");
    wrap.className = "hbar-list";
    list.forEach((b) => {
      const row = document.createElement("div");
      row.className = "hbar-row";
      const name = document.createElement("span");
      name.className = "hbar-label";
      name.textContent = b.name + (b.out ? "" : "*");
      const track = document.createElement("div");
      track.className = "hbar-track";
      const fill = document.createElement("div");
      fill.className = `hbar-fill ${b.out ? "hbar-muted" : ""}`;
      fill.style.width = `${Math.max(2, (b.runs / maxR) * 100).toFixed(1)}%`;
      track.append(fill);
      const val = document.createElement("span");
      val.className = "hbar-val";
      val.textContent = `${b.runs} (${b.balls}) · SR ${b.sr}`;
      row.append(name, track, val);
      wrap.append(row);
    });
    container.replaceChildren(wrap);
  }

  function partnershipBars(container, ball) {
    const all = [...((ball && ball.partnerships) || [])];
    if (ball && ball.partnership && (ball.partnership.runs > 0 || ball.partnership.balls > 0)) {
      all.push({ ...ball.partnership, active: true });
    }
    if (!all.length) return emptyState(container, "No partnership data yet.");
    const maxR = Math.max(10, ...all.map((p) => p.runs));
    const wrap = document.createElement("div");
    wrap.className = "hbar-list";
    all.slice(-6).forEach((p) => {
      const row = document.createElement("div");
      row.className = "hbar-row";
      const name = document.createElement("span");
      name.className = "hbar-label";
      name.textContent = (p.batters || []).join(" / ");
      const track = document.createElement("div");
      track.className = "hbar-track";
      const fill = document.createElement("div");
      fill.className = `hbar-fill ${p.active ? "hbar-lime" : "hbar-muted"}`;
      fill.style.width = `${Math.max(2, (p.runs / maxR) * 100).toFixed(1)}%`;
      track.append(fill);
      const val = document.createElement("span");
      val.className = "hbar-val";
      val.textContent = `${p.runs} (${p.balls})`;
      row.append(name, track, val);
      wrap.append(row);
    });
    container.replaceChildren(wrap);
  }

  global.KrikbuzzCharts = {
    runsPerOver,
    wormChart,
    runRateChart,
    momentumChart,
    wicketTimeline,
    boundaryBreakdown,
    batterBars,
    partnershipBars,
  };
})(window);
