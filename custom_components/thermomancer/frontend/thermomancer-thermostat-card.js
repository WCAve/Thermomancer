// Thermomancer thermostat card. Registered automatically by the integration.
//   type: custom:thermomancer-thermostat-card
//   entity: climate.slaapkamer
//   ring_step: 0.5        # °C per step when dragging the ring
//   button_step: 0.5      # °C per press of − and +
//   show_presets: true    # comfort / eco / away buttons
//
// The ring is a bar that fills up to the target. Grab it anywhere and drag
// around it: the target moves by how far you drag, from where it was. A tap
// changes nothing. Off holds the room at its lowest comfort temperature and
// Heat brings the previous target back; the TRV itself is never switched off.

const SWEEP = 270; // degrees of the ring
const START = 135; // where the ring starts, clockwise from 3 o'clock
const R = 80; // ring radius; the view is 200 × 180 with the ring centred on (100, 100)
const VIEW_W = 200;
const VIEW_H = 180;
const DEFAULTS = { ring_step: 0.5, button_step: 0.5, show_presets: true, ring_width: 22 };
const SEANCE_COLOR = "#e600ff";
const PRESET_NAMES = { comfort: "Comfort", eco: "Eco", away: "Away" };
const BLOCKED = {
  learn_only: "Learn only: Thermomancer is learning, not heating",
  control_stopped: "Stopped after an outside change: press Heat or Off",
};

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function polar(deg, r = R) {
  const a = (deg * Math.PI) / 180;
  return [100 + r * Math.cos(a), 100 + r * Math.sin(a)];
}

function arc(fromDeg, toDeg, r = R) {
  if (toDeg - fromDeg < 0.01) return "";
  const [x1, y1] = polar(fromDeg, r);
  const [x2, y2] = polar(toDeg, r);
  const large = toDeg - fromDeg > 180 ? 1 : 0;
  return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
}

function snap(value, step, min, max) {
  const v = Math.round((value - min) / step) * step + min;
  return Math.min(max, Math.max(min, Math.round(v * 100) / 100));
}

function fmtTemp(v) {
  return v == null || Number.isNaN(Number(v)) ? "–" : Number(v).toFixed(1);
}

function clock(iso, sameDayAs = new Date()) {
  if (!iso) return "";
  const d = new Date(iso);
  const opts = { hour: "2-digit", minute: "2-digit" };
  if (d.toDateString() !== new Date(sameDayAs).toDateString()) opts.weekday = "short";
  return d.toLocaleString([], opts);
}

class ThermomancerThermostatCard extends HTMLElement {
  static getConfigForm() {
    return {
      schema: [
        { name: "entity", required: true, selector: { entity: { domain: "climate", integration: "thermomancer" } } },
        { name: "name", selector: { text: {} } },
        {
          type: "grid",
          name: "",
          schema: [
            { name: "ring_step", selector: { number: { min: 0.1, max: 2, step: 0.1, mode: "box", unit_of_measurement: "°C" } } },
            { name: "button_step", selector: { number: { min: 0.1, max: 2, step: 0.1, mode: "box", unit_of_measurement: "°C" } } },
          ],
        },
        { name: "show_presets", selector: { boolean: {} } },
      ],
      computeLabel: (s) =>
        ({
          entity: "Thermostat",
          name: "Name",
          ring_step: "Ring step",
          button_step: "− / + step",
          show_presets: "Show preset buttons",
        })[s.name],
    };
  }

  static getStubConfig(hass) {
    const entity = Object.keys(hass.states).find(
      (id) => id.startsWith("climate.") && "seance_active" in hass.states[id].attributes,
    );
    return { entity: entity || "", ring_step: 0.5, button_step: 0.5, show_presets: true };
  }

