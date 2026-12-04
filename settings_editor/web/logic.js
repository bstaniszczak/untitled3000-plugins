// The pure helpers of the settings tree page (no DOM): the tree built from the schema, the
// JSON children of a value, search matching and highlighting. Tested under node
// (tests/settings_editor/js/test_logic.mjs).

export function jsonType(value) {
  if (value === null || value === undefined) return "null";
  if (Array.isArray(value)) return "array";
  if (typeof value === "object") return "object";
  if (typeof value === "number") return "number";
  if (typeof value === "boolean") return "boolean";
  return "string";
}

export function isContainer(value) {
  const t = jsonType(value);
  return t === "object" || t === "array";
}

/** `{5}` / `[2]` for a container, "" for anything else. */
export function summary(value) {
  if (Array.isArray(value)) return `[${value.length}]`;
  if (jsonType(value) === "object") return `{${Object.keys(value).length}}`;
  return "";
}

/** The JSON children of an object or array: [{name, comp, value}] (`comp` is the path item:
 * the key, or the index as a number). */
export function valueChildren(value) {
  if (Array.isArray(value)) return value.map((v, i) => ({ name: String(i), comp: i, value: v }));
  if (jsonType(value) === "object") {
    return Object.keys(value).map((k) => ({ name: k, comp: k, value: value[k] }));
  }
  return [];
}

export function nodeId(key, path = []) {
  return JSON.stringify([key, ...path]);
}

/** One segment of a `docs` key (API 1.6): a backslash is doubled, a dot gets a backslash. */
export function escapeSegment(segment) {
  return String(segment).replaceAll("\\", "\\\\").replaceAll(".", "\\.");
}

/** The `docs` key of a path below the setting: the escaped segments joined with ".". */
export function docPath(path) {
  return path.map(escapeSegment).join(".");
}

/** The description of a nested element: `docs` of the schema entry (only the maps of named entries,
 * such as the language servers, have it), looked up by exactly the editor's key. The
 * keys have no array indexes, so an element inside a list has no description of its own. */
export function docFor(entry, path) {
  const docs = entry.docs || {};
  if (!path.length || path.some((p) => typeof p === "number")) return "";
  return Object.hasOwn(docs, docPath(path)) ? docs[docPath(path)] : "";
}

/** The schema entries (in the editor's order) as a tree of nodes by the dotted keys:
 * {id, kind: "group" | "setting", name, section, children, entry?}. A group's section is the
 * first one of its settings. */
export function buildTree(entries) {
  const roots = [];
  const groups = new Map(); // id -> group node
  const settings = new Map(); // id -> setting node
  for (const entry of entries) {
    const parts = entry.key.split(".");
    let list = roots;
    let prefix = "";
    let i = 0;
    for (; i < parts.length - 1; i++) {
      const id = prefix ? `${prefix}.${parts[i]}` : parts[i];
      if (settings.has(id)) break; // a setting sits where a group is needed
      let group = groups.get(id);
      if (!group) {
        group = { id, kind: "group", name: parts[i], section: entry.section || "", children: [] };
        groups.set(id, group);
        list.push(group);
      }
      list = group.children;
      prefix = id;
    }
    const name = parts.slice(i).join(".");
    const node = { id: entry.key, kind: "setting", name, section: entry.section || "", entry, children: [] };
    settings.set(entry.key, node);
    list.push(node);
  }
  return roots;
}

export function* walkSettings(nodes) {
  for (const n of nodes) {
    if (n.kind === "setting") yield n;
    else yield* walkSettings(n.children);
  }
}

// -- search ---------------------------------------------------------------------------------
export function queryWords(query) {
  return String(query || "")
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean);
}

export function hasAll(text, words) {
  const t = text.toLowerCase();
  return words.every((w) => t.includes(w));
}

