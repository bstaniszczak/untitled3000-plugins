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
