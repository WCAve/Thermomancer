// Thermomancer room card. Registered automatically by the integration.
//   type: custom:thermomancer-card
//   room: Woonkamer        # room name or id; defaults to the first room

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

const REFRESH_MS = 60_000;

const BLOCKED = {
  learn_only: "Learn only",
  control_stopped: "Stopped after an outside change; press Heat or Off",
  seance_running: "Paused for the séance",
};

class ThermomancerCard extends HTMLElement {
  constructor() {
    super();
    upgradeProperties(this, ["hass"]);
  }

  setConfig(config) {
    this._config = config || {};
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    if (this._hass && this.isConnected) this._load();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._load();
  }

  connectedCallback() {
    this._timer = setInterval(() => this._load(), REFRESH_MS);
    if (this._hass) this._load();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  getCardSize() {
    return 5;
  }

  static getStubConfig() {
    return {};
  }

  async _load() {
    if (!this._hass || !this._config || this._busy) return;
    this._busy = true;
    try {
      await chartReady;
      const { rooms } = await this._hass.callWS({ type: "thermomancer/rooms" });
      const want = this._config.room;
      const room = rooms.find((r) => !want || r.name === want || r.id === want);
      if (!room) {
        this._render(null, null, want ? `No Thermomancer room called “${want}”.` : "No rooms yet.");
        return;
      }
      const history = await this._hass.callWS({ type: "thermomancer/history", room_id: room.id, hours: 24 });
      this._render(room, history);
    } catch (err) {
      if (!esc) {
        this.shadowRoot.textContent = `Thermomancer couldn't load its chart code: ${err.message || err}`;
        return;
      }
      this._render(null, null, `Thermomancer: ${err.message || err}`);
    } finally {
      this._busy = false;
    }
  }

  _open() {
    if (!this._room) return;
    history.pushState(null, "", `/thermomancer?room=${encodeURIComponent(this._room.id)}`);
    window.dispatchEvent(new CustomEvent("location-changed"));
  }

  _render(room, hist, error) {
    this._room = room;
    const root = this.shadowRoot;
    if (!room) {
      root.innerHTML = `<ha-card><div class="pad">${esc(error)}</div></ha-card>`;
      return;
    }
    const r = room.readings || {};
    const c = room.control;
    const m = room.model;
    const s = hist.series;
    const now = Date.now() / 1000;
    const bands = [
      ...hist.segments.map((g) => ({ start: g.start, end: g.end + 60, color: modeColor(g.mode) })),
      ...aircoBands(hist.airco),
      ...aircoBands(hist.doors),
      ...aircoBands(hist.showers),
    ];
    const forecast = room.shadow.forecast_1h != null
      ? { name: "Forecast", color: COLORS.predicted, t: [now, now + 3600, now + 10800], v: [r.room, room.shadow.forecast_1h, room.shadow.forecast_3h], dash: "4 3" }
      : null;
    const svg = chart({
      width: 480,
      height: 150,
      start: now - 86400,
      end: forecast ? now + 10800 : now,
      bands,
      lines: [{ t: now }],
      series: [
        { name: "Room", color: COLORS.room, t: s.t, v: s.room, width: 2 },
        { name: "Radiator", color: COLORS.radiator, t: s.t, v: s.radiator, width: 1 },
        { name: "Valve", color: COLORS.valve, t: s.t, v: s.valve, axis: "right", width: 1 },
        ...(forecast ? [forecast] : []),
      ],
      rightRange: [0, 100],
    });
    let status;
    if (room.seance.planned) {
      status = `Séance planned from ${new Date(room.seance.start).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}`;
    } else if (room.seance.phase !== "off") {
      status = `Séance: ${room.seance.phase}${room.seance.valve != null ? `, valve ${room.seance.valve}%` : ""}`;
    } else if (c.active) {
      status = `Heating by ${c.controller === "planner" ? "plan" : "PI"}, valve ${fmt(c.valve, 0, "%")}`;
    } else if (c.hvac_on) {
      status = BLOCKED[c.blocked] || "Waiting";
    } else {
      status = "Off";
    }
    const chips = [
      m ? `Confidence ${m.confidence}%` : "Not learned yet",
      room.shadow.week.scored_3h ? `Shadow ±${fmt(room.shadow.week.rmse_3h, 2)} °C` : null,
      m && m.warmup_minutes != null ? `Warm-up ${m.warmup_minutes} min` : null,
      ...room.issues.map((i) => `⚠ ${i.replace(/_/g, " ")}`),
    ].filter(Boolean);
    root.innerHTML = `
      <style>
        ${CHART_CSS}
        ha-card { padding: 16px; cursor: pointer; }
        .top { display: flex; justify-content: space-between; align-items: baseline; }
        .name { font-size: 18px; font-weight: 500; }
        .temp { font-size: 36px; font-weight: 300; }
        .temp small { font-size: 14px; color: var(--secondary-text-color); }
        .status { color: var(--secondary-text-color); margin: 2px 0 8px; }
        .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
        .chips span { font-size: 12px; padding: 2px 8px; border-radius: 10px; background: var(--secondary-background-color); }
        .pad { padding: 16px; }
      </style>
      <ha-card>
        <div class="top">
          <span class="name">${esc(this._config.title || room.name)}</span>
          <span class="temp">${fmt(r.room, 1)}<small> °C → ${fmt(c.target, 1)} °C</small></span>
        </div>
        <div class="status">${esc(status)}${c.preset ? ` · ${esc(c.preset)}` : c.override_until || (c.use_schedule === false) ? " · manual" : ""}</div>
        ${svg}
        <div class="chips">${chips.map((x) => `<span>${esc(x)}</span>`).join("")}</div>
      </ha-card>`;
    root.querySelector("ha-card").addEventListener("click", () => this._open());
  }
}

if (!customElements.get("thermomancer-card")) {
  customElements.define("thermomancer-card", ThermomancerCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "thermomancer-card",
    name: "Thermomancer room",
    description: "A room's temperature, forecast, séance and control status.",
    preview: true,
  });
}
