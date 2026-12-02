// The charset and screen editors' pure helpers (no DOM): characters as 8 bytes, the
// transforms, screen codes, flood fill, lines, rectangles and blocks. Tested under node
// (tests/c64_asm/js/test_gfx_logic.mjs).

// the C64 palette (Pepto), as in the sprite editor
export const PALETTE = ["#000000", "#ffffff", "#68372b", "#70a4b2", "#6f3d86", "#588d43",
  "#352879", "#b8c76f", "#6f4f25", "#433900", "#9a6759", "#444444", "#6c6c6c", "#9ad284",
  "#6c5eb5", "#959595"];
export const NAMES = ["black", "white", "red", "cyan", "purple", "green", "blue", "yellow",
  "orange", "brown", "light red", "dark grey", "grey", "light green", "light blue", "light grey"];
export const COLS = 40;
export const ROWS = 25;
export const CELLS = COLS * ROWS;
export const CHARSET_BYTES = 2048;

// A list of `length` integers in 0..top (what the plugin sends is checked too).
export function isByteList(value, length, top = 255) {
  return Array.isArray(value) && value.length === length &&
    value.every((v) => Number.isInteger(v) && v >= 0 && v <= top);
}

export function blankCharset() {
  return new Array(CHARSET_BYTES).fill(0);
}

// -- one character: 8 bytes, the left pixel is bit 7 -----------------------------------------
export function charOf(set, code) {
  return set.slice(code * 8, code * 8 + 8);
}
export function putChar(set, code, rows) {
  const out = set.slice();
  for (let i = 0; i < 8; i++) out[code * 8 + i] = rows[i] & 0xff;
  return out;
}

// hires: x 0..7, a bit; multicolor: x 0..3, a pair of bits (00 background, 01 $d022,
// 10 $d023, 11 the colour RAM's colour)
export function getPixel(rows, x, y, multi) {
  if (multi) return (rows[y] >> (6 - 2 * x)) & 3;
  return (rows[y] >> (7 - x)) & 1;
}
export function setPixel(rows, x, y, value, multi) {
  const out = rows.slice();
  if (multi) {
    const shift = 6 - 2 * x;
    out[y] = (out[y] & ~(3 << shift) & 0xff) | ((value & 3) << shift);
  } else {
    const bit = 1 << (7 - x);
    out[y] = value ? out[y] | bit : out[y] & ~bit & 0xff;
  }
  return out;
}

export function invert(rows) {
  return rows.map((r) => ~r & 0xff);
}
export function flipV(rows) {
  return rows.slice().reverse();
}
export function flipH(rows, multi) {
  return rows.map((r) => {
    let out = 0;
    if (multi) {
      for (let i = 0; i < 4; i++) out |= ((r >> (2 * i)) & 3) << (6 - 2 * i);
    } else {
      for (let i = 0; i < 8; i++) out |= ((r >> i) & 1) << (7 - i);
    }
    return out;
  });
}
// a quarter turn clockwise (hires pixels; in multicolor the bit pairs turn as bits)
export function rotate(rows) {
  const out = new Array(8).fill(0);
  for (let y = 0; y < 8; y++) {
    for (let x = 0; x < 8; x++) {
      if ((rows[y] >> (7 - x)) & 1) out[x] |= 1 << y; // (x, y) -> (7 - y, x)
    }
  }
  return out;
}
// rolled by dx pixels (two bits a multicolor pixel) and dy rows; what leaves comes back in
export function shift(rows, dx, dy, multi) {
  const bits = ((multi ? 2 * dx : dx) % 8 + 8) % 8;
  const moved = rows.map((r) => ((r >> bits) | (r << (8 - bits))) & 0xff);
  const n = ((dy % 8) + 8) % 8;
  return moved.map((_, y) => moved[(y - n + 8) % 8]);
}

// -- screen codes ------------------------------------------------------------------------------
// The screen code of a typed character, or -1: the upper case set has @ A-Z [ £ ] and
// space..? as screen codes 0..63 (lower case letters type as upper case); the lower case
// set has a-z at 1..26 and A-Z at 65..90. `reverse` adds 128.
export function screenCode(ch, lowerSet, reverse = false) {
  if (typeof ch !== "string" || ch.length !== 1) return -1;
  const c = ch.charCodeAt(0);
  let code = -1;
  if (ch === "@") code = 0;
  else if (c >= 65 && c <= 90) code = lowerSet ? c : c - 64; // A-Z
  else if (c >= 97 && c <= 122) code = c - 96; // a-z
  else if (ch === "[") code = 27;
  else if (ch === "£") code = 28;
  else if (ch === "]") code = 29;
  else if (c >= 32 && c <= 63) code = c;
  if (code < 0) return -1;
  return reverse ? code | 128 : code;
}

// -- the screen: chars and colors are arrays of 1000 -----------------------------------------
export function floodFill(chars, colors, x, y, code, color) {
  const outChars = chars.slice();
  const outColors = colors.slice();
  const start = y * COLS + x;
  const wantChar = chars[start];
  const wantColor = colors[start];
  if (wantChar === code && wantColor === color) return { chars: outChars, colors: outColors };
  const seen = new Uint8Array(CELLS);
  const stack = [start];
  while (stack.length) {
    const i = stack.pop();
    if (seen[i]) continue;
    seen[i] = 1;
    if (outChars[i] !== wantChar || outColors[i] !== wantColor) continue;
    outChars[i] = code;
    outColors[i] = color;
    const cx = i % COLS;
    if (cx > 0) stack.push(i - 1);
    if (cx < COLS - 1) stack.push(i + 1);
    if (i >= COLS) stack.push(i - COLS);
    if (i < CELLS - COLS) stack.push(i + COLS);
  }
  return { chars: outChars, colors: outColors };
}

