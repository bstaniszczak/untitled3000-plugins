// The pure helpers of the settings tree page (web/logic.js) under node; run by
// tests/settings_editor/test_web_logic.py (skipped without node).
import assert from "node:assert/strict";
import test from "node:test";

import {
  buildTree,
  directMatch,
  docFor,
  docPath,
  effectiveOf,
  parseSetIn,
  setInMatches,
  slotId,
  slotInfo,
  slotScopes,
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

// -- the two slots -----------------------------------------------------------------------------
const view = (set, value, origin) => ({ set, value, origin });
const layersOf = (user, project, dflt) => ({ user, project, default: dflt });
const open = { project_open: true, project_name: "p", trusted: true };
const untrusted = { ...open, trusted: false };
const closed = { project_open: false, project_name: "", trusted: true };
const num = entry("editor.font_size", { default: 14 });
const machine = entry("lsp.servers", { machine: true });

test("slots: User always, Project only with a folder", () => {
  assert.deepEqual(slotScopes(closed), ["user"]);
  assert.deepEqual(slotScopes(open), ["user", "project"]);
  assert.deepEqual(slotScopes(undefined), ["user"]);
});

test("the project value wins over the user's, the user's over the default", () => {
  const both = layersOf(view(true, 5, "user"), view(true, 7, "project"), 1);
  assert.deepEqual(effectiveOf(num, both, open), { value: 7, from: "project" });
  const userOnly = layersOf(view(true, 5, "user"), view(false, 5, "user"), 1);
  assert.deepEqual(effectiveOf(num, userOnly, open), { value: 5, from: "user" });
  const none = layersOf(view(false, 1, "default"), view(false, 1, "default"), 1);
  assert.deepEqual(effectiveOf(num, none, open), { value: 1, from: "default" });
  assert.deepEqual(effectiveOf(num, undefined, open), { value: 14, from: "default" });
});

test("a project value is ignored without a folder, and for machine settings in an untrusted folder", () => {
  const both = layersOf(view(true, 5, "user"), view(true, 7, "project"), 1);
  assert.equal(effectiveOf(num, both, closed).from, "user");
  assert.equal(effectiveOf(num, both, untrusted).from, "project"); // not a machine setting
  assert.equal(effectiveOf(machine, both, untrusted).from, "user");
  const noUser = layersOf(view(false, 1, "default"), view(true, 7, "project"), 1);
  assert.deepEqual(effectiveOf(machine, noUser, untrusted), { value: 1, from: "default" });
});

test("slotInfo: set, inherited, winner, blocked", () => {
  const both = layersOf(view(true, 5, "user"), view(true, 7, "project"), 1);
  const p = slotInfo(num, "project", both, open);
  assert.deepEqual([p.set, p.value, p.wins, p.canEdit, p.canReset, p.reason], [true, 7, true, true, true, ""]);
  const u = slotInfo(num, "user", both, open);
  assert.deepEqual([u.set, u.wins, u.canReset], [true, false, true]);
  const inherit = layersOf(view(true, 5, "user"), view(false, 5, "user"), 1);
  const ip = slotInfo(num, "project", inherit, open);
  assert.deepEqual([ip.set, ip.value, ip.origin, ip.wins, ip.canReset], [false, 5, "user", false, false]);
  assert.equal(slotInfo(num, "user", inherit, open).wins, true);
  const blocked = slotInfo(machine, "project", both, untrusted);
  assert.equal(blocked.canEdit, false);
  assert.equal(blocked.ignored, true);
  assert.equal(blocked.canReset, true); // unset is always allowed
  assert.match(blocked.reason, /not trusted/);
  assert.equal(slotInfo(machine, "user", both, untrusted).canEdit, true);
  assert.equal(slotInfo(machine, "project", both, open).canEdit, true);
});

test("the set-in filter", () => {
  const u = layersOf(view(true, 5, "user"), view(false, 5, "user"), 1);
  const p = layersOf(view(false, 1, "default"), view(true, 7, "project"), 1);
  const none = layersOf(view(false, 1, "default"), view(false, 1, "default"), 1);
  const by = (mode) => [u, p, none].map((l) => setInMatches(l, mode));
  assert.deepEqual(by("user"), [true, false, false]);
  assert.deepEqual(by("project"), [false, true, false]);
  assert.deepEqual(by("modified"), [true, true, false]);
  assert.deepEqual(by("any"), [true, true, true]);
  assert.equal(setInMatches(undefined, "user"), false);
  assert.equal(parseSetIn("project"), "project");
  assert.equal(parseSetIn(undefined, true), "modified");
  assert.equal(parseSetIn("bogus"), "any");
});

test("slot ids keep the scopes apart and sit under the setting's id prefix", () => {
  assert.notEqual(slotId("k", "user", ["a"]), slotId("k", "project", ["a"]));
  assert.ok(slotId("k", "user", ["a"]).startsWith(`${JSON.stringify(["k"]).slice(0, -1)},`));
});
