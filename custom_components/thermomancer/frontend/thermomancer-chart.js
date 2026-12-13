// Thermomancer: a small SVG time-series chart shared by the card and the panel.
// No dependencies; colours come from Home Assistant's theme variables.

export const COLORS = {
  room: "var(--accent-color, #ff9800)",
  radiator: "var(--error-color, #db4437)",
  outdoor: "var(--info-color, #039be5)",
  target: "var(--secondary-text-color, #727272)",
  valve: "var(--success-color, #43a047)",
  power: "var(--warning-color, #ffa600)",
  predicted: "var(--primary-color, #03a9f4)",
};

const MODE_COLORS = {
  seance_experimenting: "rgba(156, 39, 176, 0.13)",
  seance_recovering: "rgba(255, 152, 0, 0.16)",
  control_planner: "rgba(67, 160, 71, 0.10)",
  control_pi: "rgba(67, 160, 71, 0.06)",
};

const AIRCO_COLORS = {
  heat: "rgba(219, 68, 55, 0.14)",
  cool: "rgba(3, 155, 229, 0.16)",
  defrost: "rgba(0, 188, 212, 0.28)",
  door: "rgba(121, 85, 72, 0.14)",
  shower: "rgba(0, 150, 136, 0.22)",
};

// Shaded time ranges for the air conditioner heating, cooling or defrosting, and for
// inside doors open and showers (any runs of {start, end, kind}).
export function aircoBands(runs) {
  return (runs || []).map((g) => ({ start: g.start, end: g.end + 60, color: AIRCO_COLORS[g.kind] }));
}

export function modeColor(mode) {
  return MODE_COLORS[mode] || "rgba(127, 127, 127, 0.08)";
}

function niceStep(span, count) {
  const raw = span / Math.max(1, count);
  const mag = 10 ** Math.floor(Math.log10(raw));
  for (const f of [1, 2, 2.5, 5, 10]) if (f * mag >= raw) return f * mag;
  return 10 * mag;
}

function timeTicks(start, end) {
  const hours = (end - start) / 3600;
  const steps = [1, 2, 3, 6, 12, 24, 48, 24 * 7];
  const step = (steps.find((h) => hours / h <= 8) || 24 * 7) * 3600;
  const out = [];
  const offset = new Date().getTimezoneOffset() * 60;
  let t = Math.ceil((start - offset) / step) * step + offset;
  for (; t <= end; t += step) out.push(t);
  return { ticks: out, daily: step >= 86400 };
}

