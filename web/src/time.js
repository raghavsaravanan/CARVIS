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

/**
 * When something happened, as short as it can be without being ambiguous: the time alone today ("10:04 AM"), the date
 * and time otherwise ("Dec 18, 10:04 AM"), with the year when it is not this year ("Dec 18, 2025, 10:04 AM").
 */
export function whenText(iso, { now = new Date(), locale, timeZone } = {}) {
  const date = parsed(iso);
  if (!date) return NOT_SHOWN;
  if (dayKey(date, locale, timeZone) === dayKey(now, locale, timeZone)) return timeOfDay(iso, { locale, timeZone });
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

/** Today's weekday ("Tuesday"), for the overview's subtitle. */
export function weekdayText({ now = new Date(), locale, timeZone } = {}) {
  return new Intl.DateTimeFormat(locale, { timeZone, weekday: "long" }).format(now);
}
