import assert from "node:assert/strict";
import test from "node:test";

import { MODES, baseLengths, fieldAt, smoothToward } from "../src/dial.js";

test("the rays' resting lengths are organic, deterministic and in range", () => {
  const a = baseLengths(48);
  assert.deepEqual(a, baseLengths(48));
  assert.equal(a.length, 48);
  for (const v of a) assert.ok(v >= 0.4 && v <= 1, String(v));
  assert.ok(new Set(a.map((v) => v.toFixed(2))).size > 12, "uneven, like the artwork");
});

test("every mode keeps every ray drawable at every moment", () => {
  const base = baseLengths(48);
  for (const mode of [...MODES, "unknown"]) {
    for (let t = 0; t < 6; t += 0.37) {
      for (let i = 0; i < 48; i += 1) {
        const f = fieldAt(mode, i, 48, base[i], t, { energy: 1, since: t });
        assert.ok(Number.isFinite(f.length) && f.length > -0.2 && f.length < 1.7, `${mode} length ${f.length}`);
        assert.ok(Number.isFinite(f.alpha) && f.alpha > 0 && f.alpha <= 1.2, `${mode} alpha ${f.alpha}`);
      }
    }
  }
});

test("rest is the artwork; a lock settles into one even ring", () => {
  const base = baseLengths(24);
  assert.equal(fieldAt("rest", 3, 24, base[3], 9).length, base[3]);
  const settled = base.map((b, i) => fieldAt("success", i, 24, b, 0, { since: 3 }).length);
  for (const v of settled) assert.ok(Math.abs(v - 0.62) < 0.01, String(v));
});

test("the comet is brightest at its head and dim opposite", () => {
  const base = baseLengths(40).map(() => 0.7);
  const t = 0; // head at angle 0, ray 0
  const head = fieldAt("busy", 0, 40, base[0], t);
  const opposite = fieldAt("busy", 20, 40, base[20], t);
  assert.ok(head.alpha > opposite.alpha && head.length > opposite.length);
});

test("typing energy lifts the listening field", () => {
  const quiet = fieldAt("listen", 5, 48, 0.7, 1.3, { energy: 0 });
  const loud = fieldAt("listen", 5, 48, 0.7, 1.3, { energy: 1 });
  assert.ok(loud.length >= quiet.length);
});

test("a pose change eases, never cuts", () => {
  assert.equal(smoothToward(0, 1, 0), 0, "no time: no move");
  const step = smoothToward(0, 1, 0.016, 0.09);
  assert.ok(step > 0 && step < 0.3, String(step));
  assert.ok(Math.abs(smoothToward(0, 1, 2, 0.09) - 1) < 1e-6);
});
