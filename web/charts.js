/* Each SVG is derived from the active snapshot. No interpolation across missing steps. */
window.CKCharts = (() => {
  "use strict";

  const finite = Number.isFinite;
  const fmt = (v, places = 2) => finite(v) ? String(Number(v.toFixed(places))) : "—";
  const colors = ["#087a60", "#6665c7", "#bb7111", "#3270a4"];
  const width = 670;
  const height = 289;
  const box = { left: 65, top: 35, right: width - 24, bottom: height - 49 };
  const between = (from, to, steps) => Array.from(
    { length: steps + 1 }, (_, i) => from + (to - from) * i / steps
  );

  function svg(title, body) {
    return `<svg role="img" aria-label="${title}" class="plot" viewBox="0 0 ${width} ${height}">
      <title>${title}</title>${body}
    </svg>`;
  }

  function frame({ xmin, xmax, ymin, ymax, xlabel, ylabel, ticks = null }) {
    const x = value => box.left + (box.right - box.left) * (value - xmin) / (xmax - xmin || 1);
    const y = value => box.bottom - (box.bottom - box.top) * (value - ymin) / (ymax - ymin || 1);
    const labels = ticks || between(xmin, xmax, 5);
    const xLabels = labels.map(value => `
      <text x="${x(value)}" y="${box.bottom + 21}" text-anchor="middle">${fmt(value)}</text>`).join("");
    const yLabels = between(ymin, ymax, 4).map(value => `
      <line x1="${box.left}" x2="${box.right}" y1="${y(value)}" y2="${y(value)}" stroke="#dce6e2" stroke-dasharray="3 4" />
      <text x="${box.left - 12}" y="${y(value) + 4}" text-anchor="end">${fmt(value, 3)}</text>`).join("");
    const base = `<g fill="#657872" font-size="13">
      <text x="${box.left}" y="16">${ylabel}</text>
      <text x="${(box.left + box.right) / 2}" y="${height - 4}" text-anchor="middle">${xlabel}</text>
      ${xLabels}${yLabels}
      <path d="M${box.left} ${box.top}V${box.bottom}H${box.right}" fill="none" stroke="#a6bdb5" />
    </g>`;
    return { x, y, base };
  }

  function line(coords, color) {
    const d = coords.map(([x, y], index) => `${index ? "L" : "M"}${x.toFixed(2)} ${y.toFixed(2)}`).join(" ");
    return `<path d="${d}" fill="none" stroke="${color}" stroke-width="3" stroke-linejoin="round" stroke-linecap="round" />`;
  }

  function mark(x, y, color, label, radius = 5) {
    return `<circle cx="${x}" cy="${y}" r="${radius}" fill="${color}" stroke="white" stroke-width="2">
      <title>${label}</title></circle>`;
  }

  function force(job, protocol) {
    const points = job.points.filter(p => finite(p.force_nN) && finite(p.strain) && finite(p.step));
    if (!points.length) return '<p class="empty">没有可绘制的拉伸点。</p>';
    const forces = points.map(p => p.force_nN);
    const bound = protocol.increment * protocol.steps * 100;
    const { x, y, base } = frame({
      xmin: 0,
      xmax: Math.max(finite(bound) ? bound : 0, ...points.map(p => p.strain * 100), 0.01),
      ymin: Math.min(0, ...forces) * 1.1,
      ymax: Math.max(0.01, ...forces) * 1.15,
      xlabel: "应变 / %",
      ylabel: "拉力 / nN"
    });
    const accepted = job.status === "accepted";
    const color = accepted ? colors[0] : "#a17449";
    const segments = [];
    let prev = null;
    for (const p of points) {
      if (prev === null || p.step !== prev + 1) segments.push([]);
      segments[segments.length - 1].push([x(p.strain * 100), y(p.force_nN)]);
      prev = p.step;
    }
    const lines = segments.map(s => line(s, color)).join("");
    const dots = points.map(p => {
      const failed = p.scc === false || p.geometry === false;
      return mark(x(p.strain * 100), y(p.force_nN), failed ? "#bc4423" : color,
        `第 ${p.step} 步 · ${fmt(p.strain * 100)}% · ${fmt(p.force_nN, 4)} nN`, failed ? 6 : 2);
    }).join("");
    let peak = "";
    if (accepted && finite(job.peak_force_nN) && finite(job.strain)) {
      const px = x(job.strain * 100);
      const py = y(job.peak_force_nN);
      const align = px > width * 0.68 ? "end" : "start";
      peak = `<line x1="${px}" y1="${py}" x2="${px}" y2="${box.bottom}" stroke="#a35c09" stroke-dasharray="4 4"/>
        ${mark(px, py, colors[2], "窗口最大值", 7)}
        <text x="${px}" y="${py - 13}" fill="#95560e" text-anchor="${align}" font-size="14" font-weight="600">
          ${fmt(job.peak_force_nN, 3)} nN · ${fmt(job.strain * 100)}%
        </text>`;
    }
    return svg("单体力–应变曲线", base + lines + dots + peak);
  }

  const metrics = {
    hypervolume: ["双目标超体积 / nN × 应变", 1, colors[0]],
    best_force_nN: ["累计最大拉力 / nN", 1, colors[1]],
    best_strain: ["累计最大对应应变 / %", 100, colors[3]]
  };

  function progress(rounds, field) {
    const valid = rounds.filter(r => finite(r[field]) && finite(r.round));
    if (!valid.length) return '<p class="empty">暂无可用的轮次统计。</p>';
    const [label, scale, color] = metrics[field];
    const ticks = valid.map(r => r.round);
    const values = valid.map(r => r[field] * scale);
    const min = Math.min(...values);
    const max = Math.max(...values);
    const pad = Math.max((max - min) * 0.35, max * 0.025, 0.001);
    const { x, y, base } = frame({
      xmin: Math.min(...ticks) - 0.28,
      xmax: Math.max(...ticks) + 0.28,
      ymin: Math.max(0, min - pad),
      ymax: max + pad,
      ticks,
      xlabel: "优化轮次",
      ylabel: label
    });
    const coords = ticks.map((round, i) => [x(round), y(values[i])]);
    const marks = coords.map(([px, py], i) =>
      mark(px, py, color, `第 ${ticks[i]} 轮 · ${fmt(values[i], 4)}`, 6) +
      `<text x="${px}" y="${py - 13}" text-anchor="middle" font-size="14" fill="${color}" font-weight="600">${fmt(values[i], 4)}</text>`
    ).join("");
    return svg(label, base + line(coords, color) + marks);
  }

  function scatter(jobs) {
    const accepted = jobs.filter(j => j.status === "accepted" && finite(j.peak_force_nN) && finite(j.strain));
    if (!accepted.length) return '<p class="empty">暂无通过审核的单体。</p>';
    const { x, y, base } = frame({
      xmin: 0,
      xmax: Math.max(0.1, ...accepted.map(j => j.strain * 100)) * 1.1,
      ymin: 0,
      ymax: Math.max(0.1, ...accepted.map(j => j.peak_force_nN)) * 1.15,
      xlabel: "窗口最大值对应应变 / %",
      ylabel: "窗口最大拉力 / nN"
    });
    const front = accepted.filter(a => !accepted.some(b =>
      b.peak_force_nN >= a.peak_force_nN && b.strain >= a.strain &&
      (b.peak_force_nN > a.peak_force_nN || b.strain > a.strain)
    )).sort((a, b) => a.strain - b.strain);
    const marks = accepted.map(j => mark(
      x(j.strain * 100), y(j.peak_force_nN),
      front.includes(j) ? colors[0] : "#94a6af",
      `第 ${Number(j.round)} 轮 · ${fmt(j.peak_force_nN)} nN · ${fmt(j.strain * 100)}%`, 7
    )).join("");
    return svg("本次任务中已验收单体的帕累托前沿",
      base + line(front.map(j => [x(j.strain * 100), y(j.peak_force_nN)]), colors[0]) + marks);
  }

  return { force, progress, scatter };
})();