export function valueText(value) {
  if (value === null || value === undefined) return "null";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/** key / description / section of a setting match every word. */
export function directMatch(entry, words) {
  return hasAll(`${entry.key} ${entry.description || ""} ${entry.section || ""}`, words);
}

/** A setting matches by its key, description, section or (JSON text of its) value. */
export function settingMatches(entry, value, words) {
  if (!words.length) return true;
  return directMatch(entry, words) || hasAll(valueText(value), words);
}

/** A nested element matches by its key / index or its value (a container: any text inside). */
export function nestedMatches(name, value, words) {
  return !words.length || hasAll(`${name} ${valueText(value)}`, words);
}

/** [{text, hit}] — `text` cut at the places `words` occur (case-insensitive, merged). */
export function highlightParts(text, words) {
  if (!words.length || !text) return [{ text, hit: false }];
  const low = text.toLowerCase();
  const marks = new Array(text.length).fill(false);
  for (const w of words) {
    for (let at = low.indexOf(w); at !== -1; at = low.indexOf(w, at + 1)) {
      for (let i = at; i < at + w.length; i++) marks[i] = true;
    }
  }
  const parts = [];
  let start = 0;
  for (let i = 1; i <= text.length; i++) {
    if (i === text.length || marks[i] !== marks[start]) {
      parts.push({ text: text.slice(start, i), hit: marks[start] });
      start = i;
    }
  }
  return parts;
}

/** The text of an `effective` / origin note. */
export function originLabel(origin) {
  return origin === "project" ? "project" : origin === "user" ? "user" : "default";
}

// -- the two slots of a setting (User, Project) -----------------------------------------------
export const SCOPES = ["user", "project"];
export const SCOPE_LABEL = { user: "User", project: "Project" };

/** The slots a setting shows: User, and Project only while a folder is open. */
export function slotScopes(env) {
  return env && env.project_open ? SCOPES : ["user"];
}

/** A machine-scoped setting in the project of a folder that is not trusted: the editor ignores
 * the project value (and refuses to write it; Reset still works). */
export function projectBlocked(entry, env) {
  return !!(entry && entry.machine && env && env.project_open && !env.trusted);
}

/** The layers of a setting with the defaults filled in (a view the page has not got yet). */
function viewsOf(entry, layers) {
  const empty = { set: false, value: entry ? entry.default : null, origin: "default" };
  const l = layers || {};
  return {
    user: l.user || empty,
    project: l.project || empty,
    default: l.default !== undefined ? l.default : empty.value,
  };
}

/** The value that applies and where it comes from: the project when it sets the key (unless
 * the folder's value is ignored), else the user, else the default. */
export function effectiveOf(entry, layers, env) {
  const v = viewsOf(entry, layers);
  if (v.project.set && slotScopes(env).includes("project") && !projectBlocked(entry, env)) {
    return { value: v.project.value, from: "project" };
  }
  if (v.user.set) return { value: v.user.value, from: "user" };
  return { value: v.default, from: "default" };
}

/** Everything a slot's row needs: `set`, `value` (its own, else the inherited one: `origin`
 * says whose), `wins` (this slot is what applies), `canEdit` / `canReset` and, when it cannot
 * be edited, the `reason` (shown with the slot). */
export function slotInfo(entry, scope, layers, env) {
  const view = viewsOf(entry, layers)[scope];
  const blocked = scope === "project" && projectBlocked(entry, env);
  return {
    scope,
    label: SCOPE_LABEL[scope],
    set: view.set,
    value: view.value,
    origin: view.origin,
    wins: effectiveOf(entry, layers, env).from === scope,
    ignored: blocked && view.set,
    canEdit: !blocked,
    canReset: view.set,
    reason: blocked
      ? "This folder is not trusted: the setting names a program to run, so the project cannot set it. Trust the folder (Project: Trust This Folder) or set it for the user."
      : "",
  };
}

/** The "set in" filter: `any` (all), `user` / `project` (that slot sets it) or `modified`
 * (either does). */
export function setInMatches(layers, mode) {
  const l = layers || {};
  const user = !!(l.user && l.user.set);
  const project = !!(l.project && l.project.set);
  if (mode === "user") return user;
  if (mode === "project") return project;
  if (mode === "modified") return user || project;
  return true;
}

/** The id of a slot or of an element inside one (ids of the setting's JSON nodes). */
export function slotId(key, scope, path = []) {
  return nodeId(key, [`@${scope}`, ...path]);
}

export function parseSetIn(value, legacyModified = false) {
  if (["any", "user", "project", "modified"].includes(value)) return value;
  return legacyModified ? "modified" : "any";
}
