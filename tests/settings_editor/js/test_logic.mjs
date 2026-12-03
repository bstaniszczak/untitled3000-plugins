// The pure helpers of the settings tree page (web/logic.js) under node; run by
// tests/settings_editor/test_web_logic.py (skipped without node).
import assert from "node:assert/strict";
import test from "node:test";

import {
  buildTree,
  directMatch,
  docFor,
  docPath,
  highlightParts,
  jsonType,
  nestedMatches,
  nodeId,
  queryWords,
  settingMatches,
  summary,
  valueChildren,
  walkSettings,
} from "../../../settings_editor/web/logic.js";

const entry = (key, extra = {}) => ({ key, description: "", section: "", ...extra });

test("jsonType and summary", () => {
  assert.deepEqual(
    [null, true, 3, "s", [1], { a: 1 }].map(jsonType),
    ["null", "boolean", "number", "string", "array", "object"],
  );
  assert.equal(summary([1, 2]), "[2]");
  assert.equal(summary({ a: 1, b: 2, c: 3 }), "{3}");
  assert.equal(summary("x"), "");
});

test("valueChildren of objects and arrays", () => {
  assert.deepEqual(valueChildren({ a: 1, b: [2] }), [
    { name: "a", comp: "a", value: 1 },
    { name: "b", comp: "b", value: [2] },
  ]);
  assert.deepEqual(valueChildren(["x", "y"]), [
    { name: "0", comp: 0, value: "x" },
    { name: "1", comp: 1, value: "y" },
  ]);
  assert.deepEqual(valueChildren(5), []);
  assert.deepEqual(valueChildren(null), []);
});

test("buildTree groups dotted keys and keeps the schema order", () => {
  const tree = buildTree([
    entry("editor.font_size", { section: "appearance" }),
    entry("files.encoding"),
    entry("editor.rulers", { section: "layout" }),
    entry("theme"),
    entry("terminal.font.size"),
    entry("terminal.font.family"),
  ]);
  assert.deepEqual(
    tree.map((n) => [n.kind, n.name]),
    [
      ["group", "editor"],
      ["group", "files"],
      ["setting", "theme"],
      ["group", "terminal"],
    ],
  );
  const editor = tree[0];
  assert.deepEqual(editor.children.map((n) => n.name), ["font_size", "rulers"]);
  assert.equal(editor.section, "appearance");
  const font = tree[3].children[0];
  assert.equal(font.kind, "group");
  assert.deepEqual(font.children.map((n) => n.id), ["terminal.font.size", "terminal.font.family"]);
  assert.deepEqual([...walkSettings(tree)].map((n) => n.id).sort(), [
    "editor.font_size",
    "editor.rulers",
    "files.encoding",
    "terminal.font.family",
    "terminal.font.size",
    "theme",
  ]);
});

test("a setting that is also a prefix does not lose either", () => {
  const tree = buildTree([entry("a.b"), entry("a.b.c")]);
  const ids = [...walkSettings(tree)].map((n) => n.id);
  assert.deepEqual(ids, ["a.b", "a.b.c"]);
  assert.equal(tree[0].children[1].name, "b.c");
});

test("nodeId is stable and distinguishes keys from indexes", () => {
  assert.equal(nodeId("k", ["a", 0]), '["k","a",0]');
  assert.notEqual(nodeId("k", ["0"]), nodeId("k", [0]));
});

test("docFor looks a path up by the editor's escaped, dotted key", () => {
  const e = entry("lsp.servers", {
    docs: {
      "pyright.command": "The program",
      "pyright.args": "Arguments",
      "pyright.settings.basedpyright\\.analysis\\.mode": "Dotted key",
      "a\\\\b.x": "Backslash",
    },
  });
  assert.equal(docFor(e, ["pyright", "command"]), "The program");
  assert.equal(docFor(e, ["pyright", "settings", "basedpyright.analysis.mode"]), "Dotted key");
  assert.equal(docFor(e, ["a\\b", "x"]), "Backslash");
  assert.equal(docFor(e, ["pyright", "args", 0]), ""); // no array indexes in the keys
  assert.equal(docFor(e, ["pyright", "settings", "basedpyright", "analysis", "mode"]), "");
  assert.equal(docFor(e, ["other"]), "");
  assert.equal(docFor(e, []), "");
  assert.equal(docFor(entry("x"), ["a"]), "");
  assert.equal(docFor(entry("x", { docs: {} }), ["constructor"]), "");
  assert.equal(docPath(["a.b", "c\\d"]), "a\\.b.c\\\\d");
});

test("search matches key, description, section and value", () => {
  const e = entry("editor.font_size", { description: "The font size in points", section: "appearance" });
  assert.deepEqual(queryWords("  Font  SIZE "), ["font", "size"]);
  assert.ok(directMatch(e, queryWords("points")));
  assert.ok(directMatch(e, queryWords("appear editor")));
  assert.ok(!directMatch(e, queryWords("zzz")));
  const servers = entry("lsp.servers", { description: "Language servers" });
  assert.ok(settingMatches(servers, { pyright: { command: "ty" } }, queryWords("pyright")));
  assert.ok(!settingMatches(servers, { a: 1 }, queryWords("pyright")));
  assert.ok(settingMatches(servers, {}, []));
  assert.ok(nestedMatches("command", "ty", queryWords("comm")));
  assert.ok(nestedMatches("x", { deep: ["needle"] }, queryWords("needle")));
  assert.ok(!nestedMatches("x", 1, queryWords("needle")));
});

test("highlightParts marks every occurrence, merged and case-insensitive", () => {
  assert.deepEqual(highlightParts("Font size font", ["font"]), [
    { text: "Font", hit: true },
    { text: " size ", hit: false },
    { text: "font", hit: true },
  ]);
  assert.deepEqual(highlightParts("abcd", ["ab", "bc"]), [
    { text: "abc", hit: true },
    { text: "d", hit: false },
  ]);
  assert.deepEqual(highlightParts("abc", []), [{ text: "abc", hit: false }]);
  assert.deepEqual(highlightParts("", ["a"]), [{ text: "", hit: false }]);
});
