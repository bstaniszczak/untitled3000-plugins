// The settings tree: a collapsible view of the settings JSON, a description under each element,
// inline editing. Every string from the schema or the settings goes in with textContent. The
// plugin (main.py) owns the data and all validation; this page only shows and asks.
import {
  buildTree,
  docFor,
  directMatch,
  effectiveOf,
  highlightParts,
  isContainer,
  jsonType,
  nestedMatches,
  originLabel,
  parseSetIn,
  projectBlocked,
  queryWords,
  SCOPE_LABEL,
  setInMatches,
  settingMatches,
  slotId,
  slotInfo,
  slotScopes,
  summary,
  valueChildren,
  walkSettings,
} from "./logic.js";

const $ = (id) => document.getElementById(id);
const treeEl = $("tree");
const searchEl = $("search");
const statusEl = $("status");

const saved = u3k.state || {};
const state = {
  entries: new Map(), // key -> schema entry
  roots: [], // tree nodes (logic.buildTree)
  layers: new Map(), // key -> {user: view, project: view, default}
  env: { project_open: false, project_name: "", trusted: true },
  denied: null, // the editor's refusal when the plugin may not use the settings
  showDesc: saved.showDesc !== false,
  setIn: parseSetIn(saved.setIn, saved.modifiedOnly === true), // any | user | project | modified
  open: new Set(Array.isArray(saved.open) ? saved.open : []),
  openBeforeSearch: null,
  query: "",
  words: [],
  ready: false,
};
const built = new Map(); // id -> view object of every element in the DOM
let rootViews = [];
let seq = 0;
const requests = new Map(); // rid -> {view, onDone}
let undo = null;
let undoTimer = 0;
let saveTimer = 0;
let hlBudget = 0;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function button(label, title, onClick) {
  const b = el("button", "", label);
  b.type = "button";
  b.title = title;
  b.setAttribute("aria-label", title);
  b.addEventListener("click", (ev) => {
    ev.stopPropagation();
    onClick();
  });
  return b;
}

function saveState() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    u3k.setState({
      showDesc: state.showDesc,
      setIn: state.setIn,
      open: [...(state.openBeforeSearch || state.open)].slice(0, 5000),
    });
  }, 250);
}

// -- data ------------------------------------------------------------------------------------
// A setting row shows the value that applies (read-only) and has one editable slot row per scope
// (User, Project) under it; each slot edits the value of its own file, nested keys included.
function layersOf(key) {
  return state.layers.get(key);
}

function slotData(v) {
  return slotInfo(v.entry, v.scope, layersOf(v.key), state.env);
}

function effective(key) {
  return effectiveOf(state.entries.get(key), layersOf(key), state.env);
}

function valueOf(v) {
  if (v.kind === "setting") return effective(v.key).value;
  return v.kind === "slot" ? slotData(v).value : v.value;
}

function slotView(setting, scope) {
  const info = slotInfo(setting.entry, scope, layersOf(setting.key), state.env);
  return newView({
    kind: "slot",
    id: slotId(setting.key, scope),
    name: info.label,
    key: setting.key,
    entry: setting.entry,
    scope,
    canEdit: info.canEdit,
    path: [],
    depth: setting.depth + 1,
    parent: setting,
    direct: setting.direct,
  });
}

function childViews(v) {
  if (v.kind === "group") return v.node.children.map((n) => treeView(n, v.depth + 1, v));
  if (v.kind === "setting") return slotScopes(state.env).map((scope) => slotView(v, scope));
  const value = valueOf(v);
  if (!isContainer(value)) return [];
  return valueChildren(value).map((c) => valueView(v, c));
}

function newView(fields) {
  return { el: null, row: null, kids: null, err: null, form: null, filled: false, children: [], ...fields };
}

function treeView(node, depth, parent) {
  const isSetting = node.kind === "setting";
  return newView({
    kind: node.kind,
    id: node.id,
    node,
    name: node.name,
    key: isSetting ? node.entry.key : null,
    entry: isSetting ? node.entry : null,
    path: [],
    depth,
    parent,
    direct: true,
  });
}

