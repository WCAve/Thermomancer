// Thermomancer sidebar panel: every room, and its details.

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

// The séance and plan modes only appear in recordings from before 1.0.
const MODE_NAMES = {
  seance_experimenting: "Séance: experimenting",
  seance_recovering: "Séance: reheating",
  control_planner: "Heating (plan)",
  control_pi: "Heating",
};

const BLOCKED = {
  learn_only: "the room is set to Only record",
  control_stopped: "it stopped (see the notification; press Heat or Off to restart)",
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

function table(rows) {
  return `<table>${rows.map((r) => `<tr>${r.map((c, i) => (i ? `<td>${c}</td>` : `<th>${c}</th>`)).join("")}</tr>`).join("")}</table>`;
}

class ThermomancerPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hours = 24;
    this._roomId = new URLSearchParams(location.search).get("room");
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
    root.getElementById("measure")?.addEventListener("click", () => this._measure(room));
    root.getElementById("export")?.addEventListener("click", () => this._export());
  }

  _sections(room, hist) {
    return [
      this._now(room),
      this._why(room),
      this._telemetry(room, hist),
      this._timeline(hist),
      this._controller(room),
      this._health(room, hist),
      this._exportSection(),
    ].join("");
  }

  _now(room) {
    const r = room.readings || {};
    const c = room.control;
    let control;
    if (c.active) control = `on, valve ${fmt(c.valve, 0, "%")}${c.preheating ? ", preheating for the schedule" : ""}`;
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
      <small>Shaded: heating by Thermomancer (green), missing data (red), the airco, inside doors and showers; séances from before 1.0 (purple, orange while reheating). One point per ${hist.bucket / 60} min.</small></section>`;
  }

  _timeline(hist) {
    if (!hist) return "";
    const rows = hist.segments
      .slice()
      .reverse()
      .map((g) => [
        esc(MODE_NAMES[g.mode] || g.mode),
        `${ago(new Date(g.start * 1000).toISOString())} · ${duration(g.minutes)}`,
      ]);
    return `<section><h2>Heating timeline</h2>
      ${rows.length ? table(rows) : `<p class="empty">Thermomancer didn't heat in this range.</p>`}</section>`;
  }

  _why(room) {
    const w = room.control.why || {};
    const pct = (v) => fmt(v, 0, "%");
    const signed = (v) => `${v >= 0 ? "+" : "−"}${fmt(Math.abs(v), 0, "%")}`;
    const opening = (heat, valve, dead) =>
      heat <= 0
        ? valve > 0
          ? `Nothing asked, so the valve stays at the ${pct(valve)} it always keeps open.`
          : "Nothing asked, so the valve stays shut."
        : `${pct(heat)} of full heat → ${pct(valve)} open <small>(the valve gives no heat up to ${pct(dead)}, so it starts above that)</small>.`;
    const cap = w.quiet_cap != null && w.valve >= w.quiet_cap - 0.5
      ? `<p>Capped at ${pct(w.quiet_cap)}: the room sensor has been silent for over an hour while the TRV's reading moved, so it may have died.</p>`
      : "";
    let body;
    if (w.by === "trv") {
      body = "<p>Only record: the TRV regulates the room with its own thermostat; Thermomancer only watches.</p>";
    } else if (w.by === "stopped") {
      body = `<p>Heating control stopped (${esc(w.reason)}), so the radiator is in frost protection (valve shut). Press Heat or Off on the thermostat to start it again.</p>`;
    } else if (w.by === "released" || w.by === "starting") {
      body = "<p>Thermomancer isn't holding the TRV right now (starting up, or just let go): it's in frost protection, valve shut.</p>";
    } else if (w.by === "safety") {
      const rules = {
        window_open: "A window is open (a sensor, or a sudden drop in temperature), so the valve is shut.",
        frost: "Frost protection: the room is close to freezing, so the valve is fully open.",
        airco_cooling: "The air conditioner is cooling the room, so the valve is shut.",
        too_hot: "The room is at the hard maximum of 27 °C, so the valve is shut.",
        sensor_stale: `The room sensor hasn't reported for 3 hours (or is unavailable), so the valve holds a safe ${pct(w.valve)}.`,
      };
      body = `<p>${esc(rules[w.rule] || `Safety rule: ${w.rule}`)}</p>`;
    } else if (w.by === "dead_band_test") {
      body = `<p>Measuring from which opening the radiator gives heat. ${w.settling ? "The valve is shut until the radiator has cooled down." : `Now trying ${pct(w.valve)}; it opens a little further every ${w.step_minutes} minutes until the radiator warms up.`}</p>`;
    } else if (w.by === "control" && w.pi) {
      const p = w.pi;
      const short = w.target - w.room;
      const raw = p.gap + p.held + p.other_heat;
      body = `<p>${w.hvac_on ? "" : "Off: holding the room at Never colder than. "}${w.preheating ? "Preheating for the schedule's next temperature. " : ""}Target ${fmt(w.target, 1, " °C")}, room ${fmt(w.room, 1, " °C")}. The PI controller adds up how much heat to ask for:</p>
        ${table([
          [short >= 0 ? `${fmt(short, 1, " °C")} below target` : `${fmt(-short, 1, " °C")} above target`, signed(p.gap)],
          ["Built up over time <small>(what the room has needed lately; rises while it's too cold, falls while it's too warm)</small>", signed(p.held)],
          [`Other heat in the room: ${fmt(p.other_kw * 1000, 0, " W")} <small>(oven, PC, TV …: 25% less per kW, at most 30%)</small>`, signed(p.other_heat)],
          [`<b>Heat asked</b>${raw < 0 ? " <small>(below zero counts as none)</small>" : raw > 100 ? " <small>(at most 100%)</small>" : ""}`, `<b>${pct(p.heat)}</b>`],
        ])}
        <p>${opening(p.heat, w.wish ?? w.valve, w.dead_band)}</p>${cap}`;
    } else {
      body = `<p>Valve ${pct(w.valve)}.</p>`;
    }
    const valve = room.readings?.valve;
    return `<section><h2>Why the valve is at ${valve != null ? pct(valve) : "–"}</h2>${body}</section>`;
  }

  _controller(room) {
    const c = room.control;
    const sched = c.schedule.map((e) => [esc(e.time), `${esc(e.preset)} <small>${esc(e.days.length === 7 ? "every day" : e.days.join(", "))}</small>`]);
    return `<section><h2>Controller</h2>
      ${table([
        ["Presets", Object.entries(c.presets).map(([k, v]) => `${esc(k)} ${fmt(v, 1, " °C")}`).join(" · ")],
        ["Valve opens at", `${fmt(c.dead_band, 0, "%")} <small>${c.dead_band_set ? "set in the room's settings" : "standard"}</small> <button id="measure">${c.measuring_dead_band ? "Stop measuring" : "Measure"}</button>`],
        ["Valve limits", `${c.valve_idle > 0 ? `always ${fmt(c.valve_idle, 0, "%")} open, ` : ""}${c.valve_min > 0 ? `at least ${fmt(c.valve_min, 0, "%")} when heating` : "no minimum"}, ${c.valve_max < 100 ? `at most ${fmt(c.valve_max, 0, "%")}` : "no maximum"}`],
        ...(c.use_schedule
          ? [["Next change", ago(c.next_change)], ["Preheat", c.preheat_minutes ? duration(c.preheat_minutes) : "off"], ...sched]
          : [["Schedule", "off <small>holds what you set; switch on in the room's settings</small>"]]),
      ])}<span id="measure-result" class="issues"></span></section>`;
  }

  async _measure(room) {
    try {
      await this._hass.callService("button", "press", {}, { entity_id: room.entities.measure });
      await this._load();
    } catch (err) {
      this.shadowRoot.getElementById("measure-result").textContent = err.message || String(err);
    }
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
