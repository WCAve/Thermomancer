// Thermomancer sidebar panel: every room, and a "stats for nerds" view per room.

// The chart module shares this file's ?v=<version>, so an update never pairs a new
// card with a cached chart. It loads in the background: the element must be defined
// right away, because Home Assistant hands its properties (hass, narrow, panel) to the
// element as soon as it exists, and properties set before the definition never reach
// the setters.
let CHART_CSS, COLORS, aircoBands, chart, esc, fmt, modeColor;
const chartReady = import(`./thermomancer-chart.js${new URL(import.meta.url).search}`).then((m) => {
  ({ CHART_CSS, COLORS, aircoBands, chart, esc, fmt, modeColor } = m);
});

// Properties set on the element before it was defined shadow the class's setters;
// hand them to the setters instead.
function upgradeProperties(el, names) {
  for (const name of names) {
    if (Object.prototype.hasOwnProperty.call(el, name)) {
      const value = el[name];
      delete el[name];
      el[name] = value;
    }
  }
}

const RANGES = [
  ["6 h", 6],
  ["24 h", 24],
  ["3 days", 72],
  ["7 days", 168],
  ["30 days", 720],
];

const MODE_NAMES = {
  seance_experimenting: "Séance: experimenting",
  seance_recovering: "Séance: reheating",
  control_planner: "Heating (plan)",
  control_pi: "Heating (PI)",
};

const COEFFICIENTS = {
  a: ["Radiator → room", "per hour, per °C the radiator is warmer than the room"],
  b: ["Room → outside", "per hour, per °C it is colder outside"],
  c: ["Heat sources", "°C per hour per kW of other heat"],
  d: ["Constant gain", "°C per hour from neighbours, people, sun"],
  e: ["Valve → radiator", "°C per hour with the valve fully open (at 15 °C outside)"],
  n: ["Valve curve", "1 is a straight line; higher: small openings give most of the heat"],
  w: ["Colder outside → hotter water", "°C per hour extra at full valve, per °C below 15 °C outside"],
  f: ["Radiator → room loss", "per hour, how fast the radiator gives its heat away"],
  g: ["Radiator drift", "°C per hour"],
  h: ["Airco heating", "°C per hour per kW of electrical power"],
  o: ["Inside door open", "°C per hour while an inside door is open (negative: heat lost)"],
  s: ["Shower", "°C per hour while a shower runs"],
  z: ["Night setback", "°C per hour less at full valve in the building's night hours"],
  night_start: ["Night from", "local hour"],
  night_end: ["Night until", "local hour"],
  x: ["Water → radiator", "per hour, per °C the supply water is hotter than the radiator, at full valve"],
  m: ["Walls → room", "per hour, per °C the walls and furniture are warmer than the room"],
  q: ["Valve → room air", "°C per hour that reaches the air directly, at full valve"],
  k: ["Airco cooling", "°C per hour per kW of electrical power"],
};

const AIRCO_STATUS = {
  none: "no air conditioner data",
  waiting: "heating or cooling seen, not validated yet, so not used",
  rejected: "validated, but predicts no better than without it, so not used",
  used: "validated, and used in predictions",
};

const SUPPLY_STATUS = {
  none: "no data for it yet",
  probe_used: "not needed: the supply-pipe probe measures it",
  waiting: "seen, not validated yet, so not used",
  rejected: "validated, but predicts no better than without it, so not used",
  used: "validated, and used in predictions",
};

const BLOCKED = {
  learn_only: "the room is set to Learn only",
  control_stopped: "it stopped (see the notification; press Heat or Off to restart)",
  seance_running: "a séance is running",
};

function ago(iso) {
  if (!iso) return "–";
  return new Date(iso).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" });
}

function duration(minutes) {
  if (minutes == null) return "–";
  const h = Math.floor(minutes / 60);
  return h ? `${h} h ${Math.round(minutes % 60)} min` : `${Math.round(minutes)} min`;
}