function valueView(parent, child) {
  const path = [...parent.path, child.comp];
  return newView({
    kind: "value",
    id: slotId(parent.key, parent.scope, path),
    name: child.name,
    key: parent.key,
    entry: parent.entry,
    scope: parent.scope,
    canEdit: parent.canEdit,
    path,
    value: child.value,
    depth: parent.depth + 1,
    parent,
    direct: parent.direct,
  });
}

function hasKids(v) {
  if (v.kind === "group") return v.node.children.length > 0;
  if (v.kind === "setting") return true; // its slots
  const value = valueOf(v);
  return isContainer(value) && valueChildren(value).length > 0;
}

// A setting's slots are always shown: only groups, slots and JSON nodes fold.
const foldable = (v) => v.kind !== "setting" && hasKids(v);
const isOpen = (v) => v.kind === "setting" || state.open.has(v.id);

function descriptionOf(v) {
  if (v.kind === "setting") return v.entry.description || "";
  if (v.kind === "value") return docFor(v.entry, v.path);
  return "";
}

// -- rendering ---------------------------------------------------------------------------------
function render(v) {
  built.set(v.id, v);
  const node = el("div", v.kind === "group" ? "node group" : "node");
  node.style.setProperty("--depth", String(v.depth));
  const info = v.kind === "slot" ? slotData(v) : null;
  if (info && !info.set) node.classList.add("inherited");
  if (info && info.wins) node.classList.add("wins");
  if (v.kind === "slot") node.classList.add("slot");

  const row = el("div", "row");
  row.setAttribute("role", "treeitem");
  row.setAttribute("aria-level", String(v.depth + 1));
  row.tabIndex = -1;
  row.dataset.id = v.id;
  const expandable = foldable(v);
  const twisty = el("span", expandable ? "twisty" : "twisty leaf");
  row.append(twisty);
  const cls = v.kind === "setting" ? "name emph" : v.kind === "slot" ? "name slotname" : "name";
  const name = el("span", cls, v.name);
  if (v.kind === "setting") name.title = v.key;
  else if (v.kind === "slot") name.title = `${v.key}: the ${v.name} settings value`;
  else if (v.kind === "value") name.title = `${v.key} → ${v.path.join(" → ")}`;
  row.append(name);
  if (v.kind !== "slot") {
    v.nameEl = name;
    v.nameText = v.name;
  }

  if (v.kind === "group") {
    v.countEl = el("span", "sum", `{${countSettings(v.node)}}`);
    row.append(v.countEl);
  } else {
    row.append(el("span", "colon", ":"));
    row.append(valueWidget(v, row));
    if (v.kind === "setting") {
      const eff = effective(v.key);
      if (v.entry.machine) {
        const ignored = projectBlocked(v.entry, state.env);
        const b = el("span", ignored ? "badge ignored" : "badge", "machine");
        b.title = ignored
          ? "Machine-scoped: this folder is not trusted, so the project value is ignored."
          : "Machine-scoped: a project file can set it only in a trusted folder.";
        row.append(b);
      }
      row.append(el("span", "origin", eff.from === "default" ? "default" : `from ${originLabel(eff.from)}`));
    } else if (v.kind === "slot") {
      if (info.set) {
        const dot = el("span", "dot", "●");
        dot.title = `Set in the ${info.label} settings`;
        row.append(dot);
      } else {
        const none = el("span", "origin", `not set (${originLabel(info.origin)})`);
        none.title = `Not set in the ${info.label} settings: the ${originLabel(info.origin)} value applies here.`;
        row.append(none);
      }
      if (info.wins) {
        const w = el("span", "badge winbadge", "in effect");
        w.title = `The ${info.label} value is the one the editor uses.`;
        row.append(w);
      } else if (info.ignored) {
        const w = el("span", "badge ignored", "ignored");
        w.title = info.reason;
        row.append(w);
      }
    }
    row.append(actions(v, info));
  }
  if (expandable) {
    row.setAttribute("aria-expanded", String(isOpen(v)));
    twisty.addEventListener("click", (ev) => {
      ev.stopPropagation();
      toggle(v);
    });
  }
  row.addEventListener("click", (ev) => {
    if (ev.target === row || ev.target === name || ev.target === v.countEl) {
      row.focus();
      if (expandable && (v.kind === "group" || ev.detail > 1)) toggle(v);
    }
  });

  node.append(row);
  v.row = row;
  if (info && !info.canEdit) {
    const note = el("div", "effnote warn", info.reason);
    node.append(note);
  }
  v.err = el("div", "err");
  v.err.hidden = true;
  v.err.setAttribute("role", "alert");
  node.append(v.err);
  const desc = descriptionOf(v);
  if (desc) {
    v.descEl = el("div", "desc", desc);
    v.descText = desc;
    node.append(v.descEl);
  }
  v.kids = el("div", "kids");
  v.kids.setAttribute("role", "group");
  node.append(v.kids);
  v.el = node;
  if (hasKids(v) && isOpen(v)) fill(v);
  else v.kids.hidden = true;
  return node;
}

