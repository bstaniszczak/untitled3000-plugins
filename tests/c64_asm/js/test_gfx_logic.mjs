// The charset and screen editors' pure helpers (c64_asm/web/gfx_logic.js) under node; run by
// tests/c64_asm/test_gfx_web.py (skipped without node).
import assert from "node:assert/strict";
import test from "node:test";

import {
  CELLS, COLS, copyBlock, flipH, flipV, floodFill, getPixel, invert, isByteList, linePoints,
  pasteBlock, rectPoints, restoreCharset, restoreScreen, rotate, screenCode, setPixel, shift,
} from "../../../c64_asm/web/gfx_logic.js";

const ARROW = [0x18, 0x3c, 0x7e, 0x18, 0x18, 0x18, 0x18, 0x00]; // an up arrow

test("pixels: hires bits and multicolor bit pairs", () => {
  let rows = new Array(8).fill(0);
  rows = setPixel(rows, 0, 0, 1, false);
  rows = setPixel(rows, 7, 1, 1, false);
  assert.deepEqual(rows.slice(0, 2), [0x80, 0x01]);
  assert.equal(getPixel(rows, 7, 1, false), 1);
  rows = setPixel(rows, 0, 0, 0, false);
  assert.equal(rows[0], 0);
  rows = setPixel(rows, 1, 2, 2, true); // pixel 1 = bits 5-4
  assert.equal(rows[2], 0b00100000);
  assert.equal(getPixel(rows, 1, 2, true), 2);
  rows = setPixel(rows, 1, 2, 3, true);
  assert.equal(rows[2], 0b00110000);
});

test("transforms: invert, flips, rotate, roll", () => {
  assert.deepEqual(invert([0, 0xff, 0x0f]), [0xff, 0, 0xf0]);
  assert.deepEqual(flipV(ARROW), ARROW.slice().reverse());
  assert.deepEqual(flipH([0x80, 0x03], false), [0x01, 0xc0]);
  assert.deepEqual(flipH([0b11000110], true), [0b10010011]); // pairs 11 00 01 10 -> 10 01 00 11
  assert.deepEqual(flipH(flipH(ARROW, false), false), ARROW);
  // a quarter turn: the top row becomes the right column; four turns: back
  const top = [0xff, 0, 0, 0, 0, 0, 0, 0];
  assert.deepEqual(rotate(top), new Array(8).fill(0x01));
  assert.deepEqual(rotate(rotate(rotate(rotate(ARROW)))), ARROW);
  assert.deepEqual(shift([0x01], 1, 0, false), [0x80]); // rolls around
  assert.deepEqual(shift([0x80], -1, 0, false), [0x01]);
  assert.deepEqual(shift([0b11000000], 1, 0, true), [0b00110000]); // one multicolor pixel
  assert.deepEqual(shift(ARROW, 0, 1, false), [0x00, ...ARROW.slice(0, 7)]);
  assert.deepEqual(shift(ARROW, 0, -1, false), [...ARROW.slice(1), 0x18]);
});

test("screen codes of typed characters", () => {
  assert.equal(screenCode("@", false), 0);
  assert.equal(screenCode("A", false), 1);
  assert.equal(screenCode("a", false), 1);
  assert.equal(screenCode("Z", false), 26);
  assert.equal(screenCode("A", true), 65);
  assert.equal(screenCode("a", true), 1);
  assert.equal(screenCode(" ", false), 32);
  assert.equal(screenCode("1", false), 49);
  assert.equal(screenCode("?", false), 63);
  assert.equal(screenCode("A", false, true), 129);
  assert.equal(screenCode("~", false), -1);
  assert.equal(screenCode("ab", false), -1);
});

