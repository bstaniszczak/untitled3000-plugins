// The Django URLs pane: every URL pattern (route, name, view), filtered and grouped;
// a click (or Enter) opens the view. The data comes from the plugin (u3k.onMessage).
const $ = (id) => document.getElementById(id);
const search = $("search");
const group = $("group");
const list = $("list");
const statusLine = $("status");
const empty = $("empty");

let rows = [];
let visible = [];
let current = -1; // position in `visible`

const saved = u3k.state || {};
if (saved.group) group.value = saved.group;
if (saved.search) search.value = saved.search;

function remember() {
  u3k.setState({ group: group.value, search: search.value });
}

function matches(row, words) {
  const text = [row.route, row.name, row.view, row.app, row.decorators.join(" ")]
    .join(" ")
    .toLowerCase();
  return words.every((w) => text.includes(w));
}

function keyOf(row) {
  if (group.value === "app") return row.app || "(no app)";
  if (group.value === "namespace") return row.namespace || "(no namespace)";
  return "";
}

function element(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
}

function render() {
  const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = rows.filter((r) => matches(r, words));
  list.replaceChildren();
  empty.hidden = shown.length > 0;
  if (!shown.length) {
    empty.textContent = rows.length ? "No URL matches the filter." : "No URL patterns.";
  }
  const groups = new Map();
  for (const r of shown) {
    const k = keyOf(r);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(r);
  }
  const keys = [...groups.keys()].sort((a, b) => a.localeCompare(b));
  visible = [];
  for (const k of keys) {
    if (k) list.append(element("div", "group", `${k} (${groups.get(k).length})`));
    for (const r of groups.get(k)) {
      const div = element("div", r.can_open ? "row" : "row closed");
      div.dataset.pos = String(visible.length);
      visible.push(r);
      const head = element("div");
      head.append(element("span", "route", r.route));
      if (r.name) head.append(element("span", "name", r.name));
      if (r.kind === "class") head.append(element("span", "tag", "class"));
      if (r.kind === "include") head.append(element("span", "tag", "include"));
      if (r.admin) head.append(element("span", "tag", "admin"));
      if (r.i18n) head.append(element("span", "tag", "i18n"));
      div.append(head);
      const deco = r.decorators.length ? `  @${r.decorators.join(" @")}` : "";
      const where = r.where ? `  ·  ${r.where}` : "";
      div.append(element("div", "view", `${r.view}${deco}${where}`));
      div.title = r.can_open ? "Open the view" : "The view's source is not available";
      if (r.admin) div.title += " (a URL the Django admin generates)";
      list.append(div);
    }
  }
  current = -1;
}

function open(pos) {
  const r = visible[pos];
  if (r && r.can_open) u3k.post({ kind: "open", index: r.index });
}

function setCurrent(pos) {
  list.querySelectorAll(".row.current").forEach((el) => el.classList.remove("current"));
  if (!visible.length) return;
  current = Math.max(0, Math.min(pos, visible.length - 1));
  const el = list.querySelector(`.row[data-pos="${current}"]`);
  if (el) {
    el.classList.add("current");
    el.scrollIntoView({ block: "nearest" });
  }
}

list.addEventListener("click", (e) => {
  const row = e.target.closest(".row");
  if (row) open(Number(row.dataset.pos));
});

list.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") setCurrent(current + 1);
  else if (e.key === "ArrowUp") setCurrent(current - 1);
  else if (e.key === "Enter" && current >= 0) open(current);
  else return;
  e.preventDefault();
});

search.addEventListener("input", () => {
  remember();
  render();
});

search.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown" && visible.length) {
    list.focus();
    setCurrent(0);
    e.preventDefault();
  } else if (e.key === "Enter" && visible.length === 1) {
    open(0);
  }
});

group.addEventListener("change", () => {
  remember();
  render();
});

$("refresh").addEventListener("click", () => u3k.post({ kind: "refresh" }));

u3k.onMessage((msg) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.kind === "loading") {
    statusLine.textContent = "Reading the project…";
    statusLine.className = "status muted";
  } else if (msg.kind === "urls") {
    rows = Array.isArray(msg.rows) ? msg.rows : [];
    const count = rows.length ? ` · ${rows.length} URLs` : "";
    statusLine.textContent = `${msg.status || ""}${count}`;
    const tone = msg.error ? "error" : msg.mode === "static" ? "static" : "muted";
    statusLine.className = `status ${tone}`;
    render();
  }
});

u3k.post({ kind: "ready" });