function short(text, limit = 80) {
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}

function countSettings(node) {
  if (node.count === undefined) {
    node.count = 0;
    for (const _ of walkSettings(node.children)) node.count++;
  }
  return node.count;
}

function fill(v) {
  v.kids.replaceChildren();
  v.children = childViews(v);
  let prev = "";
  for (const c of v.children) {
    const sectioned = c.kind === "group" || c.kind === "setting";
    if (sectioned && c.node.section && c.node.section !== prev) {
      const sep = el("div", "sep", c.node.section);
      sep.style.setProperty("--depth", String(c.depth));
      v.kids.append(sep);
    }
    if (sectioned) prev = c.node.section || prev;
    v.kids.append(render(c));
  }
  v.filled = true;
  v.kids.hidden = false;
}

function toggle(v, open = !isOpen(v)) {
  if (!foldable(v)) return;
  if (open) state.open.add(v.id);
  else state.open.delete(v.id);
  v.row.setAttribute("aria-expanded", String(open));
  if (open && !v.filled) fill(v);
  v.kids.hidden = !open;
  if (open) syncFilter(v.children);
  saveState();
}

function valueWidget(v, row) {
  const value = valueOf(v);
  const type = jsonType(value);
  if (!v.canEdit) {
    // the setting's row (what applies), or a slot the folder's trust does not let you edit
    const text = type === "null" ? "null" : isContainer(value) ? summary(value) : String(value);
    return el("span", `val ro t-${type}`, short(text, 60));
  }
  if (type === "boolean") {
    const box = el("input", "val t-boolean");
    box.type = "checkbox";
    box.checked = value;
    box.setAttribute("aria-label", v.name);
    box.addEventListener("change", () => {
      row.classList.add("busy");
      send(v, { op: "set", path: v.path, mode: "bool", raw: box.checked }, (ok, error) => {
        row.classList.remove("busy");
        if (!ok) {
          box.checked = !box.checked; // rolled back
          showError(v, error);
        }
      });
    });
    return box;
  }
  if (type === "number" || type === "string") {
    const input = el("input", type === "number" ? "val num t-number" : "val t-string");
    input.type = "text";
    input.spellcheck = false;
    input.value = String(value);
    input.setAttribute("aria-label", v.name);
    const original = input.value;
    let sent = original;
    const commit = () => {
      if (input.value === sent) return;
      sent = input.value;
      row.classList.add("busy");
      send(v, { op: "set", path: v.path, mode: "text", raw: input.value }, (ok, error) => {
        row.classList.remove("busy");
        if (!ok) {
          sent = original; // allow a retry; the typed text stays
          showError(v, error);
        }
      });
    };
    input.addEventListener("input", () => {
      input.dataset.dirty = "1";
      clearError(v);
    });
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        commit();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        input.value = original;
        sent = original;
        delete input.dataset.dirty;
        clearError(v);
        row.focus();
      }
    });
    input.addEventListener("blur", commit);
    return input;
  }
  if (type === "null") return el("span", "val t-null", "null");
  return el("span", "sum", summary(value));
}

function actions(v, info) {
  const box = el("span", "actions");
  if (v.kind === "setting") return box; // the slots below it have the buttons
  if (v.canEdit) {
    if (isContainer(valueOf(v))) box.append(button("+", "Add a key or item", () => openForm(v, "add")));
    box.append(button("{…}", "Edit as JSON", () => openForm(v, "json")));
  }
  if (v.kind === "slot" && info.canReset) {
    box.append(button("↺", `Reset: remove the value from the ${info.label} settings`, () => doDelete(v)));
  }
  if (v.kind === "value" && v.canEdit) box.append(button("×", "Remove", () => doDelete(v)));
  return box;
}

