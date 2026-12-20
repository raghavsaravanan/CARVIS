// The dashboard's motion vocabulary, as pure values (tests/motion.test.mjs): the same names and feel as the iPhone app's
// choreography (ios/Carvis/Carvis/Design/CallChoreography.swift), in milliseconds for CSS and the Web Animations API.
// The DOM side is in fx.js. Reduced motion keeps cross-fades only.

export const Motion = Object.freeze({
  /** A view changing (View Transitions): the old view leaves quickly, the new one arrives after it. */
  viewOut: 140,
  viewIn: 260,
  viewInDelay: 60,
  /** Items arriving together: each one this much after the previous, never more than `staggerCap` in total. */
  stagger: 38,
  staggerCap: 420,
  /** A number rolling to its value on the overview. */
  roll: 900,
  /** The "You're in" moment after sign-in, and its reduced-motion form. */
  welcome: 1150,
  welcomeReduced: 450,
});

export function easeOutCubic(t) {
  const x = Math.min(1, Math.max(0, t));
  return 1 - (1 - x) ** 3;
}

/** The whole number shown at `progress` (0–1) of a roll from `from` to `to`; exactly `to` at the end. */
export function rollValue(from, to, progress) {
  if (progress >= 1) return to;
  return Math.round(from + (to - from) * easeOutCubic(progress));
}

/** The delay of item `index` in an arriving list (ms). */
export function staggerDelay(index, { step = Motion.stagger, cap = Motion.staggerCap } = {}) {
  return Math.min(cap, Math.max(0, index) * step);
}

/**
 * The identity of what is on screen, for deciding when a change is a navigation (animated as a view transition and
 * an arrival) rather than an update in place: the phase, and when signed in, the shop and the route.
 */
export function viewKey(phase, workspaceID, route) {
  if (phase !== "ready") return phase;
  return `ready:${workspaceID ?? ""}:${route?.screen ?? ""}:${route?.jobID ?? ""}`;
}

/** The direction of a navigation, for the slide of the view transition: deeper (into a job) is forward. */
export function navDirection(fromRoute, toRoute) {
  const depth = (r) => (r?.screen === "handoff" ? 2 : r?.screen === "job" ? 1 : 0);
  const a = depth(fromRoute);
  const b = depth(toRoute);
  if (b > a) return "forward";
  if (b < a) return "back";
  return "same";
}
