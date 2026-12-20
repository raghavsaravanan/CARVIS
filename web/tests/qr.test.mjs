import assert from "node:assert/strict";
import test from "node:test";

import { allCodewords, dataCodewords, ecCodewords, formatBits, qrCode, versionBits, versionFor } from "../src/qr.js";

test("Reed-Solomon matches the standard's worked example (HELLO WORLD, 1-M)", () => {
  const data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17];
  assert.deepEqual(ecCodewords(data, 10), [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]);
});

test("format and version bits are the published values", () => {
  assert.equal(formatBits(0).toString(2).padStart(15, "0"), "101010000010010");
  assert.equal(formatBits(5).toString(2).padStart(15, "0"), "100000011001110");
  assert.equal(formatBits(7).toString(2).padStart(15, "0"), "100101010100000");
  assert.equal(versionBits(7), 0x07c94);
  assert.equal(versionBits(10), 0x0a4d3);
});

test("byte-mode data: mode, count, bytes, terminator and the 0xEC/0x11 padding", () => {
  const cw = dataCodewords([0x61], 1);
  assert.equal(cw.length, 16);
  assert.deepEqual(cw.slice(0, 4), [0x40, 0x16, 0x10, 0xec]);
  assert.deepEqual(cw.slice(4, 6), [0x11, 0xec]);
});

test("the hand-off link fits a small code, and blocks interleave to the full length", () => {
  const link = "carvis://job/dddddddd-0000-0000-0000-000000000002";
  assert.equal(versionFor(link.length), 4);
  assert.equal(allCodewords(dataCodewords([...Buffer.from(link)], 4), 4).length, 100);
  assert.equal(allCodewords(dataCodewords([1, 2, 3], 8), 8).length, 242);
  const code = qrCode(link);
  assert.equal(code.size, 33);
  assert.equal(code.version, 4);
  assert.equal(qrCode("x".repeat(400)), null, "too long: no code rather than a wrong one");
});

test("the matrix has its finder patterns, timing and dark module", () => {
  const { modules: m, size } = qrCode("carvis://job/dddddddd-0000-0000-0000-000000000002");
  const finderRow = [true, true, true, true, true, true, true, false];
  for (const [x0, y0] of [[0, 0], [size - 7, 0], [0, size - 7]]) {
    assert.deepEqual(m[y0].slice(x0, x0 + 7), finderRow.slice(0, 7));
    assert.equal(m[y0 + 1][x0 + 1], false);
    assert.equal(m[y0 + 3][x0 + 3], true);
  }
  for (let i = 8; i < size - 8; i += 1) assert.equal(m[6][i], i % 2 === 0, `timing ${i}`);
  assert.equal(m[size - 8][8], true, "the dark module");
});