function showError(v, message) {
  const target = v.form ? v.form.querySelector(".err") : v.err;
  target.textContent = message || "The change was not saved.";
  target.hidden = false;
}

function clearError(v) {
  v.err.hidden = true;
  v.err.textContent = "";
}

// -- forms: add a key or item, edit a node as JSON ------------------------------------------------
function closeForm(v) {
  if (v.form) {
    v.form.remove();
    v.form = null;
  }
}

function openForm(v, kind) {
  closeForm(v);
  const form = el("div", "form");
  form.style.setProperty("--depth", String(v.depth));
  const err = el("div", "err");
  err.hidden = true;
  err.setAttribute("role", "alert");
  let first;
  let apply;
  if (kind === "json") {
    const area = el("textarea");
    area.value = JSON.stringify(valueOf(v), null, 2);
    area.spellcheck = false;
    area.setAttribute("aria-label", `JSON of ${v.name}`);
    form.append(area);
    first = area;
    apply = () => ({ op: "set", path: v.path, mode: "json", raw: area.value });
    area.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
        ev.preventDefault();
        go();
      }
    });
  } else {
    const line = el("div", "line");
    const isObject = jsonType(valueOf(v)) === "object";
    let keyInput = null;
    if (isObject) {
      keyInput = el("input");
      keyInput.placeholder = "key";
      keyInput.setAttribute("aria-label", "New key");
      line.append(keyInput);
    }
    const valueInput = el("input");
    valueInput.placeholder = 'value as JSON: "text", 5, true, {}';
    valueInput.setAttribute("aria-label", "Value as JSON");
    line.append(valueInput);
    form.append(line);
    first = keyInput || valueInput;
    apply = () => ({ op: "add", path: v.path, name: keyInput ? keyInput.value : "", raw: valueInput.value });
    for (const input of [keyInput, valueInput]) {
      if (input) {
        input.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter") {
            ev.preventDefault();
            go();
          }
        });
      }
    }
  }
  const line = el("div", "line");
  const ok = button("Apply", kind === "json" ? "Apply (Ctrl+Enter)" : "Add (Enter)", () => go());
  ok.textContent = kind === "json" ? "Apply" : "Add";
  const cancel = button("Cancel", "Cancel (Esc)", () => {
    closeForm(v);
    v.row.focus();
  });
  cancel.textContent = "Cancel";
  line.append(ok, cancel);
  form.append(line, err);
  form.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      ev.stopPropagation();
      cancel.click();
    }
  });
  function go() {
    err.hidden = true;
    ok.disabled = true;
    send(v, apply(), (done, error) => {
      ok.disabled = false;
      if (!done) {
        err.textContent = error || "The change was not saved.";
        err.hidden = false;
      }
    }, kind === "add" ? v.id : null);
  }
  v.form = form;
  v.el.insertBefore(form, v.kids);
  first.focus();
}

// -- delete / reset with an undo line ----------------------------------------------------------------
function scopeSnapshot(v) {
  const info = slotData(v);
  return { set: info.set, value: info.value };
}

function doDelete(v) {
  if (v.kind !== "slot" && v.kind !== "value") return;
  const snapshot = scopeSnapshot(v);
  const where = SCOPE_LABEL[v.scope];
  const label = v.kind === "slot" ? `Reset ${v.key} in ${where}` : `Removed ${v.name} from ${v.key} in ${where}`;
  const req = v.kind === "slot" ? { op: "reset" } : { op: "remove", path: v.path };
  v.row.classList.add("busy");
  send(v, req, (ok, error) => {
    v.row.classList.remove("busy");
    if (ok) showUndo(label, v.key, snapshot, v.scope);
    else showError(v, error);
  });
}

function showUndo(text, key, snapshot, scope) {
  undo = { key, snapshot, scope };
  $("undo-text").textContent = `${text}.`;
  $("undo").hidden = false;
  clearTimeout(undoTimer);
  undoTimer = setTimeout(hideUndo, 10000);
}

function hideUndo() {
  undo = null;
  $("undo").hidden = true;
}

$("undo-button").addEventListener("click", () => {
  if (!undo) return;
  const { key, snapshot, scope } = undo;
  hideUndo();
  const target = { key, scope, kind: "slot", row: null, err: el("div"), form: null, id: slotId(key, scope) };
  send(target, { op: "restore", snapshot }, (ok, error) => {
    if (!ok) statusEl.textContent = `Undo failed: ${error}`;
  });
});

