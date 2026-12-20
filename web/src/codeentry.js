// The sign-in code entry, as pure rules (tests/codeentry.test.mjs). Supabase email codes are 6 digits, 8 on some
// projects, and the page cannot know which in advance: it shows 6 boxes and grows to 8 when the person keeps typing.
// A full 8-digit code, or a pasted code, is sent at once; a 6- or 7-digit code is sent after a short pause, so a person
// typing an 8-digit code is never cut off at 6.

export const MIN_DIGITS = 6;
export const MAX_DIGITS = 8;
/** How long a 6- or 7-digit code waits for another digit before it is sent. */
export const SETTLE_MS = 650;
/** Supabase refuses a second email to one address within 60 seconds by default. */
export const RESEND_SECONDS = 60;

/** The digits in `text` (ASCII 0–9 only), at most MAX_DIGITS. */
export function digitsIn(text) {
  return String(text ?? "").replace(/[^0-9]/g, "").slice(0, MAX_DIGITS);
}

/** How many boxes to show for `digits` typed so far: 6, growing with a 7th and 8th digit. */
export function boxCount(digits) {
  return Math.min(MAX_DIGITS, Math.max(MIN_DIGITS, String(digits).length));
}

/** The box that shows the caret: the next empty one, or the last when every box is full. */
export function caretBox(digits) {
  const n = String(digits).length;
  return Math.min(n, boxCount(digits) - 1);
}

/**
 * When to send the code: `null` (not yet), 0 (now) or a delay in ms. A pasted code of 6–8 digits and any 8-digit code
 * go at once; 6 or 7 typed digits wait SETTLE_MS for another.
 */
export function submitDelay(digits, { pasted = false } = {}) {
  const n = String(digits).length;
  if (n < MIN_DIGITS) return null;
  if (pasted || n >= MAX_DIGITS) return 0;
  return SETTLE_MS;
}

/** Seconds left before another code may be requested, from when the last one was sent (ms since epoch). */
export function resendLeft(sentAt, now, seconds = RESEND_SECONDS) {
  if (!Number.isFinite(sentAt)) return 0;
  return Math.max(0, Math.ceil((sentAt + seconds * 1000 - now) / 1000));
}

/** "0:42" for 42 seconds. */
export function countdownText(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** An email address shown back to the person, shortened in the middle of the local part when long. */
export function maskedEmail(email, max = 32) {
  const value = String(email ?? "").trim();
  if (value.length <= max) return value;
  const at = value.lastIndexOf("@");
  if (at < 1) return `${value.slice(0, max - 1)}…`;
  const domain = value.slice(at);
  const keep = Math.max(3, max - domain.length - 1);
  return `${value.slice(0, keep)}…${domain}`;
}
