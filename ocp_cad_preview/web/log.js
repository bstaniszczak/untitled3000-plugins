// The Log pane: the script's output and log lines (print, log(), warnings, errors) and the
// plugin's own (runs, exports); the Problems tab lists the last run's error with its frames
// (a click opens the file at the line).
// From the plugin: log {title, reset, lines: [{time, level, message}]}, problems {problems}.
// To the plugin: hello, clear, open {file, line}.

import { bridge, el, fill } from "./dom.js";

const bar = document.getElementById("bar");
const main = document.getElementById("main");
const LEVELS = ["info", "warning", "error", "stdout", "stderr"];
const LIMIT = 2000;
let lines = [];
let problems = [];
let title = "";
let tab = "log";
let shown = new Set(LEVELS);

const pad = (n) => String(n).padStart(2, "0");
function time(t) {
  const d = new Date(typeof t === "number" ? t * 1000 : Date.now());
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function levelClass(level) {
  return level === "error" || level === "stderr" ? "err" : level === "warning" ? "warn" : "";
}

function toolbar() {
  const tabs = el(
    "span",
    { class: "tabs" },
    el("button", { class: tab === "log" ? "on" : "", onclick: () => setTab("log") }, "Log"),
    el("button", { class: tab === "problems" ? "on" : "", onclick: () => setTab("problems") },
      `Problems${problems.length ? ` (${problems.length ? 1 : 0})` : ""}`),
  );
  const levels = LEVELS.map((lv) =>
    el("label", { class: "muted", style: { whiteSpace: "nowrap" } },
      el("input", {
        type: "checkbox",
        checked: shown.has(lv),
        onchange: (e) => {
          if (e.target.checked) shown.add(lv);
          else shown.delete(lv);
          body();
        },
      }),
      lv),
  );
  fill(
    bar,
    el("span", { class: "title" }, title || "CAD Log"),
    tabs,
    tab === "log" && levels,
    tab === "log" && el("button", { onclick: () => bridge.post({ kind: "clear" }) }, "Clear"),
  );
}

function setTab(name) {
  tab = name;
  render();
}

function body() {
  if (tab === "problems") {
    if (!problems.length) {
      fill(main, el("div", { class: "empty" }, "No problems in the last run."));
      return;
    }
    fill(
      main,
      problems.map((p, i) =>
        el(
          "div",
          { class: "row", style: { whiteSpace: "normal" } },
          el("span", { class: i === 0 ? "err" : "muted" }, p.message || ""),
          p.file &&
            el("a", {
              class: "link mono",
              title: p.text || "",
              onclick: () => bridge.post({ kind: "open", file: p.file, line: p.line }),
            }, `${p.file.split(/[\\/]/).at(-1)}:${p.line ?? ""}`),
          p.text && el("span", { class: "mono muted" }, p.text),
        ),
      ),
    );
    return;
  }
  const visible = lines.filter((l) => shown.has(l.level));
  if (!visible.length) {
    fill(main, el("div", { class: "empty" }, "Nothing logged yet."));
    return;
  }
  fill(
    main,
    el("div", { class: "mono", style: { padding: "2px 6px" } },
      visible.map((l) =>
        el("div", { class: levelClass(l.level), style: { whiteSpace: "pre-wrap" } },
          el("span", { class: "muted" }, `${time(l.time)} `), l.message))),
  );
  main.scrollTop = main.scrollHeight;
}

function render() {
  toolbar();
  body();
}

bridge.onMessage((msg) => {
  if (msg?.kind === "log") {
    if (msg.reset) lines = [];
    if (typeof msg.title === "string") title = msg.title ? `Log — ${msg.title}` : "";
    lines = lines.concat(msg.lines || []).slice(-LIMIT);
    render();
  } else if (msg?.kind === "problems") {
    const had = problems.length;
    problems = msg.problems || [];
    if (problems.length && !had && tab === "log") tab = "problems";
    render();
  }
});
render();
bridge.post({ kind: "hello" });