// -- talking to the plugin ----------------------------------------------------------------------------
function send(v, request, onDone, opens = null) {
  const rid = ++seq;
  requests.set(rid, { v, onDone, opens });
  u3k.post({ kind: "edit", rid, key: v.key, scope: v.scope, ...request });
}

function findSettingView(key) {
  return built.get(key) || null;
}

function dirtyInside(v) {
  const a = document.activeElement;
  return !!(v && v.el && a && v.el.contains(a) && (a.dataset.dirty || a.tagName === "TEXTAREA"));
}

function rebuild(v) {
  if (!v || !v.el || !v.el.isConnected) return;
  const focusedId = treeEl.contains(document.activeElement) ? document.activeElement.closest(".row")?.dataset.id : null;
  const nested = `${JSON.stringify([v.key]).slice(0, -1)},`; // ids of the setting's JSON nodes
  for (const id of [...built.keys()]) {
    if (id === v.id || id.startsWith(nested)) built.delete(id);
  }
  const fresh = treeView(v.node, v.depth, v.parent);
  const node = render(fresh);
  v.el.replaceWith(node);
  const parent = v.parent;
  if (parent) parent.children = parent.children.map((c) => (c === v ? fresh : c));
  else rootViews = rootViews.map((c) => (c === v ? fresh : c));
  syncFilter([fresh]);
  if (focusedId) built.get(focusedId)?.row?.focus();
}

function applyLayers(layers) {
  for (const [key, view] of Object.entries(layers || {})) state.layers.set(key, view);
}

function refreshKeys(keys) {
  for (const key of keys) {
    const v = built.get(key);
    if (v && !dirtyInside(v)) rebuild(v);
  }
  if (state.words.length || state.setIn !== "any") applyFilter();
}

function onMessage(msg) {
  if (!msg || typeof msg !== "object") return;
  if (msg.kind === "init") {
    state.entries = new Map(msg.entries.map((e) => [e.key, e]));
    state.roots = buildTree(msg.entries);
    state.env = msg.env;
    state.denied = msg.denied || null;
    state.ready = true;
    statusEl.textContent = "Loading values…";
  } else if (msg.kind === "layers") {
    applyLayers(msg.layers);
    if (!treeEl.firstChild) {
      statusEl.hidden = true;
      showEnv();
      renderAll();
    } else {
      refreshKeys(Object.keys(msg.layers || {}));
    }
  } else if (msg.kind === "env") {
    state.env = { project_open: msg.project_open, project_name: msg.project_name, trusted: msg.trusted };
    showEnv();
    if (treeEl.firstChild) renderAll(); // the Project slot appears / goes, trust changes what it allows
  } else if (msg.kind === "result") {
    const req = requests.get(msg.rid);
    requests.delete(msg.rid);
    if (msg.layers) state.layers.set(msg.key, msg.layers);
    if (msg.ok) {
      if (req && req.opens) state.open.add(req.opens);
      const target = findSettingView(msg.key);
      if (target) {
        if (req && req.v.form) closeForm(req.v);
        rebuild(target);
      }
      if (state.words.length || state.setIn !== "any") applyFilter();
    }
    if (req) req.onDone(msg.ok, msg.error);
  }
}

// -- environment ---------------------------------------------------------------------------------------
function showEnv() {
  $("scope-hint").textContent = state.env.project_open
    ? `Project: ${state.env.project_name}`
    : "No folder open: only the User value can be set.";
  const banner = $("banner");
  const notes = [];
  if (state.denied) notes.push(state.denied);
  if (state.env.project_open && !state.env.trusted) {
    notes.push(
      "This folder is not trusted: machine-scoped settings in its project file are ignored (Project: Trust This Folder).",
    );
  }
  banner.hidden = notes.length === 0;
  banner.textContent = notes.join(" ");
}