function fmtTime(t, daily) {
  const d = new Date(t * 1000);
  return daily
    ? d.toLocaleDateString(undefined, { weekday: "short", day: "numeric" })
    : d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

/**
 * series: [{name, color, t: [unix s], v: [number|null], axis: "left"|"right", dash, width, dots}]
 * bands:  [{start, end, color}]  shaded time ranges (séances, control, gaps)
 * lines:  [{t, color, label}]     vertical markers (now)
 */
export function chart({
  width = 640,
  height = 220,
  start,
  end,
  series = [],
  bands = [],
  lines = [],
  leftUnit = "°C",
  rightUnit = "%",
  rightRange = null,
  legend = true,
}) {
  const pad = { l: 40, r: series.some((s) => s.axis === "right") ? 40 : 12, t: 20, b: 22 };
  const w = width - pad.l - pad.r;
  const h = height - pad.t - pad.b;
  const left = series.filter((s) => s.axis !== "right").flatMap((s) => s.v).filter((v) => v != null);
  let lo = left.length ? Math.min(...left) : 15;
  let hi = left.length ? Math.max(...left) : 25;
  if (hi - lo < 2) {
    const mid = (hi + lo) / 2;
    lo = mid - 1;
    hi = mid + 1;
  }
  const step = niceStep(hi - lo, 5);
  lo = Math.floor(lo / step) * step;
  hi = Math.ceil(hi / step) * step;
  const right = series.filter((s) => s.axis === "right").flatMap((s) => s.v).filter((v) => v != null);
  const [rlo, rhi] = rightRange || [0, right.length ? Math.max(1, ...right) : 100];
  const x = (t) => pad.l + ((t - start) / (end - start || 1)) * w;
  const y = (v) => pad.t + h - ((v - lo) / (hi - lo || 1)) * h;
  const yr = (v) => pad.t + h - ((v - rlo) / (rhi - rlo || 1)) * h;
  const parts = [];
  for (const b of bands) {
    const x0 = Math.max(pad.l, x(b.start));
    const x1 = Math.min(pad.l + w, x(b.end));
    if (x1 > x0) parts.push(`<rect x="${x0}" y="${pad.t}" width="${x1 - x0}" height="${h}" fill="${b.color}"/>`);
  }
  for (let v = lo; v <= hi + 1e-9; v += step) {
    parts.push(
      `<line x1="${pad.l}" x2="${pad.l + w}" y1="${y(v)}" y2="${y(v)}" stroke="var(--divider-color, #ddd)" stroke-width="0.5"/>`,
      `<text x="${pad.l - 4}" y="${y(v) + 3}" text-anchor="end" class="ax">${+v.toFixed(1)}</text>`,
    );
  }
  if (right.length || rightRange) {
    for (const v of [rlo, (rlo + rhi) / 2, rhi]) {
      parts.push(`<text x="${pad.l + w + 4}" y="${yr(v) + 3}" class="ax">${Math.round(v)}${esc(rightUnit)}</text>`);
    }
  }
  parts.push(`<text x="${pad.l - 4}" y="${pad.t - 9}" text-anchor="end" class="ax">${esc(leftUnit)}</text>`);
  const { ticks, daily } = timeTicks(start, end);
  for (const t of ticks) {
    parts.push(
      `<line x1="${x(t)}" x2="${x(t)}" y1="${pad.t}" y2="${pad.t + h}" stroke="var(--divider-color, #ddd)" stroke-width="0.5"/>`,
      `<text x="${x(t)}" y="${height - 6}" text-anchor="middle" class="ax">${esc(fmtTime(t, daily))}</text>`,
    );
  }
  for (const s of series) {
    const ys = s.axis === "right" ? yr : y;
    let d = "";
    let pen = false;
    s.t.forEach((t, i) => {
      const v = s.v[i];
      if (v == null || t < start || t > end) {
        pen = false;
        return;
      }
      d += `${pen ? "L" : "M"}${x(t).toFixed(1)},${ys(v).toFixed(1)}`;
      pen = true;
    });
    if (s.dots) {
      s.t.forEach((t, i) => {
        const v = s.v[i];
        if (v != null && t >= start && t <= end)
          parts.push(`<circle cx="${x(t).toFixed(1)}" cy="${ys(v).toFixed(1)}" r="${s.dots}" fill="${s.color}"/>`);
      });
    } else if (d) {
      parts.push(
        `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.width || 1.5}" ${s.dash ? `stroke-dasharray="${s.dash}"` : ""} stroke-linejoin="round"/>`,
      );
    }
  }
  for (const l of lines) {
    parts.push(`<line x1="${x(l.t)}" x2="${x(l.t)}" y1="${pad.t}" y2="${pad.t + h}" stroke="${l.color || "var(--primary-text-color)"}" stroke-dasharray="3 3"/>`);
    if (l.label) parts.push(`<text x="${x(l.t) + 3}" y="${pad.t + 9}" class="ax">${esc(l.label)}</text>`);
  }
  const legendHtml = legend
    ? `<div class="legend">${series
        .filter((s) => s.name)
        .map((s) => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`)
        .join("")}</div>`
    : "";
  return `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" class="chart">${parts.join("")}</svg>${legendHtml}`;
}

export const CHART_CSS = `
  .chart { width: 100%; height: auto; display: block; }
  .chart .ax { font-size: 10px; fill: var(--secondary-text-color); }
  .legend { display: flex; flex-wrap: wrap; gap: 4px 12px; font-size: 12px; color: var(--secondary-text-color); margin-top: 4px; }
  .legend i { display: inline-block; width: 10px; height: 3px; margin-right: 4px; vertical-align: middle; border-radius: 2px; }
`;

export function fmt(v, digits = 1, unit = "") {
  return v == null || Number.isNaN(v) ? "–" : `${Number(v).toFixed(digits)}${unit}`;
}

export { esc };