// the cells of a line (Bresenham)
export function linePoints(x0, y0, x1, y1) {
  const out = [];
  const dx = Math.abs(x1 - x0);
  const dy = -Math.abs(y1 - y0);
  const sx = x0 < x1 ? 1 : -1;
  const sy = y0 < y1 ? 1 : -1;
  let err = dx + dy;
  let x = x0;
  let y = y0;
  for (let guard = 0; guard < 200; guard++) {
    out.push([x, y]);
    if (x === x1 && y === y1) break;
    const e2 = 2 * err;
    if (e2 >= dy) {
      err += dy;
      x += sx;
    }
    if (e2 <= dx) {
      err += dx;
      y += sy;
    }
  }
  return out;
}

// the cells of a rectangle's outline (or all of it)
export function rectPoints(x0, y0, x1, y1, filled = false) {
  const out = [];
  const [ax, bx] = [Math.min(x0, x1), Math.max(x0, x1)];
  const [ay, by] = [Math.min(y0, y1), Math.max(y0, y1)];
  for (let y = ay; y <= by; y++) {
    for (let x = ax; x <= bx; x++) {
      if (filled || y === ay || y === by || x === ax || x === bx) out.push([x, y]);
    }
  }
  return out;
}

export function copyBlock(chars, colors, x0, y0, x1, y1) {
  const [ax, bx] = [Math.min(x0, x1), Math.max(x0, x1)];
  const [ay, by] = [Math.min(y0, y1), Math.max(y0, y1)];
  const block = { w: bx - ax + 1, h: by - ay + 1, chars: [], colors: [] };
  for (let y = ay; y <= by; y++) {
    for (let x = ax; x <= bx; x++) {
      block.chars.push(chars[y * COLS + x]);
      block.colors.push(colors[y * COLS + x]);
    }
  }
  return block;
}

// the block with its top left corner at (x, y), cut at the screen's edges
export function pasteBlock(chars, colors, block, x, y) {
  const outChars = chars.slice();
  const outColors = colors.slice();
  for (let by = 0; by < block.h; by++) {
    for (let bx = 0; bx < block.w; bx++) {
      const sx = x + bx;
      const sy = y + by;
      if (sx < 0 || sy < 0 || sx >= COLS || sy >= ROWS) continue;
      outChars[sy * COLS + sx] = block.chars[by * block.w + bx];
      outColors[sy * COLS + sx] = block.colors[by * block.w + bx];
    }
  }
  return { chars: outChars, colors: outColors };
}

// Draw character `code` of `set` at (px, py) on a 2D context, `scale` canvas pixels a C64
// pixel: hires in `fg` on what is there, or multicolor with [bg, mc1, mc2, fg] colours.
export function drawChar(g, set, code, px, py, scale, fg, multi = false, colors = null) {
  for (let y = 0; y < 8; y++) {
    const row = set[code * 8 + y] || 0;
    if (multi && colors) {
      for (let x = 0; x < 4; x++) {
        const v = (row >> (6 - 2 * x)) & 3;
        if (v === 0) continue;
        g.fillStyle = colors[v];
        g.fillRect(px + 2 * x * scale, py + y * scale, 2 * scale, scale);
      }
    } else if (row) {
      g.fillStyle = fg;
      for (let x = 0; x < 8; x++) {
        if ((row >> (7 - x)) & 1) g.fillRect(px + x * scale, py + y * scale, scale, scale);
      }
    }
  }
}

// -- the pages' saved state (u3k.state): checked like a message, field by field ----------------
const MAX_LABEL = 200;

function intIn(v, low, high, fallback) {
  return Number.isInteger(v) && v >= low && v <= high ? v : fallback;
}

function labelOf(v) {
  return typeof v === "string" ? v.slice(0, MAX_LABEL) : "";
}

function asObject(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v) ? v : {};
}

// The charset editor's state from `saved` (anything): a bad field gets its default.
export function restoreCharset(saved) {
  const s = asObject(saved);
  const c = asObject(s.colors);
  return {
    set: isByteList(s.set, CHARSET_BYTES) ? s.set.slice() : blankCharset(),
    cur: intIn(s.cur, 0, 255, 1),
    multi: s.multi === true,
    colors: { bg: intIn(c.bg, 0, 15, 6), fg: intIn(c.fg, 0, 15, 14), mc1: intIn(c.mc1, 0, 15, 2),
              mc2: intIn(c.mc2, 0, 15, 7) },
    count: intIn(s.count, 1, 256, 256),
    label: labelOf(s.label),
  };
}

// The screen editor's state from `saved` (anything): a bad field gets its default.
export function restoreScreen(saved) {
  const s = asObject(saved);
  return {
    chars: isByteList(s.chars, CELLS) ? s.chars.slice() : new Array(CELLS).fill(32),
    colors: isByteList(s.colors, CELLS, 15) ? s.colors.slice() : new Array(CELLS).fill(14),
    border: intIn(s.border, 0, 15, 14),
    background: intIn(s.background, 0, 15, 6),
    pen: intIn(s.pen, 0, 15, 14),
    code: intIn(s.code, 0, 255, 81), // a ball
    source: ["upper", "lower", "edited"].includes(s.source) ? s.source : "upper",
    label: labelOf(s.label),
  };
}
