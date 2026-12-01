// The save dialog of CAD: Export… and CAD: Save Screenshot… (API 1.2 has no native save
// dialog). u3k.data: {mode: "export" | "screenshot", path, formats: [{id, label, suffix}],
// format, names}. Closes with {path, format, options} or null.

import { bridge, el } from "./dom.js";

const data = bridge.data || {};
const $ = (id) => document.getElementById(id);
const path = $("path");
const format = $("format");

path.value = data.path || "";

function suffixOf(id) {
  return (data.formats || []).find((f) => f.id === id)?.suffix || "";
}

if (data.mode === "export") {
  $("what").textContent = (data.names || []).length
    ? `Export ${(data.names || []).join(", ")}`
    : "Export the shown objects";
  $("format-row").hidden = false;
  for (const f of data.formats || []) format.append(el("option", { value: f.id }, f.label));
  format.value = data.format || "step";
  $("options").hidden = format.value !== "stl";
  format.addEventListener("change", () => {
    $("options").hidden = format.value !== "stl";
    // follow the format with the file's suffix
    const suffix = suffixOf(format.value);
    const m = /\.[A-Za-z0-9]+$/.exec(path.value);
    const known = (data.formats || []).some((f) => m && f.suffix === m[0].toLowerCase());
    if (suffix && (!m || known)) path.value = (m ? path.value.slice(0, m.index) : path.value) + suffix;
  });
  $("ok").textContent = "Export";
} else {
  $("what").textContent = "Save a PNG of the 3D preview";
}

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (!path.value.trim()) return;
  bridge.close({
    path: path.value.trim(),
    format: data.mode === "export" ? format.value : "png",
    options: data.mode === "export" && format.value === "stl" ? { binary: $("binary").checked } : {},
  });
});
$("cancel").addEventListener("click", () => bridge.close(null));
path.focus();
path.select();
