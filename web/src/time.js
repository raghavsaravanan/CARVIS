// Times as people read them, in the browser's own locale and time zone: never the server's raw ISO text. Every
// function takes `{ now, locale, timeZone }` so its tests do not depend on the machine they run on.

const NOT_SHOWN = "Time not shown";

function parsed(iso) {
  if (typeof iso !== "string" || iso.trim() === "") return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

function dayKey(date, locale, timeZone) {
  return new Intl.DateTimeFormat(locale, { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
}

function yearOf(date, locale, timeZone) {
  return new Intl.DateTimeFormat(locale, { timeZone, year: "numeric" }).format(date);
}

/** "10:04 AM" (locale time), or null for a missing or malformed value. */
export function timeOfDay(iso, { locale, timeZone } = {}) {
  const date = parsed(iso);
  return date ? new Intl.DateTimeFormat(locale, { timeZone, hour: "numeric", minute: "2-digit" }).format(date) : null;
}

function dayWord(offset, locale) {
  const word = new Intl.RelativeTimeFormat(locale, { numeric: "auto" }).format(offset, "day");
  return word.charAt(0).toLocaleUpperCase(locale) + word.slice(1);
}

/**
 * When something happened, in one consistent form: "Today, 10:04 AM", "Yesterday, 9:31 PM", the date and time
 * otherwise ("Dec 18, 10:04 AM"), with the year when it is not this year ("Dec 18, 2025, 10:04 AM"). "Today" is the
 * viewer's own day, in their time zone.
 */
export function whenText(iso, { now = new Date(), locale, timeZone } = {}) {
  const date = parsed(iso);
  if (!date) return NOT_SHOWN;
  const day = dayKey(date, locale, timeZone);
  if (day === dayKey(now, locale, timeZone)) return `${dayWord(0, locale)}, ${timeOfDay(iso, { locale, timeZone })}`;
  if (day === dayKey(new Date(now.getTime() - 86400000), locale, timeZone)) {
    return `${dayWord(-1, locale)}, ${timeOfDay(iso, { locale, timeZone })}`;
  }
  const sameYear = yearOf(date, locale, timeZone) === yearOf(now, locale, timeZone);
  return new Intl.DateTimeFormat(locale, { timeZone, month: "short", day: "numeric", year: sameYear ? undefined : "numeric",
    hour: "numeric", minute: "2-digit" }).format(date);
}

/** A full date and time ("Dec 26, 2026, 8:00 AM"), for expiry dates and the like. */
export function dateTimeText(iso, { locale, timeZone } = {}) {
  const date = parsed(iso);
  if (!date) return NOT_SHOWN;
  return new Intl.DateTimeFormat(locale, { timeZone, month: "short", day: "numeric", year: "numeric", hour: "numeric",
    minute: "2-digit" }).format(date);
}

/** Today's date ("Tuesday, December 22"), for the overview's eyebrow. */
export function todayText({ now = new Date(), locale, timeZone } = {}) {
  return new Intl.DateTimeFormat(locale, { timeZone, weekday: "long", month: "long", day: "numeric" }).format(now);
}

/** Today's weekday ("Tuesday"). */
export function weekdayText({ now = new Date(), locale, timeZone } = {}) {
  return new Intl.DateTimeFormat(locale, { timeZone, weekday: "long" }).format(now);
}
