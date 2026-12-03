// C64: Renumber BASIC — asks for the first line number and the step; the plugin checks them
// again and renumbers.
const $ = (id) => document.getElementById(id);
const data = u3k.data && typeof u3k.data === "object" ? u3k.data : {};
const start = $("start");
const step = $("step");
const error = $("error");
start.value = String(Number.isInteger(data.start) ? data.start : 10);
step.value = String(Number.isInteger(data.step) ? data.step : 10);
start.focus();
start.select();

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  const a = Number(start.value);
  const b = Number(step.value);
  if (!Number.isInteger(a) || a < 0 || a > 63999) {
    error.textContent = "The first line is 0-63999.";
    return;
  }
  if (!Number.isInteger(b) || b < 1 || b > 1000) {
    error.textContent = "The step is 1-1000.";
    return;
  }
  u3k.close({ start: a, step: b });
});
$("cancel").addEventListener("click", () => u3k.close(null));
