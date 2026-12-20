import assert from "node:assert/strict";
import test from "node:test";

import { dateTimeText, timeOfDay, todayText, weekdayText, whenText } from "../src/time.js";

// Fixed locale, zone and "now", so the results do not depend on the machine.
const US = { locale: "en-US", timeZone: "UTC", now: new Date("2026-12-19T15:00:00Z") };
// Intl may use a narrow no-break space before AM/PM; compare on plain spaces.
const plain = (s) => s.replace(/[  ]/g, " ");

test("a time today or yesterday says so, then the time in the locale's form", () => {
  assert.equal(plain(whenText("2026-12-19T10:04:00Z", US)), "Today, 10:04 AM");
  assert.equal(plain(whenText("2026-12-19T10:04:00.123456Z", US)), "Today, 10:04 AM", "fractional seconds");
  assert.equal(plain(whenText("2026-12-18T21:31:00Z", US)), "Yesterday, 9:31 PM");
  assert.equal(plain(timeOfDay("2026-12-19T22:36:00Z", US)), "10:36 PM");
  assert.equal(whenText("2026-12-19T10:04:00Z", { ...US, locale: "en-GB" }), "Today, 10:04");
});

test("another day adds the date, another year adds the year", () => {
  assert.equal(plain(whenText("2026-12-17T08:30:00Z", US)), "Dec 17, 8:30 AM");
  assert.equal(plain(whenText("2025-12-18T08:30:00Z", US)), "Dec 18, 2025, 8:30 AM");
});

test("the day is the viewer's own: the same instant is today in one zone and yesterday in another", () => {
  const instant = "2026-12-19T03:00:00Z";
  assert.equal(plain(whenText(instant, US)), "Today, 3:00 AM");
  assert.equal(plain(whenText(instant, { ...US, timeZone: "America/Los_Angeles" })), "Yesterday, 7:00 PM");
  assert.equal(plain(whenText(instant, { ...US, timeZone: "Asia/Tokyo", now: new Date("2026-12-21T01:00:00Z") })),
    "Dec 19, 12:00 PM");
});

test("a full date and time, and the weekday", () => {
  assert.equal(plain(dateTimeText("2026-12-26T08:00:00Z", US)), "Dec 26, 2026, 8:00 AM");
  assert.equal(weekdayText(US), "Saturday");
  assert.equal(todayText(US), "Saturday, December 19");
  assert.equal(weekdayText({ ...US, now: new Date("2026-12-22T12:00:00Z") }), "Tuesday");
});

test("raw ISO text is never shown: a missing or malformed time says so", () => {
  for (const bad of [null, undefined, "", "  ", "not a time", 42, "2026-13-45T99:99:99Z"]) {
    assert.equal(whenText(bad, US), "Time not shown", String(bad));
    assert.equal(dateTimeText(bad, US), "Time not shown", String(bad));
    assert.equal(timeOfDay(bad, US), null, String(bad));
  }
  for (const iso of ["2026-12-19T10:04:00Z", "2026-12-18T08:30:00Z", "2025-01-02T00:00:00Z"]) {
    for (const text of [whenText(iso, US), dateTimeText(iso, US)]) {
      assert.doesNotMatch(text, /\d{4}-\d{2}-\d{2}|T\d{2}:|Z$/, text);
    }
  }
});
