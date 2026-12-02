// The connection form (SQL: Add Connection… / Edit Connection…): u3k.data =
// {mode, connection, has_password, project, names, dialects, default_ports}. "Test
// connection" asks the plugin (u3k.post {kind: "test", connection, password, layer} →
// {kind: "test_result"}: tested by the rules of that layer); Save ends
// the dialog with {connection, password, layer, forget_password}. Passwords never go to
// the settings: the plugin keeps them in the system keychain.

const $ = (id) => document.getElementById(id);
const data = u3k.data || {};
const ports = data.default_ports || { postgresql: 5432, mysql: 3306 };
const taken = new Set(data.names || []);
const original = data.connection || null;
const status = $("status");

function show(text, cls = "muted") {
  status.textContent = text;
  status.className = cls;
}

function dialectChanged() {
  const d = $("dialect").value;
  const sqlite = d === "sqlite";
  for (const e of document.querySelectorAll(".server")) e.classList.toggle("hide", sqlite);
  for (const e of document.querySelectorAll(".file")) e.classList.toggle("hide", !sqlite);
  const port = $("port");
  const defaults = Object.values(ports).map(String);
  if (!sqlite && (!port.value || defaults.includes(port.value))) port.value = String(ports[d] || "");
}

function fill() {
  const c = original || { dialect: "postgresql", confirm_risky: true };
  $("name").value = c.name || "";
  $("dialect").value = c.dialect || "postgresql";
  $("host").value = c.host || "";
  $("port").value = c.port ? String(c.port) : "";
  $("database").value = c.database || "";
  $("user").value = c.user || "";
  $("path").value = c.path || "";
  $("read_only").checked = Boolean(c.read_only);
  $("confirm_risky").checked = c.confirm_risky !== false;
  const options = { ...(c.options || {}) };
  $("create").checked = Boolean(options.create);
  delete options.create;
  $("options").value = Object.keys(options).length ? JSON.stringify(options) : "";
  $("password-hint").textContent = data.has_password
    ? "a password is saved in the system keychain — leave empty to keep it"
    : "empty: PGPASSWORD / ~/.pgpass / ~/.my.cnf, else you are asked on connect";
  $("forget-row").hidden = !data.has_password;
  if (data.project) {
    const parts = data.project.split(/[\\/]/).filter(Boolean);
    $("project-name").textContent = parts[parts.length - 1] || data.project;
  } else {
    $("project-row").hidden = true;
  }
  const layer = original && original.source === "project" && data.project ? "project" : "user";
  document.querySelector(`input[name=layer][value=${layer}]`).checked = true;
  dialectChanged();
}

function collect() {
  const name = $("name").value.trim();
  if (!name) throw new Error("Give the connection a name.");
  if (taken.has(name)) throw new Error(`A connection named "${name}" exists already.`);
  const dialect = $("dialect").value;
  const c = { name, dialect };
  let options = {};
  const raw = $("options").value.trim();
  if (raw) {
    try {
      options = JSON.parse(raw);
    } catch {
      throw new Error('Options must be a JSON object, e.g. {"sslmode": "require"}.');
    }
    if (!options || typeof options !== "object" || Array.isArray(options)) {
      throw new Error("Options must be a JSON object.");
    }
  }
  if (dialect === "sqlite") {
    c.path = $("path").value.trim();
    if (!c.path) throw new Error("Choose the database file.");
    if ($("create").checked) options.create = true;
  } else {
    for (const k of ["host", "database", "user"]) {
      const v = $(k).value.trim();
      if (v) c[k] = v;
    }
    const port = $("port").value.trim();
    if (port) {
      const n = Number(port);
      if (!Number.isInteger(n) || n < 1 || n > 65535) throw new Error("The port is a number from 1 to 65535.");
      c.port = n;
    }
  }
  if ($("read_only").checked) c.read_only = true;
  if (!$("confirm_risky").checked) c.confirm_risky = false;
  if (Object.keys(options).length) c.options = options;
  return c;
}

function layer() {
  const checked = document.querySelector("input[name=layer]:checked");
  return checked ? checked.value : "user";
}

$("dialect").addEventListener("change", dialectChanged);

$("test").addEventListener("click", () => {
  let c;
  try {
    c = collect();
  } catch (e) {
    show(e.message, "error");
    return;
  }
  show("Connecting…");
  $("test").disabled = true;
  u3k.post({ kind: "test", connection: c, password: $("password").value, layer: layer() });
});

u3k.onMessage((msg) => {
  if (msg && msg.kind === "test_result") {
    $("test").disabled = false;
    show(msg.message, msg.ok ? "success" : "error");
  }
});

$("cancel").addEventListener("click", () => u3k.close(null));

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  let c;
  try {
    c = collect();
  } catch (err) {
    show(err.message, "error");
    return;
  }
  u3k.close({
    connection: c,
    password: c.dialect === "sqlite" ? "" : $("password").value,
    layer: layer(),
    forget_password: $("forget").checked,
  });
});

fill();
$("name").focus();
