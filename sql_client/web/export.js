// The CSV export dialog: u3k.data = {path, scope}; ends with {path, scope} or null. A
// relative path is taken from the project folder.

const $ = (id) => document.getElementById(id);
const data = u3k.data || {};

$("path").value = data.path || "";
const initial = document.querySelector(`input[name=scope][value=${data.scope === "page" ? "page" : "all"}]`);
if (initial) initial.checked = true;

$("cancel").addEventListener("click", () => u3k.close(null));
$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  const path = $("path").value.trim();
  if (!path) {
    $("status").textContent = "Enter a file name.";
    $("status").className = "error";
    return;
  }
  const checked = document.querySelector("input[name=scope]:checked");
  u3k.close({ path, scope: checked ? checked.value : "all" });
});

const input = $("path");
input.focus();
const dot = input.value.lastIndexOf(".");
const slash = Math.max(input.value.lastIndexOf("/"), input.value.lastIndexOf("\\"));
input.setSelectionRange(slash + 1, dot > slash ? dot : input.value.length);
