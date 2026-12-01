// The results panel of a SQL tab: a tab per result set plus Messages; a virtual grid (only
// the rows on screen are in the DOM) with paging; CSV export. Talks to the plugin through
// window.u3k (u3k.onMessage / u3k.post). Values arrive ready to show: null = NULL, strings,
// {hex, size} for binary data, {text, length} for a long text that was cut.

const ROW_H = 22;
const OVERSCAN = 8;
const MAX_COL_W = 420;
const MIN_COL_W = 48;

const $ = (id) => document.getElementById(id);
const tabsEl = $("tabs");
const gridEl = $("grid");
const sizerEl = $("sizer");
const headEl = $("head");
const rowsEl = $("rows");
const messagesEl = $("messages");
const emptyEl = $("empty");

const state = {
  results: [], // {id, title, sql, columns, rows, offset, has_more, total, widths, loading}
  messages: [],
  active: null, // a result id, or "messages"
  running: false,
  pageSize: 500,
  selected: null, // [row index in page, column]
  unseenErrors: 0,
};

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function valueText(v) {
  if (v === null || v === undefined) return "NULL";
  if (typeof v === "object") {
    if ("hex" in v) return `0x${v.hex}${v.size * 2 > v.hex.length ? "…" : ""}`;
    if ("text" in v) return v.text;
  }
  return String(v);
}

function cellNode(v, col) {
  const d = el("div", col.numeric ? "cell num" : "cell");
  d.style.width = `${col.width}px`;
  if (v === null || v === undefined) {
    d.appendChild(el("span", "null", "NULL"));
  } else if (typeof v === "object" && "hex" in v) {
    d.appendChild(el("span", "bin", `${valueText(v)} (${v.size} B)`));
    d.title = `${v.size} bytes`;
  } else if (typeof v === "object" && "text" in v) {
    d.appendChild(document.createTextNode(v.text));
    d.appendChild(el("span", "cut", ` … (${v.length} characters)`));
  } else {
    d.textContent = String(v);
    if (d.textContent.length > 40) d.title = d.textContent.slice(0, 2000);
  }
  return d;
}

function measure(result) {
  const cols = result.columns.map((c) => ({ ...c }));
  const sample = result.rows.slice(0, 200);
  cols.forEach((c, i) => {
    let chars = c.name.length + (c.type ? c.type.length + 1 : 0);
    for (const row of sample) {
      const t = valueText(row[i]);
      if (t.length > chars) chars = t.length;
      if (chars > 60) break;
    }
    c.width = Math.max(MIN_COL_W, Math.min(MAX_COL_W, Math.round(chars * 7.4 + 16)));
  });
  const last = result.offset + Math.max(result.rows.length, 1);
  const rownum = { name: "#", width: Math.max(36, String(last).length * 8 + 14) };
  return { cols, rownum };
}

function activeResult() {
  return state.results.find((r) => r.id === state.active) || null;
}

// -- tabs ------------------------------------------------------------------------------------
function renderTabs() {
  tabsEl.replaceChildren();
  for (const r of state.results) {
    const b = el("button", "tab", r.title);
    b.type = "button";
    b.setAttribute("role", "tab");
    b.setAttribute("aria-selected", String(state.active === r.id));
    b.title = r.sql;
    b.onclick = () => activate(r.id);
    tabsEl.appendChild(b);
  }
  const m = el("button", "tab", "Messages");
  m.type = "button";
  m.setAttribute("role", "tab");
  m.setAttribute("aria-selected", String(state.active === "messages"));
  if (state.unseenErrors && state.active !== "messages") m.classList.add("has-error");
  if (state.messages.length) m.appendChild(el("span", "count muted", String(state.messages.length)));
  m.onclick = () => activate("messages");
  tabsEl.appendChild(m);
}

function activate(id) {
  state.active = id;
  state.selected = null;
  if (id === "messages") state.unseenErrors = 0;
  render();
}

