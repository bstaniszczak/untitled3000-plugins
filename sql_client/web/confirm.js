// The confirmation before risky statements run on a writable connection: u3k.data =
// {connection, target, total, statements: [{sql, reasons, count, limit}]}. Ends with "run"
// or null (Cancel, Escape). Cancel has the focus, so Enter does not run anything.

const $ = (id) => document.getElementById(id);
const data = u3k.data || {};
const items = data.statements || [];

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

const intro = $("intro");
const flagged = items.length === 1 ? "This statement" : `${items.length} statements`;
const of = data.total > items.length ? ` (of the ${data.total} to run)` : "";
intro.append(
  `${flagged}${of} may change or remove data on `,
  el("strong", "", data.connection || "?"),
  el("span", "muted", ` — ${data.target || ""}`),
);

for (const s of items) {
  const box = el("div", "item");
  box.appendChild(el("pre", "", s.sql));
  const ul = el("ul");
  for (const r of s.reasons || []) ul.appendChild(el("li", "", r));
  box.appendChild(ul);
  if (s.count !== null && s.count !== undefined) {
    const n = s.limit ? Math.min(s.limit, s.count) : s.count;
    const text = s.limit && s.limit < s.count ? `up to ${n} of ${s.count} rows` : `${n} rows`;
    box.appendChild(el("div", "rows warning", `It touches ${text}.`));
  }
  $("list").appendChild(box);
}

$("cancel").addEventListener("click", () => u3k.close(null));
$("run").addEventListener("click", () => u3k.close("run"));
$("cancel").focus();
