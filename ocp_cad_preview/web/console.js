// The Console pane: Python in the namespace of the last run (the backend's `console`:
// code.InteractiveConsole semantics, so a block continues while `more`). Up / Down browse the
// history (kept in the pane's state), Tab completes (the backend's `complete`).
// show_object() from here refreshes the preview.
// From the plugin: context {title, ready}, output {source, output, more, error},
// echo {source}, completions {id, items}.
// To the plugin: hello, exec {source}, complete {id, source, cursor}.

import { bridge, el, fill } from "./dom.js";

const bar = document.getElementById("bar");
const main = document.getElementById("main");
const saved = bridge.state && typeof bridge.state === "object" ? bridge.state : {};
let history = Array.isArray(saved.history) ? saved.history.slice(-200) : [];
let browse = history.length;
let more = false;
let context = { title: "", ready: false };
let completeId = 0;

const log = el("div", { class: "mono", style: { padding: "4px 6px", whiteSpace: "pre-wrap" } });
const prompt = el("span", { class: "mono muted" }, ">>> ");
const input = el("input", {
  type: "text",
  class: "mono",
  spellcheck: false,
  autocomplete: "off",
  style: { flex: "1 1 auto", border: "none", background: "transparent", outline: "none" },
});
const line = el("div", { style: { display: "flex", alignItems: "center", padding: "2px 6px" } },
  prompt, input);
const hint = el("div", { class: "mono muted", style: { padding: "0 6px 4px" } });

function write(text, cls) {
  if (!text) return;
  log.append(el("div", cls ? { class: cls } : {}, text));
  main.scrollTop = main.scrollHeight;
}

function toolbar() {
  fill(
    bar,
    el("span", { class: "title" }, context.title ? `Console — ${context.title}` : "Console"),
    el("span", { class: "muted" }, context.ready ? "namespace of the last run" : "run the script first"),
    el("button", { onclick: () => log.replaceChildren(), title: "Clear the output" }, "Clear"),
  );
}

function submit() {
  const source = input.value;
  write(`${more ? "... " : ">>> "}${source}`, "muted");
  if (source.trim() && history.at(-1) !== source) {
    history.push(source);
    history = history.slice(-200);
    bridge.setState({ history });
  }
  browse = history.length;
  input.value = "";
  hint.textContent = "";
  bridge.post({ kind: "exec", source });
}

input.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    submit();
  } else if (e.key === "ArrowUp" && history.length) {
    e.preventDefault();
    browse = Math.max(0, browse - 1);
    input.value = history[browse] ?? "";
  } else if (e.key === "ArrowDown") {
    e.preventDefault();
    browse = Math.min(history.length, browse + 1);
    input.value = history[browse] ?? "";
  } else if (e.key === "Tab") {
    e.preventDefault();
    completeId += 1;
    bridge.post({
      kind: "complete",
      id: completeId,
      source: input.value,
      cursor: input.selectionStart ?? input.value.length,
    });
  }
});

function complete(items) {
  if (!items.length) {
    hint.textContent = "(no completions)";
    return;
  }
  const cursor = input.selectionStart ?? input.value.length;
  const head = input.value.slice(0, cursor);
  const word = /[\w.]*$/.exec(head)[0];
  const tails = items.map((i) => (i.startsWith(word) ? i : word.replace(/[^.]*$/, "") + i));
  let common = tails[0];
  for (const t of tails) {
    while (!t.startsWith(common)) common = common.slice(0, -1);
  }
  if (common.length > word.length) {
    input.value = head.slice(0, head.length - word.length) + common + input.value.slice(cursor);
    const at = cursor - word.length + common.length;
    input.setSelectionRange(at, at);
  }
  hint.textContent = items.length > 1 ? items.slice(0, 40).join("  ") : "";
}

bridge.onMessage((msg) => {
  switch (msg?.kind) {
    case "context":
      context = msg;
      toolbar();
      break;
    case "echo":
      write(`>>> ${msg.source}`, "muted");
      break;
    case "output":
      more = !!msg.more;
      prompt.textContent = more ? "... " : ">>> ";
      write(msg.output, msg.error ? "err" : "");
      break;
    case "completions":
      if (msg.id === completeId) complete(msg.items || []);
      break;
    default:
      break;
  }
});
toolbar();
fill(main, log, line, hint);
main.addEventListener("click", (e) => {
  if (e.target === main || e.target === log) input.focus();
});
bridge.post({ kind: "hello" });