// -- the grid --------------------------------------------------------------------------------
function renderGrid(resetScroll) {
  const r = activeResult();
  if (!r) return;
  if (!r.layout) r.layout = measure(r);
  const { cols, rownum } = r.layout;
  const width = rownum.width + cols.reduce((s, c) => s + c.width, 0);
  headEl.replaceChildren();
  headEl.style.width = `${width}px`;
  const h0 = el("div", "cell rownum", "#");
  h0.style.width = `${rownum.width}px`;
  headEl.appendChild(h0);
  for (const c of cols) {
    const h = el("div", c.numeric ? "cell num" : "cell", c.name);
    if (c.type) h.appendChild(el("span", "type", c.type));
    h.style.width = `${c.width}px`;
    h.title = c.type ? `${c.name} (${c.type})` : c.name;
    headEl.appendChild(h);
  }
  sizerEl.style.width = `${width}px`;
  sizerEl.style.height = `${ROW_H + r.rows.length * ROW_H}px`;
  if (resetScroll) gridEl.scrollTop = 0;
  renderRows();
}

function renderRows() {
  const r = activeResult();
  if (!r || gridEl.hidden) return;
  const { cols, rownum } = r.layout;
  const top = Math.max(0, gridEl.scrollTop - ROW_H);
  const first = Math.max(0, Math.floor(top / ROW_H) - OVERSCAN);
  const count = Math.ceil(gridEl.clientHeight / ROW_H) + 2 * OVERSCAN;
  const last = Math.min(r.rows.length, first + count);
  const frag = document.createDocumentFragment();
  for (let i = first; i < last; i++) {
    const row = el("div", i % 2 ? "row odd" : "row");
    row.style.top = `${ROW_H + i * ROW_H}px`;
    const n = el("div", "cell rownum", String(r.offset + i + 1));
    n.style.width = `${rownum.width}px`;
    row.appendChild(n);
    const values = r.rows[i];
    cols.forEach((c, j) => {
      const cell = cellNode(values[j], c);
      cell.dataset.r = String(i);
      cell.dataset.c = String(j);
      if (state.selected && state.selected[0] === i && state.selected[1] === j) {
        cell.classList.add("selected");
      }
      row.appendChild(cell);
    });
    frag.appendChild(row);
  }
  rowsEl.replaceChildren(frag);
}

gridEl.addEventListener("scroll", () => requestAnimationFrame(renderRows));
window.addEventListener("resize", () => requestAnimationFrame(renderRows));

gridEl.addEventListener("click", (e) => {
  const cell = e.target.closest(".cell[data-r]");
  if (!cell) return;
  state.selected = [Number(cell.dataset.r), Number(cell.dataset.c)];
  renderRows();
});

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const t = el("textarea");
    t.value = text;
    document.body.appendChild(t);
    t.select();
    document.execCommand("copy");
    t.remove();
  }
}

gridEl.addEventListener("keydown", (e) => {
  const r = activeResult();
  if (!r || !state.selected) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c") {
    const [i, j] = state.selected;
    const v = r.rows[i] ? r.rows[i][j] : null;
    copy(valueText(v));
    e.preventDefault();
  }
});

// -- paging and export -----------------------------------------------------------------------
function renderTools() {
  const r = activeResult();
  const onGrid = Boolean(r);
  $("prev").hidden = !onGrid;
  $("next").hidden = !onGrid;
  $("export").hidden = !onGrid;
  if (!onGrid) showExportMenu(false);
  $("clear").hidden = state.active !== "messages" || !state.messages.length;
  $("running").hidden = !state.running;
  $("cancel").hidden = !state.running;
  const range = $("range");
  if (!r) {
    range.textContent = "";
    return;
  }
  const from = r.rows.length ? r.offset + 1 : 0;
  const to = r.offset + r.rows.length;
  let of = "";
  if (r.total !== null && r.total !== undefined) of = ` of ${r.total}`;
  else if (r.has_more) of = " of more";
  range.textContent = r.error ? r.error : `rows ${from}–${to}${of}`;
  range.className = r.error ? "error" : "muted";
  $("prev").disabled = r.loading || r.offset === 0;
  $("next").disabled = r.loading || !r.has_more;
}