// -- whole tree, filter ----------------------------------------------------------------------------------------
function renderAll() {
  built.clear();
  treeEl.replaceChildren();
  rootViews = state.roots.map((n) => treeView(n, 0, null));
  let prev = "";
  for (const v of rootViews) {
    if (v.kind === "setting" && v.node.section && v.node.section !== prev) {
      treeEl.append(el("div", "sep", v.node.section));
    }
    if (v.kind === "setting") prev = v.node.section || prev;
    treeEl.append(render(v));
  }
  treeEl.classList.toggle("nodesc", !state.showDesc);
  const first = treeEl.querySelector(".row");
  if (first) first.tabIndex = 0;
  applyFilter();
}

function settingOk(n) {
  const layers = layersOf(n.entry.key);
  if (!setInMatches(layers, state.setIn)) return false;
  return settingMatches(n.entry, effective(n.entry.key).value, state.words);
}

function applyFilter() {
  const words = (state.words = queryWords(state.query));
  const filtering = words.length > 0 || state.setIn !== "any";
  if (filtering && !state.openBeforeSearch) state.openBeforeSearch = new Set(state.open);
  if (!filtering && state.openBeforeSearch) {
    state.open = state.openBeforeSearch;
    state.openBeforeSearch = null;
  }
  let matched = 0;
  const mark = (nodes) => {
    for (const n of nodes) {
      if (n.kind === "setting") {
        n.match = settingOk(n);
        if (n.match) {
          matched++;
          if (words.length && !directMatch(n.entry, words)) state.open.add(n.id);
        }
      } else {
        mark(n.children);
        n.match = n.children.some((c) => c.match);
        if (n.match && filtering) state.open.add(n.id);
      }
    }
  };
  mark(state.roots);
  syncFilter(rootViews);
  highlight();
  $("empty").hidden = matched > 0;
  $("count").textContent = filtering ? `${matched} of ${state.entries.size}` : `${state.entries.size} settings`;
}

// Show / hide the built elements by the filter and build what a search opens.
function syncFilter(views) {
  for (const v of views) {
    let visible = true;
    if (v.kind === "setting") v.direct = !state.words.length || directMatch(v.entry, state.words);
    if (v.kind === "slot") {
      v.direct = v.parent.direct;
      if (state.words.length && !v.direct && hasKids(v)) state.open.add(v.id);
    } else if (v.kind === "value") {
      v.direct = v.parent.direct;
      if (state.words.length && !v.direct && hasKids(v)) state.open.add(v.id);
      visible = !state.words.length || v.direct || nestedMatches(v.name, valueOf(v), state.words);
    } else {
      visible = v.node.match !== false;
    }
    v.el.hidden = !visible;
    if (!visible || !hasKids(v)) continue;
    const open = isOpen(v);
    if (v.kind !== "setting") v.row.setAttribute("aria-expanded", String(open));
    if (open && !v.filled) fill(v);
    v.kids.hidden = !open;
    if (open) syncFilter(v.children);
  }
}

function setHl(elm, text) {
  if (!elm) return;
  if (!state.words.length) {
    if (elm.childElementCount) elm.textContent = text;
    return;
  }
  elm.replaceChildren(
    ...highlightParts(text, state.words).map((p) => {
      if (!p.hit) return document.createTextNode(p.text);
      const m = el("mark", "", p.text);
      return m;
    }),
  );
}

function highlight() {
  hlBudget = 400;
  const walk = (views) => {
    for (const v of views) {
      if (v.el.hidden || hlBudget <= 0) continue;
      hlBudget--;
      setHl(v.nameEl, v.nameText);
      setHl(v.descEl, v.descText);
      if (!v.kids.hidden) walk(v.children);
    }
  };
  walk(rootViews);
}