test("fill, line, rectangle, blocks", () => {
  const chars = new Array(CELLS).fill(32);
  const colors = new Array(CELLS).fill(14);
  for (let y = 0; y < 25; y++) chars[y * COLS + 10] = 160; // a wall at x = 10
  const filled = floodFill(chars, colors, 0, 0, 81, 2);
  assert.equal(filled.chars[0], 81);
  assert.equal(filled.chars[9], 81);
  assert.equal(filled.chars[10], 160);
  assert.equal(filled.chars[11], 32);
  assert.equal(filled.colors[24 * COLS + 9], 2);
  assert.equal(chars[0], 32); // the input is left alone
  assert.deepEqual(linePoints(0, 0, 3, 3), [[0, 0], [1, 1], [2, 2], [3, 3]]);
  assert.equal(linePoints(0, 0, 39, 24).length, 40);
  assert.equal(rectPoints(0, 0, 2, 2).length, 8);
  assert.equal(rectPoints(2, 2, 0, 0, true).length, 9);
  const block = copyBlock(filled.chars, filled.colors, 9, 0, 11, 1);
  assert.equal(block.w, 3);
  assert.deepEqual(block.chars, [81, 160, 32, 81, 160, 32]);
  const pasted = pasteBlock(chars, colors, block, 38, 24); // cut at the edges
  assert.equal(pasted.chars[24 * COLS + 38], 81);
  assert.equal(pasted.chars[24 * COLS + 39], 160);
});

test("checking lists from the plugin", () => {
  assert.ok(isByteList([0, 255], 2));
  assert.ok(!isByteList([0, 256], 2));
  assert.ok(!isByteList([0, 1.5], 2));
  assert.ok(!isByteList([0, "1"], 2));
  assert.ok(!isByteList([0], 2));
  assert.ok(!isByteList([16], 1, 15));
  assert.ok(!isByteList("ab", 2));
});

test("saved state: every field is checked, a bad one gets its default", () => {
  const charsetDefaults = restoreCharset(undefined);
  assert.equal(charsetDefaults.set.length, 2048);
  assert.deepEqual(
    { ...charsetDefaults, set: undefined },
    { set: undefined, cur: 1, multi: false, colors: { bg: 6, fg: 14, mc1: 2, mc2: 7 }, count: 256,
      label: "" },
  );
  for (const bad of [null, 1, "x", [], { set: [1, 2], cur: 256, multi: "yes", count: 0 }]) {
    assert.deepEqual(restoreCharset(bad), charsetDefaults);
  }
  const set = new Array(2048).fill(7);
  const good = { set, cur: 255, multi: true, colors: { bg: 0, fg: 15, mc1: 1, mc2: 3 }, count: 1,
                 label: "font.asm, line 2" };
  const back = restoreCharset(good);
  assert.deepEqual(back, good);
  assert.notEqual(back.set, set); // a copy
  const colours = restoreCharset({ colors: { bg: 16, fg: -1, mc1: 1.5, mc2: "2" } }).colors;
  assert.deepEqual(colours, { bg: 6, fg: 14, mc1: 2, mc2: 7 });
  assert.deepEqual(restoreCharset({ colors: [1, 2] }).colors, charsetDefaults.colors);
  assert.equal(restoreCharset({ cur: 1.5 }).cur, 1);
  assert.equal(restoreCharset({ count: 257 }).count, 256);
  assert.equal(restoreCharset({ label: "x".repeat(500) }).label.length, 200);
  assert.equal(restoreCharset({ set: [...set.slice(1), 256] }).set[2047], 0);

  const screenDefaults = restoreScreen({});
  assert.equal(screenDefaults.chars.length, CELLS);
  assert.deepEqual(
    { ...screenDefaults, chars: undefined, colors: undefined },
    { chars: undefined, colors: undefined, border: 14, background: 6, pen: 14, code: 81,
      source: "upper", label: "" },
  );
  for (const bad of [null, [], { border: 16, background: -1, pen: "1", code: 256, source: "x",
                                 label: 3, chars: [1], colors: new Array(CELLS).fill(16) }]) {
    assert.deepEqual(restoreScreen(bad), screenDefaults);
  }
  const screen = { chars: new Array(CELLS).fill(255), colors: new Array(CELLS).fill(15), border: 0,
                   background: 15, pen: 1, code: 0, source: "edited", label: "s.c, line 1" };
  assert.deepEqual(restoreScreen(screen), screen);
});
