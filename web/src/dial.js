// The CARVIS dial mark: a ring of rays, the iPhone app's dial (Figma 52:249) drawn small for the desk. It is decorative
// only (aria-hidden) and tells the manager nothing that the page does not also say in words. Each ray moves on its own:
// a slow breath at rest, a comet sweep while CARVIS is reading, an uneven field that answers typing on the sign-in
// screen, a clean locked ring on success and a brief contraction on an error. Poses never cut: every ray eases toward
// its new target (`smoothToward`), so a change of mode is always a morph.
//
// The field is pure (tested in tests/dial.test.mjs); the DOM part below draws it into an <svg> of <line> elements with
// attributes only (no style attribute, so the page's policy holds). With prefers-reduced-motion the mark holds a still
// pose per mode, and nothing runs while the tab is hidden.

const TAU = Math.PI * 2;

export const MODES = Object.freeze(["rest", "idle", "busy", "listen", "success", "error"]);

/** A smooth, deterministic organic length per ray (0.4–1), like the artwork's uneven rays. */
export function baseLengths(count) {
  const out = [];
  for (let i = 0; i < count; i += 1) {
    const a = (i / count) * TAU;
    const smooth = 0.6 * Math.sin(3 * a + 0.7) + 0.4 * Math.sin(7 * a + 2.1);
    const jitter = Math.sin(i * 12.9898) * 43758.5453;
    const hash = jitter - Math.floor(jitter);
    out.push(Math.min(1, Math.max(0.4, 0.7 + 0.22 * smooth + 0.3 * (hash - 0.5))));
  }
  return out;
}

/** Angular distance travelled from `from` forward to `to`, in [0, 2π). */
function behind(from, to) {
  const d = (from - to) % TAU;
  return d < 0 ? d + TAU : d;
}

/**
 * Where ray `i` of `count` wants to be at time `t` (seconds) in `mode`: `{length, alpha}`, length relative to the full
 * ray (0–1.6), alpha 0–1. `base` is the ray's own resting length; `energy` (0–1) is the typing energy in "listen";
 * `since` is the seconds since the mode began (the lock's overshoot and the error's recovery use it).
 */
export function fieldAt(mode, i, count, base, t, { energy = 0, since = 0 } = {}) {
  const a = (i / count) * TAU;
  switch (mode) {
    case "idle": {
      const breath = 0.93 + 0.07 * Math.sin((t * TAU) / 4.2);
      const shimmer = 0.07 * Math.sin(t * 1.7 + i * 0.9) * Math.sin(t * 2.3 + i * 0.37);
      return { length: base * breath + shimmer, alpha: 0.62 + 0.3 * base + shimmer };
    }
    case "busy": {
      const head = (t * TAU) / 1.25;
      const d = behind(head, a);
      const tail = Math.exp(-d * 1.6);
      const flicker = 0.05 * Math.sin(t * 11 + i * 2.1);
      return { length: base * 0.55 + 0.62 * tail + flicker, alpha: 0.28 + 0.72 * tail };
    }
    case "listen": {
      const e = Math.min(1, Math.max(0, energy));
      const n = 0.5 + 0.5 * Math.sin(t * 9.1 + i * 1.31) * Math.sin(t * 5.3 + i * 0.53 + 1.7);
      const wave = 0.5 + 0.5 * Math.sin(t * 3.1 - a * 2);
      return { length: base * (0.86 + 0.06 * wave) + e * 0.72 * n, alpha: 0.6 + 0.25 * base + 0.25 * e * n };
    }
    case "success": {
      const s = since <= 0 ? 0 : 1 - Math.exp(-9 * since) * Math.cos(14 * since);
      const flash = Math.exp(-since * 3.2);
      return { length: base + (0.62 - base) * s, alpha: Math.min(1, 0.82 + 0.18 * flash) };
    }
    case "error": {
      const recover = Math.min(1, since / 0.9);
      const k = 0.4 + 0.6 * recover;
      return { length: base * k * (i % 2 === 0 ? 1 : 0.55 + 0.45 * recover), alpha: 0.45 + 0.4 * recover };
    }
    default: // rest: the artwork, unchanged
      return { length: base, alpha: 0.6 + 0.35 * base };
  }
}

/** One step of a critically damped ease toward `target` (time constant `tau` seconds). */
export function smoothToward(current, target, dt, tau = 0.09) {
  if (!(dt > 0)) return current;
  return target + (current - target) * Math.exp(-dt / tau);
}