let filterTimer = 0;
searchEl.addEventListener("input", () => {
  state.query = searchEl.value;
  clearTimeout(filterTimer);
  filterTimer = setTimeout(applyFilter, 90);
});
searchEl.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") {
    ev.preventDefault();
    ev.stopPropagation();
    searchEl.value = "";
    state.query = "";
    applyFilter();
  } else if (ev.key === "ArrowDown") {
    ev.preventDefault();
    const first = visibleRows()[0];
    if (first) first.focus();
  }
});
$("setin").value = state.setIn;
$("setin").addEventListener("change", (ev) => {
  state.setIn = parseSetIn(ev.target.value);
  applyFilter();
  saveState();
});
$("descriptions").checked = state.showDesc;
$("descriptions").addEventListener("change", (ev) => {
  state.showDesc = ev.target.checked;
  treeEl.classList.toggle("nodesc", !state.showDesc);
  saveState();
});
$("expand").addEventListener("click", () => {
  let budget = 4000;
  const open = (views) => {
    for (const v of views) {
      if (budget-- <= 0 || !hasKids(v)) continue;
      state.open.add(v.id);
      if (!v.filled) fill(v);
      v.kids.hidden = false;
      if (v.kind !== "setting") v.row.setAttribute("aria-expanded", "true");
      open(v.children);
    }
  };
  open(rootViews);
  syncFilter(rootViews);
  highlight();
  saveState();
});
$("collapse").addEventListener("click", () => {
  state.open.clear();
  if (state.openBeforeSearch) state.openBeforeSearch.clear();
  const close = (views) => {
    for (const v of views) {
      if (!hasKids(v)) continue;
      if (v.kind !== "setting") {
        v.row.setAttribute("aria-expanded", "false");
        v.kids.hidden = true;
      }
      close(v.children);
    }
  };
  close(rootViews);
  saveState();
});

// -- keyboard ------------------------------------------------------------------------------------------------
function visibleRows() {
  return [...treeEl.querySelectorAll(".row")].filter((r) => !r.closest("[hidden]"));
}

function viewOf(row) {
  return built.get(row.dataset.id) || null;
}

function editRow(v) {
  if (v.kind === "setting") {
    const first = v.children[0];
    if (first) first.row.focus();
    return;
  }
  const input = v.row.querySelector("input.val:not([type=checkbox])");
  if (input) {
    input.focus();
    input.select();
  } else if (v.kind !== "group") {
    if (v.canEdit) openForm(v, "json");
  } else {
    toggle(v);
  }
}

treeEl.addEventListener("focusin", (ev) => {
  const row = ev.target.closest(".row");
  if (!row) return;
  for (const r of treeEl.querySelectorAll('.row[tabindex="0"]')) r.tabIndex = -1;
  for (const r of treeEl.querySelectorAll(".row.cur")) r.classList.remove("cur");
  row.tabIndex = 0;
  row.classList.add("cur");
});

treeEl.addEventListener("keydown", (ev) => {
  const row = ev.target;
  if (!(row instanceof HTMLElement) || !row.classList.contains("row")) return;
  const v = viewOf(row);
  if (!v) return;
  const rows = visibleRows();
  const at = rows.indexOf(row);
  const go = (r) => {
    if (r) {
      ev.preventDefault();
      r.focus();
      r.scrollIntoView({ block: "nearest" });
    }
  };
  switch (ev.key) {
    case "ArrowDown":
      go(rows[at + 1]);
      break;
    case "ArrowUp":
      go(rows[at - 1]);
      break;
    case "Home":
      go(rows[0]);
      break;
    case "End":
      go(rows[rows.length - 1]);
      break;
    case "ArrowRight":
      ev.preventDefault();
      if (foldable(v) && !isOpen(v)) toggle(v, true);
      else if (hasKids(v)) go(rows[at + 1]);
      break;
    case "ArrowLeft":
      ev.preventDefault();
      if (foldable(v) && isOpen(v)) toggle(v, false);
      else if (v.parent) go(v.parent.row);
      break;
    case "Enter":
    case "F2":
      ev.preventDefault();
      editRow(v);
      break;
    case " ": {
      const box = row.querySelector("input[type=checkbox]");
      if (box) {
        ev.preventDefault();
        box.click();
      } else if (foldable(v)) {
        ev.preventDefault();
        toggle(v);
      }
      break;
    }
    case "Delete":
      ev.preventDefault();
      if ((v.kind === "value" && v.canEdit) || (v.kind === "slot" && slotData(v).set)) doDelete(v);
      break;
    default:
  }
});

document.addEventListener("keydown", (ev) => {
  if ((ev.ctrlKey || ev.metaKey) && !ev.shiftKey && !ev.altKey && ev.key.toLowerCase() === "f") {
    ev.preventDefault();
    searchEl.focus();
    searchEl.select();
  }
});

// -- start ------------------------------------------------------------------------------------------------------
u3k.onMessage(onMessage);
u3k.post({ kind: "ready" });
setTimeout(() => {
  if (!state.ready) statusEl.textContent = "Waiting for the Settings Editor plugin…";
}, 4000);