// "2026-12-12T09:00" for a datetime-local input, in the browser's time zone.
function localInput(date) {
  const d = new Date(date);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function clockTime(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  const sameDay = d.toDateString() === new Date().toDateString();
  return d.toLocaleString([], sameDay ? { hour: "2-digit", minute: "2-digit" } : { weekday: "short", hour: "2-digit", minute: "2-digit" });
}

const REGIME_NAMES = {
  valve_closed: "the valve shut",
  part_open: "the valve partly open",
  full_heat: "full heat",
};

function bar(label, value, note) {
  const pct = Math.round(100 * (value || 0));
  return `<div class="bar"><span>${esc(label)}</span><div><i style="width:${pct}%"></i></div><b>${pct}%</b><small>${esc(note)}</small></div>`;
}

function table(rows) {
  return `<table>${rows.map((r) => `<tr>${r.map((c, i) => (i ? `<td>${c}</td>` : `<th>${c}</th>`)).join("")}</tr>`).join("")}</table>`;
}

class ThermomancerPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hours = 24;
    this._roomId = new URLSearchParams(location.search).get("room");
    this._drafts = {};
    upgradeProperties(this, ["narrow", "panel", "route", "hass"]);
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._load();
  }

  set narrow(value) {
    this._narrow = value;
  }

  set panel(value) {
    this._panel = value;
  }

  connectedCallback() {
    this._timer = setInterval(() => this._load(), 60_000);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  async _load() {
    if (!this._hass || this._busy) return;
    this._busy = true;
    try {
      await chartReady;
      const res = await this._hass.callWS({ type: "thermomancer/rooms" });
      this._rooms = res.rooms;
      this._db = res.database;
      if (!this._rooms.find((r) => r.id === this._roomId)) this._roomId = this._rooms[0]?.id;
      this._history = this._roomId
        ? await this._hass.callWS({ type: "thermomancer/history", room_id: this._roomId, hours: this._hours })
        : null;
      this._error = null;
    } catch (err) {
      this._error = err.message || String(err);
    } finally {
      this._busy = false;
    }
    if (!chart) {
      // The chart code itself didn't load: say so rather than stay blank.
      this.shadowRoot.textContent = `Thermomancer couldn't load its chart code: ${this._error}`;
      return;
    }
    // Don't redraw under someone typing in a field; the next refresh catches up.
    const focused = this.shadowRoot?.activeElement;
    if (focused && ["INPUT", "SELECT"].includes(focused.tagName)) return;
    this._render();
  }

  _select(id) {
    this._roomId = id;
    history.replaceState(null, "", `/thermomancer?room=${encodeURIComponent(id)}`);
    this._load();
  }

  async _export() {
    const root = this.shadowRoot;
    const from = new Date(root.getElementById("from").value).getTime() / 1000;
    const to = new Date(root.getElementById("to").value).getTime() / 1000 + 86400;
    const format = root.getElementById("format").value;
    const out = root.getElementById("export-result");
    try {
      const res = await this._hass.callWS({ type: "thermomancer/export", room_id: this._roomId, start: from, end: to, format });
      const body = format === "csv" ? res.data : JSON.stringify(res.data, null, 1);
      const blob = new Blob([body], { type: format === "csv" ? "text/csv" : "application/json" });
      const a = document.createElement("a");
      const room = this._rooms.find((r) => r.id === this._roomId);
      a.href = URL.createObjectURL(blob);
      a.download = `thermomancer-${room.name}-${root.getElementById("from").value}.${format}`;
      a.click();
      URL.revokeObjectURL(a.href);
      out.textContent = "";
    } catch (err) {
      out.textContent = err.message || String(err);
    }
  }

  _render() {
    const root = this.shadowRoot;
    const rooms = this._rooms || [];
    const room = rooms.find((r) => r.id === this._roomId);
    root.innerHTML = `
      <style>
        ${CHART_CSS}
        :host { display: block; background: var(--primary-background-color); min-height: 100vh; color: var(--primary-text-color); }
        header { display: flex; align-items: center; gap: 12px; padding: 12px 16px; background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff); }
        header h1 { font-size: 20px; font-weight: 400; margin: 0; flex: 1; }
        nav { display: flex; gap: 6px; flex-wrap: wrap; padding: 12px 16px 0; }
        button { font: inherit; border: 1px solid var(--divider-color); background: var(--card-background-color); color: inherit; border-radius: 16px; padding: 4px 12px; cursor: pointer; }
        button.on { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
        main { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 16px; padding: 16px; }
        main.narrow { grid-template-columns: 1fr; }
        section { background: var(--card-background-color); border-radius: var(--ha-card-border-radius, 12px); padding: 16px; box-shadow: var(--ha-card-box-shadow, none); border: 1px solid var(--divider-color); }
        section.wide { grid-column: 1 / -1; }
        h2 { font-size: 16px; font-weight: 500; margin: 0 0 10px; }
        table { border-collapse: collapse; width: 100%; font-size: 14px; }
        th { text-align: left; font-weight: 400; color: var(--secondary-text-color); padding: 3px 8px 3px 0; vertical-align: top; }
        td { padding: 3px 0; }
        small { color: var(--secondary-text-color); }
        .bar { display: grid; grid-template-columns: 90px 1fr 44px; gap: 4px 8px; align-items: center; margin: 6px 0; font-size: 14px; }
        .bar div { height: 8px; background: var(--secondary-background-color); border-radius: 4px; overflow: hidden; }
        .bar i { display: block; height: 100%; background: var(--primary-color); }
        .bar small { grid-column: 2 / -1; }
        .issues { color: var(--error-color); }
        .err { color: var(--error-color); padding: 16px; }
        .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
        input, select { font: inherit; padding: 2px 4px; }
        .empty { color: var(--secondary-text-color); }
      </style>
      <header><ha-menu-button></ha-menu-button><h1>Thermomancer</h1></header>
      ${this._error ? `<div class="err">${esc(this._error)}</div>` : ""}
      <nav>${rooms.map((r) => `<button data-room="${esc(r.id)}" class="${r.id === this._roomId ? "on" : ""}">${esc(r.name)}</button>`).join("")}
        <span style="flex:1"></span>
        ${RANGES.map(([label, h]) => `<button data-hours="${h}" class="${h === this._hours ? "on" : ""}">${label}</button>`).join("")}
      </nav>
      ${room ? `<main class="${this._narrow ? "narrow" : ""}">${this._sections(room, this._history)}</main>` : `<p class="empty" style="padding:16px">No rooms yet. Add one on the Thermomancer integration page.</p>`}`;
    const menu = root.querySelector("ha-menu-button");
    if (menu) {
      menu.hass = this._hass;
      menu.narrow = this._narrow;
    }
    root.querySelectorAll("[data-room]").forEach((b) => b.addEventListener("click", () => this._select(b.dataset.room)));
    root.querySelectorAll("[data-hours]").forEach((b) =>
      b.addEventListener("click", () => {
        this._hours = Number(b.dataset.hours);
        this._load();
      }),
    );
    root.getElementById("export")?.addEventListener("click", () => this._export());
    if (room) this._bindPlanner(room);
  }

  _draft(room) {
    if (!this._drafts[room.id]) {
      const s = room.seance;
      const lead = (s.recovery_lead_minutes || 180) * 60_000;
      const start = s.planned && s.start ? new Date(s.start) : null;
      const from = start || new Date();
      this._drafts[room.id] = {
        start: start ? localInput(start) : "",
        end: s.planned && s.back_by ? localInput(s.back_by) : localInput(from.getTime() + lead + 3 * 3600_000),
      };
    }
    return this._drafts[room.id];
  }

  _planner(room) {
    const s = room.seance;
    const d = this._draft(room);
    const leadH = (s.recovery_lead_minutes || 180) / 60;
    let status;
    if (s.planned) {
      status = `<p><strong>Planned:</strong> starts ${esc(clockTime(s.start))}, room back to ${fmt(room.limits.return_temperature, 1, " °C")} by ${esc(clockTime(s.back_by))}.</p>`;
    } else if (s.phase !== "off") {
      const TESTS = {
        opening: "measuring where the valve starts to give heat (small steps up from shut)",
        cooldown: "letting the room cool with the valve shut",
        warmup: "reheating, and measuring how fast the room warms",
        guided: "guided from outside, one valve step at a time",
      };
      const aim = s.test ? `: ${esc(TESTS[s.test] || s.test)}` : "";
      const missing = Object.entries(s.still_missing || {})
        .map(([k, h]) => `${esc(REGIME_NAMES[k] || k)} ${fmt(h, 1)} h`)
        .join(", ");
      status = `<p><strong>Running:</strong> ${esc(MODE_NAMES[`seance_${s.phase}`] || s.phase)}${aim}. ${s.extended ? `The room is still warm, so it keeps cooling until it reaches ${fmt(room.limits.return_temperature, 1, " °C")}` : `Reheating from ${esc(clockTime(s.recovery_starts))}`}, back by ${esc(clockTime(s.back_by))}.</p>
        ${missing ? `<p><small>Still short after this séance so far: ${missing}.</small></p>` : ""}`;
    } else {
      status = `<p class="empty">No séance planned.</p>`;
    }
    const busy = s.planned || s.phase !== "off";
    return `<section><h2>Séance planner</h2>${status}
      <div class="row"><label>Start <input type="datetime-local" id="plan-start" value="${esc(d.start)}"></label>
        <label>Back by <input type="datetime-local" id="plan-end" value="${esc(d.end)}"></label></div>
      <div class="row" style="margin-top:8px">
        <button id="plan-go"${s.phase !== "off" ? " disabled" : ""}>${d.start ? "Plan séance" : "Start séance now"}</button>
        ${busy ? `<button id="plan-cancel">${s.planned ? "Cancel plan" : "Stop séance"}</button>` : ""}
        <small id="plan-result"></small></div>
      <p><small>Leave Start empty to begin now. Reheating starts ${fmt(leadH, 1)} h before Back by, and at least 30 minutes of experiments must fit before that. While it runs, the séance aims at the data the model is still short of (see Data coverage).</small></p></section>`;
  }

  _bindPlanner(room) {
    const root = this.shadowRoot;
    const d = this._draft(room);
    const start = root.getElementById("plan-start");
    const end = root.getElementById("plan-end");
    const go = root.getElementById("plan-go");
    if (!start || !end || !go) return;
    start.addEventListener("input", () => {
      d.start = start.value;
      go.textContent = d.start ? "Plan séance" : "Start séance now";
    });
    end.addEventListener("input", () => (d.end = end.value));
    const result = root.getElementById("plan-result");
    const call = async (service, data) => {
      result.textContent = "…";
      try {
        await this._hass.callService("thermomancer", service, data, { entity_id: room.entities.climate });
        delete this._drafts[room.id];
        await this._load();
      } catch (err) {
        result.textContent = err.message || String(err);
      }
    };
    go.addEventListener("click", () => {
      if (!d.end) {
        result.textContent = "Set Back by first.";
        return;
      }
      const data = { end: d.end.replace("T", " ") + ":00" };
      if (d.start) data.start = d.start.replace("T", " ") + ":00";
      call("plan_seance", data);
    });
    root.getElementById("plan-cancel")?.addEventListener("click", () => call("cancel_seance", {}));
  }

  _sections(room, hist) {
    return [
      this._now(room),
      this._why(room),
      this._planner(room),
      this._confidence(room),
      this._telemetry(room, hist),
      this._seances(room, hist),
      this._model(room),
      this._prediction(room, hist),
      this._controller(room),
      this._health(room, hist),
      this._exportSection(),
    ].join("");
  }

  _now(room) {
    const r = room.readings || {};
    const c = room.control;
    const s = room.seance;
    let control;
    if (c.active) control = `on, ${c.controller === "planner" ? "predictive plan" : "PI fallback"}, valve ${fmt(c.valve, 0, "%")}`;
    else if (c.hvac_on) control = `waiting: ${BLOCKED[c.blocked] || c.blocked}`;
    else control = `not heating: ${BLOCKED[c.blocked] || "waiting for the TRV"}`;
    return `<section><h2>${esc(room.name)} now</h2>${table([
      ["Room", fmt(r.room, 2, " °C") + (r.room_stale ? " <small>(stale)</small>" : "")],
      ["Radiator (TRV)", fmt(r.radiator, 1, " °C")],
      ["Outside", fmt(r.outdoor, 1, " °C")],
      ["Valve", fmt(r.valve, 0, "%")],
      ["Other heat", fmt(r.power, 0, " W")],
      ["Window", r.window_detected ? "open <small>(detected from the temperature drop)</small>" : r.window_open ? "open" : "closed"],
      ["Target", `${fmt(c.target, 1, " °C")} <small>${esc(c.preset || (c.override_until ? `manual until ${ago(c.override_until)}` : c.use_schedule ? "" : "manual"))}</small>`],
      ["Heating", esc(control) + (c.safety_rule ? ` <small>(safety: ${esc(c.safety_rule)})</small>` : "")],
      ["Séance", s.planned ? `planned from ${esc(clockTime(s.start))} until ${esc(clockTime(s.back_by))}` : s.phase === "off" ? "off" : `${esc(s.phase)}, back by ${ago(s.back_by)}, ${s.extended ? "extended: room still warm" : `reheat from ${ago(s.recovery_starts)}`}`],
      ["Issues", room.issues.length ? `<span class="issues">${room.issues.map(esc).join(", ")}</span>` : "none"],
    ])}</section>`;
  }

  _bands(hist) {
    return [
      ...hist.segments.map((g) => ({ start: g.start, end: g.end + 60, color: modeColor(g.mode) })),
      ...hist.gaps.map((g) => ({ start: g.start, end: g.end, color: "rgba(219, 68, 55, 0.08)" })),
      ...aircoBands(hist.airco),
      ...aircoBands(hist.doors),
      ...aircoBands(hist.showers),
    ];
  }

  _telemetry(room, hist) {
    if (!hist) return "";
    const s = hist.series;
    const temps = chart({
      width: 1000,
      height: 260,
      start: hist.start,
      end: hist.end,
      bands: this._bands(hist),
      series: [
        { name: "Room", color: COLORS.room, t: s.t, v: s.room, width: 2 },
        { name: "Radiator (TRV)", color: COLORS.radiator, t: s.t, v: s.radiator },
        { name: "Outside", color: COLORS.outdoor, t: s.t, v: s.outdoor },
        { name: "Valve", color: COLORS.valve, t: s.t, v: s.valve, axis: "right", width: 1 },
      ],
      rightRange: [0, 100],
    });
    const hasPower = s.power.some((v) => v != null && v > 0);
    const power = hasPower
      ? chart({
          width: 1000,
          height: 110,
          start: hist.start,
          end: hist.end,
          leftUnit: "W",
          series: [{ name: "Other heat sources", color: COLORS.power, t: s.t, v: s.power }],
        })
      : "";
    return `<section class="wide"><h2>Live telemetry</h2>${temps}${power}
      <small>Shaded: séances (purple, orange while reheating), heating control (green), missing data (red). One point per ${hist.bucket / 60} min.</small></section>`;
  }

  _seances(room, hist) {
    if (!hist) return "";
    const segs = hist.segments.slice().reverse();
    const minutes = hist.segments.filter((g) => g.mode.startsWith("seance")).reduce((a, g) => a + g.minutes, 0);
    const rows = segs.map((g) => [
      esc(MODE_NAMES[g.mode] || g.mode),
      `${ago(new Date(g.start * 1000).toISOString())} · ${duration(g.minutes)}`,
    ]);
    return `<section><h2>Séance timeline</h2>
      <p>${duration(minutes)} of séance data in this range; the model learns from ${fmt(room.model?.seance_hours, 1)} h of séances and ${fmt(room.model?.control_hours, 1)} h of heating control.</p>
      ${rows.length ? table(rows) : `<p class="empty">No séance or control in this range.</p>`}
      ${this._coverage(room)}</section>`;
  }

  _coverage(room) {
    const regimes = room.model?.coverage_regimes;
    if (!regimes) return "";
    const rows = regimes.map((r) => [
      esc(r.label.charAt(0).toUpperCase() + r.label.slice(1)),
      `${fmt(r.hours, 1)} of ${fmt(r.needed, 0)} h ${r.hours >= r.needed ? "✓" : ""}`,
    ]);
    const tip = room.seance_suggestion
      ? `<p><strong>Suggested:</strong> ${esc(room.seance_suggestion)}</p>`
      : `<p class="empty">The model has seen enough of each; séances are optional.</p>`;
    return `<h3>Data coverage</h3>${table(rows)}${tip}`;
  }

  _model(room) {
    const m = room.model;
    if (!m) return `<section><h2>Model sheet</h2><p class="empty">Not learned yet.</p></section>`;
    const coeffs = Object.entries(m.coefficients || {}).map(([k, v]) => [
      `${esc(COEFFICIENTS[k]?.[0] || k)} <small>(${k})</small>`,
      `${fmt(v, 3)} <small>${esc(COEFFICIENTS[k]?.[1] || "")}</small>`,
    ]);
    return `<section><h2>Model sheet</h2>${table([
      ["Learning from", room.learn_since ? ago(new Date(room.learn_since * 1000).toISOString()) + " <small>(model reset)</small>" : "the last 60 days"],
      ["Status", `${esc(m.status)}${m.fitted_at ? `, fitted ${ago(new Date(m.fitted_at * 1000).toISOString())}` : ""}`],
      ["Refined on 3-hour forecasts", m.refined ? "yes" : "no <small>(the 5-minute fit validated better)</small>"],
      ["Outdoor-dependent water", SUPPLY_STATUS[m.supply_status] || esc(m.supply_status || "")],
      ["Night setback", SUPPLY_STATUS[m.night_status] || esc(m.night_status || "")],
      ["Supply-pipe probe", SUPPLY_STATUS[m.probe_status] || esc(m.probe_status || "")],
      ["Inside doors", SUPPLY_STATUS[m.door_status] || esc(m.door_status || "")],
      ["Showers", SUPPLY_STATUS[m.shower_status] || esc(m.shower_status || "")],
      ["Walls and furniture", SUPPLY_STATUS[m.walls_status] || esc(m.walls_status || "")],
      ["Data", `${fmt(m.learning_hours, 1)} h with a known valve (${fmt(m.seance_hours, 1)} h séance, ${fmt(m.control_hours, 1)} h heating control), ${fmt(m.total_hours, 0)} h recorded`],
      ...(room.readings?.airco !== undefined && room.readings?.airco !== null
        ? [["Air conditioner", `${AIRCO_STATUS[m.airco_status] || esc(m.airco_status)}${m.airco_rmse_3h != null ? ` <small>(3 h error ${fmt(m.airco_rmse_3h, 2)} with it, ${fmt(m.airco_base_rmse_3h, 2)} without)</small>` : ""}`]]
        : []),
      ["Heat loss", m.heat_loss_w_per_k != null ? `${fmt(m.heat_loss_w_per_k, 0)} W/°C` : "<small>needs a heat source with watts</small>"],
      ["Cooling time constant", fmt(m.outdoor_time_constant_h, 1, " h")],
      ["Radiator time constant", fmt(m.radiator_time_constant_h, 1, " h")],
      ["Warm-up to return temp.", m.warmup_minutes != null ? duration(m.warmup_minutes) : "–"],
      ["Learned reheat lead", m.learned_reheat_minutes != null ? duration(m.learned_reheat_minutes) : "<small>after the accuracy check</small>"],
      ...coeffs,
    ])}</section>`;
  }

  _prediction(room, hist) {
    const w = room.shadow.week;
    const d = room.shadow.day;
    const m = room.model;
    let svg = "";
    if (hist && hist.shadow.length) {
      const pts = (h) => hist.shadow.filter((p) => p.hours === h);
      const p1 = pts(1);
      const p3 = pts(3);
      svg = chart({
        width: 1000,
        height: 220,
        start: hist.start,
        end: hist.end,
        series: [
          { name: "Actual", color: COLORS.room, t: hist.series.t, v: hist.series.room, width: 2 },
          { name: "Predicted 1 h earlier", color: COLORS.predicted, t: p1.map((p) => p.t), v: p1.map((p) => p.predicted), dots: 1.6 },
          { name: "Predicted 3 h earlier", color: COLORS.radiator, t: p3.map((p) => p.t), v: p3.map((p) => p.predicted), dots: 1.6 },
        ],
      });
    }
    return `<section class="wide"><h2>Prediction vs reality</h2>${svg || `<p class="empty">No shadow scores in this range yet.</p>`}
      ${table([
        ["", "<b>1 hour</b>", "<b>3 hours</b>", "<b>“Stays the same”, 3 h</b>"],
        ["Validation (unseen séances)", fmt(m?.rmse_1h, 2, " °C"), fmt(m?.rmse_3h, 2, " °C"), fmt(m?.persistence_3h, 2, " °C")],
        ["Shadow, last 7 days", fmt(w.rmse_1h, 2, " °C"), fmt(w.rmse_3h, 2, " °C"), fmt(w.persistence_3h, 2, " °C")],
        ["Shadow, last 24 h", fmt(d.rmse_1h, 2, " °C"), fmt(d.rmse_3h, 2, " °C"), fmt(d.persistence_3h, 2, " °C")],
      ])}
      <p>Shadow check: <b>${w.passed ? "passed" : "not yet"}</b> <small>(${fmt(w.days, 1)} of 7 days scored, ${w.scored_3h} three-hour replays; needs 7 days, at least 1,000 replays, ≤ 0.30 °C and better than “stays the same”)</small>.
      Forecast now: ${fmt(room.shadow.forecast_1h, 2, " °C")} in 1 h, ${fmt(room.shadow.forecast_3h, 2, " °C")} in 3 h.</p></section>`;
  }

  _confidence(room) {
    const m = room.model;
    if (!m) return "";
    const p = m.confidence_parts;
    return `<section><h2>Confidence: ${m.confidence}%</h2>
      ${bar("Accuracy", p.accuracy, "full at ≤ 0.30 °C 3-hour error on data the model wasn't fitted on, zero at 0.60 °C")}
      ${bar("Skill", p.skill, "full when 30% better than “the temperature stays the same”")}
      ${bar("Data", p.volume, `full at 24 hours: séance hours, plus a third of every hour of normal heating (now ${fmt(m.seance_hours, 1)} + ${fmt(m.control_hours, 1)} ÷ 3 = ${fmt(m.seance_hours + m.control_hours / 3, 1)})`)}
      <p><small>Confidence is the weaker of accuracy and skill, times data. The planner takes over from the PI fallback at 60%.</small></p></section>`;
  }

  _why(room) {
    const w = room.control.why || {};
    const pct = (v) => fmt(v, 0, "%");
    const signed = (v) => `${v >= 0 ? "+" : "−"}${fmt(Math.abs(v), 0, "%")}`;
    const opening = (heat, valve, dead) =>
      heat <= 0
        ? "Nothing asked, so the valve stays shut."
        : `${pct(heat)} of full heat → ${pct(valve)} open <small>(the valve gives no heat up to ${pct(dead)}, so it starts above that)</small>.`;
    const cap = w.quiet_cap != null && w.valve >= w.quiet_cap - 0.5
      ? `<p>Capped at ${pct(w.quiet_cap)}: the room sensor has been silent for over an hour while the TRV's reading moved, so it may have died.</p>`
      : "";
    let body;
    if (w.by === "trv") {
      body = "<p>Learn only: the TRV regulates the room with its own thermostat; Thermomancer only watches.</p>";
    } else if (w.by === "stopped") {
      body = `<p>Heating control stopped (${esc(w.reason)}), so the radiator is in frost protection (valve shut). Press Heat or Off on the thermostat to start it again.</p>`;
    } else if (w.by === "released" || w.by === "starting") {
      body = "<p>Thermomancer isn't holding the TRV right now (starting up, or just let go): it's in frost protection, valve shut.</p>";
    } else if (w.by === "safety") {
      const rules = {
        window_open: "A window is open (a sensor, or a sudden drop in temperature), so the valve is shut.",
        frost: "Frost protection: the room is close to freezing, so the valve is fully open.",
        too_hot: "The room is at the hard maximum of 27 °C, so the valve is shut.",
        sensor_stale: `The room sensor hasn't reported for 3 hours (or is unavailable), so the valve holds a safe ${pct(w.valve)}.`,
      };
      body = `<p>${esc(rules[w.rule] || `Safety rule: ${w.rule}`)}</p>`;
    } else if (w.by === "seance") {
      const tests = {
        opening: "the opening test: stepping the valve up from shut to find where heat starts",
        cooldown: "the cool-down test: the valve stays shut while the room cools",
        warmup: "the reheat (warm-up test): fully open until the room is back at the return temperature",
        guided: "guided from outside (an AI assistant, for example)",
      };
      const reasons = {
        too_warm: "The room is at the séance's warm limit (Never warmer than), so the valve is shut.",
        too_cold: "The room is at the séance's cold limit (Never colder than), so the valve is fully open.",
        window_open: "A window is open, so the valve is shut.",
        done: "The séance is finishing.",
      };
      const extra = w.extended ? ` The room was still above ${fmt(w.return_temperature, 1, " °C")} when the reheat was due, so it keeps cooling instead.` : "";
      const guide = w.guide
        ? `<p>Asked for ${pct(w.guide.valve)} until ${esc(clockTime(w.guide.until))}${w.guide.reason ? `: “${esc(w.guide.reason)}”` : ""}. Without a new instruction by then, the séance's own tests carry on.</p>`
        : "";
      body = `<p>Séance: ${esc(tests[w.test] || w.test)}.${extra}</p>${guide}${reasons[w.reason] ? `<p>${esc(reasons[w.reason])}</p>` : `<p>Valve ${pct(w.valve)}.</p>`}${cap}`;
    } else if (w.by === "control" && w.controller === "pi" && w.pi) {
      const p = w.pi;
      const short = w.target - w.room;
      const raw = p.gap + p.held + p.other_heat;
      body = `<p>${w.hvac_on ? "" : "Off: holding the room at Never colder than. "}Target ${fmt(w.target, 1, " °C")}, room ${fmt(w.room, 1, " °C")}. The PI controller adds up how much heat to ask for:</p>
        ${table([
          [short >= 0 ? `${fmt(short, 1, " °C")} below target` : `${fmt(-short, 1, " °C")} above target`, signed(p.gap)],
          ["Built up over time <small>(what the room has needed lately; rises while it's too cold, falls while it's too warm)</small>", signed(p.held)],
          [`Other heat in the room: ${fmt(p.other_kw * 1000, 0, " W")} <small>(oven, PC, TV …: 25% less per kW, at most 30%)</small>`, signed(p.other_heat)],
          [`<b>Heat asked</b>${raw < 0 ? " <small>(below zero counts as none)</small>" : raw > 100 ? " <small>(at most 100%)</small>" : ""}`, `<b>${pct(p.heat)}</b>`],
        ])}
        <p>${opening(p.heat, w.wish ?? w.valve, w.dead_band)}</p>${cap}`;
    } else if (w.by === "control" && w.controller === "planner") {
      body = `<p>Target ${fmt(w.target, 1, " °C")}, room ${fmt(w.room, 1, " °C")}. The planner chose ${pct(w.valve)} for the next half hour: what its model says keeps the room on target over the next hours (see the plan below).</p>${cap}`;
    } else {
      body = `<p>Valve ${pct(w.valve)}.</p>`;
    }
    const valve = room.readings?.valve;
    return `<section><h2>Why the valve is at ${valve != null ? pct(valve) : "–"}</h2>${body}</section>`;
  }

  _controller(room) {
    const c = room.control;
    const plan = c.plan;
    let svg = "";
    if (plan) {
      const now = Date.now() / 1000;
      const t = plan.temperature.map((_, i) => now + 300 * (i + 1));
      const valveT = [];
      const valveV = [];
      plan.valve.forEach((v, i) => {
        valveT.push(now + 1800 * i, now + 1800 * (i + 1));
        valveV.push(v, v);
      });
      svg = chart({
        width: 1000,
        height: 200,
        start: now,
        end: now + 6 * 3600,
        series: [
          { name: "Planned temperature", color: COLORS.room, t, v: plan.temperature, width: 2 },
          { name: "Target", color: COLORS.target, t, v: plan.target, dash: "4 3" },
          { name: "Planned valve", color: COLORS.valve, t: valveT, v: valveV, axis: "right" },
        ],
        rightRange: [0, 100],
      });
    }
    const sched = c.schedule.map((e) => [esc(e.time), `${esc(e.preset)} <small>${esc(e.days.length === 7 ? "every day" : e.days.join(", "))}</small>`]);
    return `<section class="wide"><h2>Controller internals</h2>
      ${svg || `<p class="empty">No plan: ${c.active ? "the PI fallback is in charge (model confidence below 60%)" : "Thermomancer isn't heating the room"}.</p>`}
      ${table([
        ["Controller", esc(c.controller || "–")],
        ...(c.controller === "planner"
          ? [["Model correction", c.model_correction != null ? `${c.model_correction > 0 ? "+" : ""}${fmt(c.model_correction, 2, " °C/h")} <small>how far the model has been off over the last 2 hours; the planner adds it</small>` : "<small>not yet: needs an hour of replays</small>"]]
          : []),
        ["Presets", Object.entries(c.presets).map(([k, v]) => `${esc(k)} ${fmt(v, 1, " °C")}`).join(" · ")],
        ["Valve opens at", c.dead_band_set
          ? `${fmt(c.dead_band, 0, "%")} <small>set in the room's settings</small>`
          : c.dead_band_measured
          ? `${fmt(c.dead_band, 0, "%")} <small>measured: no heat up to there</small>`
          : `${fmt(c.dead_band, 0, "%")} <small>${c.opening_tested ? "standard: the opening test saw no rise" : "standard, until a séance measures it"}</small>`],
        ["Valve curve", `${c.use_model === false ? "standard (model not used for heating)" : `n = ${fmt(c.curve_n, 1, "")}`} <small>50% heat at ${fmt(c.dead_band + (100 - c.dead_band) * (1 - Math.pow(0.5, 1 / (c.curve_n || 6))), 0, "%")} open</small>`],
        ["Warm-up", c.warmup_rate != null ? `${fmt(c.warmup_rate, 1, " °C/h")} <small>after ${fmt(c.warmup_delay_min, 0, " min")}; times the séance's reheat</small>` : "<small>not measured yet</small>"],
        ["Cooling", c.cool_tau_h != null ? `time constant ${fmt(c.cool_tau_h, 0, " h")} <small>to outside; longer holds heat better</small>` : "<small>not measured yet</small>"],
        ...(c.use_schedule
          ? [["Next change", ago(c.next_change)], ...sched]
          : [["Schedule", "off <small>holds what you set; switch on in the room's settings</small>"]]),
      ])}</section>`;
  }

  _health(room, hist) {
    const gaps = hist ? hist.gaps : [];
    const missing = gaps.reduce((a, g) => a + (g.end - g.start), 0) / 60;
    return `<section><h2>Data health</h2>${table([
      ["Samples", `${room.samples.toLocaleString()} minutes`],
      ["Database", this._db ? `${(this._db.bytes / 1048576).toFixed(1)} MB <small>${esc(this._db.path)}</small>` : "–"],
      ["Gaps in range", gaps.length ? `${gaps.length}, ${duration(missing)} in total` : "none"],
      ["Room sensor", room.readings?.room_stale ? '<span class="issues">stale</span>' : "reporting"],
      ["Open issues", room.issues.length ? `<span class="issues">${room.issues.map(esc).join(", ")}</span>` : "none"],
    ])}</section>`;
  }

  _exportSection() {
    const today = new Date().toISOString().slice(0, 10);
    const weekAgo = new Date(Date.now() - 6 * 86400000).toISOString().slice(0, 10);
    return `<section><h2>Export</h2>
      <div class="row">
        <input type="date" id="from" value="${weekAgo}"> to <input type="date" id="to" value="${today}">
        <select id="format"><option value="csv">CSV</option><option value="json">JSON</option></select>
        <button id="export">Download</button>
      </div>
      <p><small>Raw one-minute rows, at most 31 days at a time.</small> <span id="export-result" class="issues"></span></p></section>`;
  }
}

if (!customElements.get("thermomancer-panel")) customElements.define("thermomancer-panel", ThermomancerPanel);