// --- the drawn mark ------------------------------------------------------------------------------------------------

const SVG = "http://www.w3.org/2000/svg";
const live = new Set();
let frame = null;
let last = 0;

function reducedMotion() {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function tick(now) {
  frame = null;
  const dt = last ? Math.min(0.05, (now - last) / 1000) : 0.016;
  last = now;
  let any = false;
  for (const dial of live) {
    if (!dial.svg.isConnected) continue;
    any = true;
    dial.draw(now / 1000, dt);
  }
  if (any && !document.hidden) frame = requestAnimationFrame(tick);
  else last = 0;
}

function wake() {
  if (frame === null && !document.hidden && !reducedMotion()) frame = requestAnimationFrame(tick);
}

if (typeof document !== "undefined") document.addEventListener("visibilitychange", wake);

/**
 * A dial mark: `new DialMark({ rays, inner, reach })`, then put `dial.svg` in the page. `mode` is one of MODES;
 * `pulse()` adds typing energy. The same instance can be moved between renders; it keeps moving.
 */
export class DialMark {
  constructor({ rays = 48, inner = 30, reach = 17, stroke = 1.5, className = "dial" } = {}) {
    this.count = rays;
    this.inner = inner;
    this.reach = reach;
    this.base = baseLengths(rays);
    this.length = this.base.slice();
    this.alpha = this.base.map(() => 0.8);
    this.energy = 0;
    this.modeName = "rest";
    this.since = 0;
    this.svg = document.createElementNS(SVG, "svg");
    this.svg.setAttribute("viewBox", "0 0 100 100");
    this.svg.setAttribute("aria-hidden", "true");
    this.svg.setAttribute("focusable", "false");
    this.svg.setAttribute("class", className);
    this.lines = [];
    for (let i = 0; i < rays; i += 1) {
      const line = document.createElementNS(SVG, "line");
      line.setAttribute("stroke", "currentColor");
      line.setAttribute("stroke-width", String(stroke));
      line.setAttribute("stroke-linecap", "round");
      this.svg.append(line);
      this.lines.push(line);
    }
    live.add(this);
    this.#paint(0, true);
  }

  get mode() {
    return this.modeName;
  }

  set mode(value) {
    const next = MODES.includes(value) ? value : "idle";
    if (next === this.modeName) return;
    this.modeName = next;
    this.since = 0;
    this.svg.dataset.mode = next;
    if (reducedMotion()) this.#paint(0, true);
    else wake();
  }

  /** Typing energy for "listen": each keystroke lifts the field, which then falls away. */
  pulse(amount = 0.55) {
    this.energy = Math.min(1, this.energy + amount);
    wake();
  }

  draw(t, dt) {
    if (reducedMotion()) return;
    this.since += dt;
    this.energy *= Math.exp(-dt / 0.42);
    this.#paint(t, false, dt);
  }

  /** Re-attach to the frame loop (after the svg was put back in the page). */
  attach() {
    if (reducedMotion()) this.#paint(0, true);
    else wake();
    return this.svg;
  }

  #paint(t, snap, dt = 0.016) {
    const still = snap || reducedMotion();
    for (let i = 0; i < this.count; i += 1) {
      // A still pose per mode: the motion-free reading of each state.
      const target = still
        ? fieldAt(this.modeName === "busy" || this.modeName === "listen" ? "idle" : this.modeName, i, this.count, this.base[i], 0,
          { since: 10 })
        : fieldAt(this.modeName, i, this.count, this.base[i], t, { energy: this.energy, since: this.since });
      const len = Math.max(0.05, Math.min(1.6, target.length));
      const alpha = Math.max(0.12, Math.min(1, target.alpha));
      this.length[i] = still ? len : smoothToward(this.length[i], len, dt, 0.085);
      this.alpha[i] = still ? alpha : smoothToward(this.alpha[i], alpha, dt, 0.12);
      const a = (i / this.count) * TAU - Math.PI / 2;
      const r1 = this.inner;
      const r2 = this.inner + this.reach * this.length[i];
      const cos = Math.cos(a);
      const sin = Math.sin(a);
      const line = this.lines[i];
      line.setAttribute("x1", (50 + r1 * cos).toFixed(2));
      line.setAttribute("y1", (50 + r1 * sin).toFixed(2));
      line.setAttribute("x2", (50 + r2 * cos).toFixed(2));
      line.setAttribute("y2", (50 + r2 * sin).toFixed(2));
      line.setAttribute("opacity", this.alpha[i].toFixed(3));
    }
  }
}
