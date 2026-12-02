// The Peek pane: the skeleton of the type at the caret, highlighted, with its bases,
// subtypes, methods defined elsewhere and other definitions; a click opens one.
const $ = (id) => document.getElementById(id);
const title = $("title");
const where = $("where");
const code = $("code");
const sections = $("sections");
const pin = $("pin");
let pinned = false;

const KEYWORDS = {
  python: "class def return if else elif for while in is not and or None True False self async await with as pass yield lambda import from raise try except finally global nonlocal",
  go: "type struct interface func return map chan package import var const if else for range go defer select case switch default break continue nil true false",
  rust: "pub struct enum trait impl fn let mut self Self where for in if else match return use mod crate super dyn ref move const static unsafe async await type as true false",
  c: "struct union enum typedef const static extern unsigned signed void int char short long float double return if else for while sizeof volatile inline",
  cpp: "class struct union enum typedef const static extern unsigned signed void int char short long float double bool return if else for while sizeof virtual override final public private protected template typename namespace using operator friend explicit inline noexcept constexpr auto true false nullptr this new delete",
};
const COMMENT = { python: "#", go: "//", rust: "//", c: "//", cpp: "//" };

function highlight(text, lang) {
  const kw = new Set((KEYWORDS[lang] || "").split(" "));
  const line = COMMENT[lang] || "//";
  const out = document.createDocumentFragment();
  const re = new RegExp(
    String.raw`(\/\*[\s\S]*?\*\/|` + line.replace(/\//g, "\\/") + String.raw`[^\n]*)|("""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|` + "`[^`]*`" + String.raw`)|(\b\d[\w.]*\b)|([A-Za-z_]\w*)|(…|\.\.\.)`,
    "g",
  );
  let at = 0;
  for (const m of text.matchAll(re)) {
    if (m.index > at) out.append(text.slice(at, m.index));
    const span = document.createElement("span");
    span.textContent = m[0];
    if (m[1]) span.className = "c";
    else if (m[2]) span.className = "s";
    else if (m[3]) span.className = "n";
    else if (m[4]) span.className = kw.has(m[4]) ? "k" : /^[A-Z]/.test(m[4]) ? "t" : "";
    else span.className = "fold";
    out.append(span.className ? span : m[0]);
    at = m.index + m[0].length;
  }
  out.append(text.slice(at));
  return out;
}

function item(text, open) {
  const el = document.createElement("div");
  el.className = "item" + (open ? " link" : "");
  el.textContent = text;
  if (open) {
    el.title = `${open.path}:${open.line + 1}`;
    el.addEventListener("click", () => u3k.post({ kind: "open", path: open.path, line: open.line }));
  }
  return el;
}

function section(name, rows) {
  if (!rows.length) return;
  const h = document.createElement("h3");
  h.textContent = name;
  sections.append(h, ...rows);
}

function short(path) {
  const parts = path.split(/[\\/]/);
  return parts.slice(-2).join("/");
}

function render(msg) {
  sections.replaceChildren();
  const t = msg.type;
  if (!t) {
    title.textContent = "No type at the caret.";
    where.textContent = msg.truncated ? "The project is larger than code_peek.max_files: only part is indexed." : "";
    code.replaceChildren();
    return;
  }
  title.textContent = `${t.kind} ${t.name}` + (t.bases.length ? ` : ${t.bases.join(", ")}` : "");
  where.textContent = `${short(t.path)}:${t.line + 1}`;
  where.onclick = () => u3k.post({ kind: "open", path: t.path, line: t.line });
  where.style.cursor = "pointer";
  code.replaceChildren(highlight(t.skeleton, t.lang));
  section("Members", t.members.map((m) => item(m.signature, { path: t.path, line: m.line })));
  section("Defined elsewhere", t.extra.map((m) => item(`${m.signature}  — ${short(m.path)}`, m)));
  section("Implements", t.implements.map((x) => item(x)));
  section("Subtypes", t.subtypes.map((s) => item(`${s.kind} ${s.name}  — ${short(s.path)}`, s)));
  section("Other definitions", (msg.others || []).map((o) => item(`${o.kind} ${o.name}  — ${short(o.path)}:${o.line + 1}`, o)));
}

u3k.onMessage((msg) => {
  if (!msg) return;
  if (msg.kind === "error") {
    title.textContent = "Code Peek: " + msg.message;
    return;
  }
  if (msg.kind === "peek" && !pinned) render(msg);
});
pin.addEventListener("click", () => {
  pinned = !pinned;
  pin.classList.toggle("on", pinned);
  if (!pinned) u3k.post({ kind: "ready" });
});
u3k.post({ kind: "ready" });