  setConfig(config) {
    if (!config || !config.entity) throw new Error("Pick a Thermomancer thermostat (entity).");
    this._config = { ...DEFAULTS, ...config };
    this._config.ring_step = Math.max(0.1, Number(this._config.ring_step) || DEFAULTS.ring_step);
    this._config.button_step = Math.max(0.1, Number(this._config.button_step) || DEFAULTS.button_step);
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this._build();
    }
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const st = hass.states[this._config?.entity];
    // Drop a pending value once Home Assistant reports it (or after a while).
    if (this._pending != null && st) {
      const reported = Number(st.attributes.temperature);
      if (Math.abs(reported - this._pending) < 0.01 || Date.now() - this._pendingAt > 5000) this._pending = null;
    }
    if (!this._drag) this._render();
  }

  getCardSize() {
    return this._config?.show_presets ? 7 : 6;
  }

  getGridOptions() {
    return { columns: 6, rows: this._config?.show_presets ? 7 : 6, min_columns: 4, min_rows: 5 };
  }

  // ------------------------------------------------------------------ state

  get _state() {
    return this._hass?.states[this._config.entity];
  }

  _range() {
    const a = this._state?.attributes || {};
    const min = Number(a.min_temp ?? 7);
    const max = Number(a.max_temp ?? 30);
    return [min, max > min ? max : min + 1];
  }

  _target() {
    if (this._drag) return this._drag.value;
    if (this._pending != null) return this._pending;
    return Number(this._state?.attributes.temperature);
  }

  _locked() {
    return Boolean(this._state?.attributes.seance_active) || this._state?.state === "unavailable";
  }

  _fraction(value) {
    const [min, max] = this._range();
    return Math.min(1, Math.max(0, (value - min) / (max - min)));
  }

  // --------------------------------------------------------------- services

  _call(service, data) {
    return this._hass
      .callService("climate", service, { entity_id: this._config.entity, ...data })
      .catch(() => {}); // Home Assistant shows the error itself
  }

  _setTarget(value) {
    this._pending = value;
    this._pendingAt = Date.now();
    this._render();
    clearTimeout(this._debounce);
    this._debounce = setTimeout(() => this._call("set_temperature", { temperature: value }), 600);
  }



  // ------------------------------------------------------------------- drag

  _angleAt(ev) {
    const box = this._svg.getBoundingClientRect();
    // The view is 200 wide and 180 high (viewBox "0 0 200 180"), centred on (100, 100).
    const x = ((ev.clientX - box.left) / box.width) * VIEW_W - 100;
    const y = ((ev.clientY - box.top) / box.height) * VIEW_H - 100;
    return (Math.atan2(y, x) * 180) / Math.PI;
  }

  _onDown(ev) {
    // Mouse and pen only. Browsers ignore touch-action on SVG shapes, so a finger on the
    // ring would start a page scroll that cancels the drag; on touch screens the ring is
    // left to scrolling, and − / + and the presets set the temperature.
    if (ev.pointerType === "touch" || ev.button > 0) return;
    if (this._locked() || !this._state) return;
    ev.preventDefault();
    this._hit.setPointerCapture(ev.pointerId);
    const start = this._target();
    this._drag = { id: ev.pointerId, last: this._angleAt(ev), turned: 0, start, value: start };
    this._root.classList.add("dragging");
  }

  _onMove(ev) {
    const d = this._drag;
    if (!d || ev.pointerId !== d.id) return;
    const angle = this._angleAt(ev);
    let delta = angle - d.last;
    if (delta > 180) delta -= 360;
    if (delta < -180) delta += 360;
    d.last = angle;
    d.turned += delta;
    const [min, max] = this._range();
    const raw = d.start + (d.turned / SWEEP) * (max - min);
    d.value = snap(raw, this._config.ring_step, min, max);
    // Don't wind up past the ends: dragging back starts moving again at once.
    if (raw < min) d.turned = ((min - d.start) / (max - min)) * SWEEP;
    if (raw > max) d.turned = ((max - d.start) / (max - min)) * SWEEP;
    this._render();
  }

  _onUp(ev) {
    const d = this._drag;
    if (!d || ev.pointerId !== d.id) return;
    this._drag = null;
    this._root.classList.remove("dragging");
    // A cancelled drag (the browser took the pointer over) changes nothing.
    if (ev.type !== "pointercancel" && Math.abs(d.value - d.start) >= 0.01) {
      this._pending = d.value;
      this._pendingAt = Date.now();
      clearTimeout(this._debounce);
      this._call("set_temperature", { temperature: d.value });
    }
    this._render();
  }

  _step(sign) {
    if (this._locked() || !this._state) return;
    const [min, max] = this._range();
    const step = this._config.button_step;
    const next = Math.round((this._target() + sign * step) * 100) / 100;
    this._setTarget(Math.min(max, Math.max(min, next)));
  }

  // ----------------------------------------------------------------- render

  _build() {
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        ha-card { height: 100%; box-sizing: border-box; padding: 12px 16px 16px; display: flex; flex-direction: column; align-items: center; }
        .title { align-self: stretch; font-size: 16px; font-weight: 500; color: var(--primary-text-color); display: flex; justify-content: space-between; gap: 8px; }
        .title small { font-weight: 400; color: var(--secondary-text-color); }
        .dial { position: relative; width: 100%; max-width: 320px; aspect-ratio: 1 / 0.9; margin-top: 4px; }
        svg { width: 100%; height: 100%; overflow: visible; user-select: none; -webkit-user-select: none; }
        .track { fill: none; stroke: var(--secondary-background-color, #e5e5e5); stroke-linecap: round; }
        .fill { fill: none; stroke: var(--ring); stroke-linecap: round; transition: stroke 0.3s; }
        .dragging .fill { transition: none; }
        .hit { fill: none; stroke: transparent; stroke-linecap: round; pointer-events: stroke; }
        @media (any-pointer: fine) {
          .hit { cursor: grab; }
          .dragging .hit { cursor: grabbing; }
          .locked .hit { cursor: not-allowed; }
        }
        .now { fill: var(--card-background-color, #fff); stroke: var(--primary-text-color); stroke-width: 2.5; }
        .center { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; pointer-events: none; padding-bottom: 6%; }
        .action { font-size: 14px; color: var(--secondary-text-color); min-height: 18px; }
        .target { font-size: 56px; line-height: 1.05; font-weight: 400; color: var(--primary-text-color); font-variant-numeric: tabular-nums; }
        .target sup { font-size: 22px; margin-left: 2px; vertical-align: super; }
        .room { font-size: 14px; color: var(--secondary-text-color); }
        .badge { margin-top: 10px; max-width: 100%; box-sizing: border-box; text-align: center; font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 12px; color: #fff; background: ${SEANCE_COLOR}; display: none; }
        .seance .badge, .planned .badge { display: inline-block; }
        /* The ring's ends sit at 135° and 45° (y ≈ 157 of 180 in the view). The steppers go between
           them, side by side under the numbers, small enough to clear the end caps at any width. */
        .steppers { position: absolute; left: 0; right: 0; top: 80%; display: flex; justify-content: center; gap: clamp(8px, 5%, 16px); }
        .steppers button { width: clamp(34px, 13%, 44px); height: clamp(34px, 13%, 44px); font-size: 20px; }
        button { font: inherit; color: var(--primary-text-color); background: none; border: 1px solid var(--divider-color); border-radius: 50%; width: 44px; height: 44px; font-size: 22px; line-height: 1; cursor: pointer; display: grid; place-items: center; -webkit-tap-highlight-color: transparent; }
        button:disabled { opacity: 0.35; cursor: not-allowed; }
        .row { display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; justify-content: center; }
        .row button { width: auto; height: 36px; border-radius: 18px; padding: 0 16px; font-size: 14px; }
        .row button.on { background: var(--ring); border-color: var(--ring); color: #fff; }
        .note { margin-top: 8px; font-size: 12px; color: var(--secondary-text-color); text-align: center; min-height: 0; }
        .seance .fill { filter: drop-shadow(0 0 6px ${SEANCE_COLOR}); animation: pulse 2s ease-in-out infinite; }
        @keyframes pulse { 50% { opacity: 0.65; } }
        @media (prefers-reduced-motion: reduce) { .seance .fill { animation: none; } }
      </style>
      <ha-card>
        <div class="title"><span class="name"></span><small class="ctl"></small></div>
        <div class="dial">
          <svg viewBox="0 0 200 180">
            <path class="track"></path>
            <path class="fill"></path>
            <circle class="now" r="4"></circle>
            <path class="hit"></path>
          </svg>
          <div class="center">
            <div class="action"></div>
            <div class="target"></div>
            <div class="room"></div>
          </div>
          <div class="steppers">
            <button class="minus" aria-label="Lower">−</button>
            <button class="plus" aria-label="Raise">+</button>
          </div>
        </div>
        <div class="badge"></div>
        <div class="row modes">
          <button class="mode" data-mode="off">Off</button>
          <button class="mode" data-mode="heat">Heat</button>
        </div>
        <div class="row presets"></div>
        <div class="note"></div>
      </ha-card>`;
    const $ = (s) => this.shadowRoot.querySelector(s);
    this._root = $("ha-card");
    this._svg = $("svg");
    this._hit = $(".hit");
    this._hit.addEventListener("pointerdown", (e) => this._onDown(e));
    this._hit.addEventListener("pointermove", (e) => this._onMove(e));
    this._hit.addEventListener("pointerup", (e) => this._onUp(e));
    this._hit.addEventListener("pointercancel", (e) => this._onUp(e));
    $(".minus").addEventListener("click", () => this._step(-1));
    $(".plus").addEventListener("click", () => this._step(1));
    this.shadowRoot.querySelectorAll(".mode").forEach((b) =>
      b.addEventListener("click", () => {
        if (!this._locked()) this._call("set_hvac_mode", { hvac_mode: b.dataset.mode });
      }),
    );
    $(".presets").addEventListener("click", (e) => {
      const p = e.target.closest("button")?.dataset.preset;
      if (p && !this._locked()) this._call("set_preset_mode", { preset_mode: p });
    });
  }

  _render() {
    if (!this.shadowRoot || !this._config) return;
    const $ = (s) => this.shadowRoot.querySelector(s);
    const st = this._state;
    const cfg = this._config;
    const w = cfg.ring_width;
    $(".track").setAttribute("d", arc(START, START + SWEEP));
    $(".track").setAttribute("stroke-width", w);
    $(".hit").setAttribute("d", arc(START, START + SWEEP));
    $(".hit").setAttribute("stroke-width", w * 2.2);
    $(".fill").setAttribute("stroke-width", w);

    if (!st) {
      $(".name").textContent = cfg.name || cfg.entity;
      $(".target").textContent = "–";
      $(".action").textContent = "Not found";
      return;
    }
    const a = st.attributes;
    const seance = Boolean(a.seance_active);
    const off = st.state === "off";
    const target = this._target();
    const color = seance
      ? SEANCE_COLOR
      : off
        ? "var(--state-climate-off-color, #8a8a8a)"
        : "var(--state-climate-heat-color, #ff8100)";
    this._root.style.setProperty("--ring", color);
    const planned = !seance && Boolean(a.seance_planned_start);
    this._root.classList.toggle("seance", seance);
    this._root.classList.toggle("planned", planned);
    this._root.classList.toggle("locked", this._locked());

    $(".name").textContent = cfg.name || a.friendly_name || cfg.entity;
    $(".ctl").textContent = a.control_active ? (a.controller === "planner" ? "Predictive" : "PI") : "";
    const end = START + this._fraction(target) * SWEEP;
    $(".fill").setAttribute("d", arc(START, end));
    const now = Number(a.current_temperature);
    const dot = $(".now");
    if (Number.isFinite(now)) {
      const [x, y] = polar(START + this._fraction(now) * SWEEP);
      dot.setAttribute("cx", x);
      dot.setAttribute("cy", y);
      dot.style.display = "";
    } else dot.style.display = "none";

    const actions = { heating: "Heating", idle: "Idle", off: off ? "Off" : "Not controlling" };
    $(".action").textContent = seance ? "Séance" : off ? "Off" : actions[a.hvac_action] || "";
    $(".target").innerHTML = `${esc(fmtTemp(target))}<sup>°C</sup>`;
    $(".room").textContent = Number.isFinite(now) ? `Room ${fmtTemp(now)} °C` : "";
    const phase = a.seance_phase === "recovering" ? "reheating" : "running";
    $(".badge").textContent = seance
      ? `Séance ${phase} · until ${clock(a.seance_until)}`
      : planned
        ? `Séance planned · ${clock(a.seance_planned_start)}–${clock(a.seance_until, a.seance_planned_start)}`
        : "";

    const locked = this._locked();
    const [min, max] = this._range();
    $(".minus").disabled = locked || target <= min;
    $(".plus").disabled = locked || target >= max;
    this.shadowRoot.querySelectorAll(".mode").forEach((b) => {
      b.disabled = locked;
      b.classList.toggle("on", b.dataset.mode === st.state);
    });

    const presets = $(".presets");
    presets.style.display = cfg.show_presets && (a.preset_modes || []).length ? "" : "none";
    if (cfg.show_presets) {
      const html = (a.preset_modes || [])
        .map(
          (p) =>
            `<button data-preset="${esc(p)}" class="${p === a.preset_mode ? "on" : ""}" ${locked ? "disabled" : ""}>${esc(PRESET_NAMES[p] || p)}</button>`,
        )
        .join("");
      if (presets.innerHTML !== html) presets.innerHTML = html;
    }

    let note = "";
    if (seance) note = "Controls are locked while the séance runs.";
    else if (a.blocked_reason && BLOCKED[a.blocked_reason]) note = BLOCKED[a.blocked_reason];
    else if (a.safety_rule) note = `Safety: ${String(a.safety_rule).replace("_", " ")}`;
    $(".note").textContent = note;
  }
}

if (!customElements.get("thermomancer-thermostat-card")) {
  customElements.define("thermomancer-thermostat-card", ThermomancerThermostatCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "thermomancer-thermostat-card",
    name: "Thermomancer thermostat",
    description: "A room thermostat with a ring you can grab anywhere and drag.",
    preview: true,
  });
}