function page(delta) {
  const r = activeResult();
  if (!r || r.loading) return;
  const offset = Math.max(0, r.offset + delta * state.pageSize);
  r.loading = true;
  r.error = null;
  renderTools();
  u3k.post({ kind: "page", id: r.id, offset });
}

$("prev").onclick = () => page(-1);
$("next").onclick = () => page(1);
// CSV ▾: all rows or this page; the plugin asks where with the system's Save dialog
const exportMenu = $("export-menu");
function showExportMenu(open) {
  exportMenu.hidden = !open;
  $("export").setAttribute("aria-expanded", String(open));
  if (open) exportMenu.querySelector("button").focus();
}
$("export").onclick = (e) => {
  e.stopPropagation();
  showExportMenu(exportMenu.hidden);
};
for (const b of exportMenu.querySelectorAll("button")) {
  b.onclick = () => {
    showExportMenu(false);
    const r = activeResult();
    if (r) u3k.post({ kind: "export", id: r.id, scope: b.dataset.scope, offset: r.offset });
  };
}
document.addEventListener("click", () => showExportMenu(false));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !exportMenu.hidden) {
    showExportMenu(false);
    $("export").focus();
    e.stopPropagation();
  }
});
$("clear").onclick = () => u3k.post({ kind: "clear_messages" });
$("cancel").onclick = () => u3k.post({ kind: "cancel" });

// -- messages --------------------------------------------------------------------------------
function messageNode(m) {
  const d = el("div", `msg ${m.level}`);
  d.appendChild(el("time", "", m.time));
  d.appendChild(el("span", "", m.text));
  return d;
}

function renderMessages() {
  messagesEl.replaceChildren(...state.messages.map(messageNode));
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

// -- everything ------------------------------------------------------------------------------
function render(resetScroll = true) {
  const r = activeResult();
  const showMessages = state.active === "messages";
  const nothing = !r && (!showMessages || !state.messages.length) && !state.results.length;
  gridEl.hidden = !r;
  messagesEl.hidden = !showMessages || nothing;
  emptyEl.hidden = !nothing && !(showMessages && !state.messages.length);
  renderTabs();
  renderTools();
  if (r) renderGrid(resetScroll);
  if (showMessages) renderMessages();
}

function onMessage(msg) {
  if (!msg || typeof msg !== "object") return;
  switch (msg.kind) {
    case "replay":
      state.results = msg.results || [];
      state.messages = msg.messages || [];
      state.running = Boolean(msg.running);
      if (msg.page_size) state.pageSize = msg.page_size;
      state.active = state.results.length ? state.results[0].id : "messages";
      render();
      break;
    case "reset":
      state.results = [];
      state.running = true;
      state.active = "messages";
      state.unseenErrors = 0;
      render();
      break;
    case "state":
      state.running = Boolean(msg.running);
      if (!state.running && !state.results.length) state.active = "messages";
      render(false);
      break;
    case "result": {
      const first = state.results.length === 0;
      state.results.push(msg.result);
      if (first || state.active === "messages") state.active = msg.result.id;
      render(first);
      break;
    }
    case "rows": {
      const r = state.results.find((x) => x.id === msg.id);
      if (!r) break;
      Object.assign(r, {
        rows: msg.rows,
        offset: msg.offset,
        has_more: msg.has_more,
        total: msg.total,
        loading: false,
        error: null,
        layout: null,
      });
      state.selected = null;
      if (state.active === r.id) render(true);
      break;
    }
    case "rows_error": {
      const r = state.results.find((x) => x.id === msg.id);
      if (!r) break;
      r.loading = false;
      r.error = msg.message;
      renderTools();
      break;
    }
    case "message":
      state.messages.push({ level: msg.level, text: msg.text, time: msg.time });
      if (state.messages.length > 500) state.messages.splice(0, state.messages.length - 500);
      if (msg.level === "error") {
        state.unseenErrors += 1;
        if (!state.results.length) state.active = "messages";
      }
      if (state.active === "messages") {
        render(false);
      } else {
        renderTabs();
      }
      break;
    case "clear_messages":
      state.messages = [];
      render(false);
      break;
    default:
      break;
  }
}

render();
u3k.onMessage(onMessage);
