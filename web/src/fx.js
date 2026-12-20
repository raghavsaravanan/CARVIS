// The dashboard's motion and feedback on the page (the values are in motion.js): view transitions with a fallback,
// list arrivals, rolling numbers, the toast and the confirmation dialog. Everything here is presentation: no request is
// sent and no rule is decided. Styles are set through the CSSOM and the Web Animations API, never a style attribute,
// so the page's policy (`style-src 'self'`) holds. With prefers-reduced-motion only cross-fades remain.

import { Motion, rollValue, staggerDelay } from "./motion.js";
import { icon } from "./icons.js";

export function reducedMotion() {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/**
 * Runs `update` (which replaces the view) as a view transition where the browser has them: a slide in `direction`
 * (forward | back | same), or a cross-fade with reduced motion. Elsewhere the update simply happens.
 */
export function transition(update, direction = "same") {
  const html = document.documentElement;
  if (typeof document.startViewTransition !== "function") {
    update();
    return;
  }
  html.dataset.nav = reducedMotion() ? "fade" : direction;
  try {
    const vt = document.startViewTransition(update);
    vt.finished.finally(() => {
      if (html.dataset.nav) delete html.dataset.nav;
    });
  } catch {
    update();
  }
}

/** The elements marked `data-arrive` inside `root` rise into place one after another (once per view). */
export function arrive(root) {
  if (reducedMotion()) return;
  const items = root.querySelectorAll("[data-arrive]");
  items.forEach((el, index) => {
    el.animate([{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "none" }], {
      duration: 420, delay: staggerDelay(index), easing: "cubic-bezier(.2,.7,.2,1)", fill: "backwards",
    });
  });
}

/**
 * Numbers marked `data-roll="<key>"` roll from the value last shown under that key (`memory`, a Map) to their own
 * text. The final value is in the text from the start, so assistive technology reads the real number.
 */
export function rollNumbers(root, memory) {
  for (const el of root.querySelectorAll("[data-roll]")) {
    const key = el.dataset.roll;
    const to = Number(el.textContent);
    if (!Number.isFinite(to)) continue;
    const from = memory.has(key) ? memory.get(key) : 0;
    memory.set(key, to);
    if (from === to || reducedMotion()) continue;
    const start = performance.now();
    const shown = document.createElement("span");
    shown.setAttribute("aria-hidden", "true");
    const real = document.createElement("span");
    real.className = "visually-hidden";
    real.textContent = String(to);
    el.replaceChildren(shown, real);
    const step = (now) => {
      const p = Math.min(1, (now - start) / Motion.roll);
      shown.textContent = String(rollValue(from, to, p));
      if (p < 1 && el.isConnected) requestAnimationFrame(step);
      else if (el.isConnected) el.textContent = String(to); // one plain number again once it has landed
    };
    requestAnimationFrame(step);
  }
}

// --- toast ------------------------------------------------------------------------------------------------------------

let toastRegion = null;
let toastTimer = null;

/** A short confirmation at the bottom of the page ("Link copied"), announced politely; one at a time. */
export function toast(message, tone = "done") {
  if (!toastRegion) {
    toastRegion = document.createElement("div");
    toastRegion.className = "toast-region";
    toastRegion.setAttribute("role", "status");
    toastRegion.setAttribute("aria-live", "polite");
    document.body.append(toastRegion);
  }
  const item = document.createElement("p");
  item.className = `toast ${tone}`;
  item.append(icon(tone === "problem" ? "alert" : "checkCircle", { size: 18 }), document.createTextNode(message));
  toastRegion.replaceChildren(item);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    item.classList.add("leaving");
    setTimeout(() => item.remove(), 220);
  }, 2600);
}

// --- confirmation dialog -------------------------------------------------------------------------------------------

/**
 * Asks before a consequential write, in a modal <dialog>: `{title, body, action, tone}`; resolves true only when the
 * manager presses the action. Escape, the backdrop and "Not now" resolve false. Focus starts on the safe choice.
 */
export function confirmDialog({ title, body = [], action, tone = "primary", cancel = "Not now" }) {
  return new Promise((resolve) => {
    const dialog = document.createElement("dialog");
    dialog.className = `confirm ${tone}`;
    dialog.setAttribute("aria-labelledby", "confirm-title");
    const heading = document.createElement("h2");
    heading.id = "confirm-title";
    heading.textContent = title;
    const lines = (Array.isArray(body) ? body : [body]).filter(Boolean).map((text) => {
      const p = document.createElement("p");
      p.textContent = text;
      return p;
    });
    const keep = document.createElement("button");
    keep.type = "button";
    keep.className = "button secondary";
    keep.textContent = cancel;
    const go = document.createElement("button");
    go.type = "button";
    go.className = `button ${tone === "danger" ? "danger-solid" : "primary"}`;
    go.textContent = action;
    const row = document.createElement("div");
    row.className = "confirm-actions";
    row.append(keep, go);
    dialog.append(heading, ...lines, row);
    let answered = false;
    const finish = (value) => {
      if (answered) return;
      answered = true;
      dialog.classList.add("closing");
      setTimeout(() => {
        dialog.close();
        dialog.remove();
      }, reducedMotion() ? 0 : 160);
      resolve(value);
    };
    keep.addEventListener("click", () => finish(false));
    go.addEventListener("click", () => finish(true));
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      finish(false);
    });
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const r = dialog.getBoundingClientRect();
      const inside = event.clientX >= r.left && event.clientX <= r.right && event.clientY >= r.top && event.clientY <= r.bottom;
      if (!inside) finish(false); // the backdrop
    });
    document.body.append(dialog);
    dialog.showModal();
    keep.focus();
  });
}
