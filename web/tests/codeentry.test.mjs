import assert from "node:assert/strict";
import test from "node:test";

import * as C from "../src/codeentry.js";

test("only ASCII digits are kept, at most 8", () => {
  assert.equal(C.digitsIn(" 12 34-56 "), "123456");
  assert.equal(C.digitsIn("１２３"), "", "full-width digits are not ASCII digits");
  assert.equal(C.digitsIn("123456789"), "12345678");
  assert.equal(C.digitsIn(null), "");
});

test("six boxes, growing to eight as digits are typed; the caret sits in the next empty box", () => {
  assert.equal(C.boxCount(""), 6);
  assert.equal(C.boxCount("123456"), 6);
  assert.equal(C.boxCount("1234567"), 7);
  assert.equal(C.boxCount("12345678"), 8);
  assert.equal(C.caretBox(""), 0);
  assert.equal(C.caretBox("123"), 3);
  assert.equal(C.caretBox("123456"), 5, "full: the last box");
  assert.equal(C.caretBox("12345678"), 7);
});

test("a code is sent at once when pasted or 8 digits long; 6 or 7 typed digits wait for another", () => {
  assert.equal(C.submitDelay("12345"), null);
  assert.equal(C.submitDelay("12345", { pasted: true }), null, "too short even when pasted");
  assert.equal(C.submitDelay("123456"), C.SETTLE_MS);
  assert.equal(C.submitDelay("1234567"), C.SETTLE_MS);
  assert.equal(C.submitDelay("12345678"), 0);
  assert.equal(C.submitDelay("123456", { pasted: true }), 0);
});

test("resend countdown", () => {
  const sent = 1_000_000;
  assert.equal(C.resendLeft(sent, sent), 60);
  assert.equal(C.resendLeft(sent, sent + 18_200), 42);
  assert.equal(C.resendLeft(sent, sent + 60_000), 0);
  assert.equal(C.resendLeft(undefined, sent), 0, "nothing sent: no wait");
  assert.equal(C.countdownText(42), "0:42");
  assert.equal(C.countdownText(60), "1:00");
  assert.equal(C.countdownText(-3), "0:00");
});

test("a long address is shortened in its local part, keeping the domain", () => {
  assert.equal(C.maskedEmail("george@example.com"), "george@example.com");
  const long = C.maskedEmail("george.washington.carver.the.third@northline-auto.example");
  assert.ok(long.length <= 33, long);
  assert.match(long, /…@northline-auto\.example$/);
});
