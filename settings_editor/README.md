# Settings Editor (`settings_editor`)

A graphical editor for the settings of [Untitled 3000](https://github.com/mstaniszczak/untitled3000):
a **tree that mirrors the settings JSON**, with the description of every element, as an
alternative to editing `settings.jsonc` by hand. Comments in your file are kept — the editor's
own writer changes only the value you edit.

The tree is **generated from the editor's settings schema** (`ctx.settings.schema()`): every
setting the editor and its plugins declare is there with its type, default and description,
and nothing is listed by hand in the plugin.

## Requirements

- **Untitled 3000 0.8.0 or newer** (plugin API 1.6: the settings schema and settings writes
  for any key). On an older editor the command only tells you so.
- The plugin asks for the permission **`settings.write_any`**: the editor lets a plugin write
  only its own settings, and this one has to write any setting you change in the tree. It
  writes only what you edit, only into the user settings or the open project's
  `.untitled/project.json`, and never reads or sends settings anywhere (no network; the
  plugin log holds no setting values).

## Install

**Plugins: Install from URL…** with `https://github.com/mstaniszczak/untitled3000-plugins#settings_editor`
(when a release exists), or put the folder into the editor's plugins folder.

## Using it

1. Run **Preferences: Open Settings Editor** from the command palette (Ctrl+Shift+P), or
   choose **Preferences → Settings Editor**. The **Settings** pane opens on the right; show or
   hide it later like any pane (View menu, or *Plugins: Toggle Pane…*).
2. Every setting shows the value that **applies** on its own row (with where it comes from)
   and two editable rows under it: **User** (your `settings.jsonc`) and **Project** (the open
   folder's `.untitled/project.json`; the row is there only while a folder is open). The row
   that is **in effect** is marked and its name is highlighted (the project value wins over the
   user's, the user's over the default). A slot that is not set says *not set* and shows, dimmed,
   the value it inherits (the user's for the project, else the default); edit it to set it.
   If the folder is not trusted, the Project row of a **machine**-scoped setting (programs,
   interpreters, language servers …) cannot be edited and says why; a value already there is
   marked *ignored*, and Reset still works.
3. Browse the tree: top-level nodes are the namespaces (`editor`, `files`, `lsp`, … and one per
   plugin); a dimmed heading inside a namespace is the settings' section. Click an arrow or
   press Right / Left to expand and collapse. A value that is an object or a list opens into
   its keys and items, down to the plain values. Collapsed nodes show a count, `{5}` or `[2]`.
4. Read the **description** under each element; switch it off with the *descriptions* box.
5. Edit a plain value of a User or Project row in place: tick a checkbox, or change a number or text and press
   **Enter** (or click away) to save, **Esc** to cancel. A number must fit the setting's type
   (an integer setting refuses a fraction); if the editor refuses the write, the reason shows
   under the row and what you typed stays.
6. A slot whose file sets the value is marked with a dot and has **Reset** (↺): it removes the
   value from that file so the next layer applies (the user's value for the project, then the
   default). Nested keys of an object or list edit the value of the slot they are under.
7. Inside an object or a list use **+** to add a key or an item (the value is JSON: `"text"`,
   `5`, `true`, `{}`), **×** to remove one, **{…}** to edit a node as JSON (Ctrl+Enter applies;
   it must stay the same JSON type as the setting). Every such edit writes the whole setting.
8. **Reset**, **×** and the **Delete** key show an **Undo** line for a few seconds; it puts
   back the value in the same slot.
9. Search: **Ctrl+F** focuses the search box; it filters by key, description, section and
   value, highlights the matches and opens the nodes that contain them. **Esc** clears it and
   brings back the nodes you had open. the **Show** list narrows the tree to the settings set in User, in Project or in either;
   *Expand all* / *Collapse all* do what they say.
10. Keyboard in the tree: Up / Down move between rows, Right / Left expand / collapse (Left on
    a closed node goes to its parent), Enter or F2 edit (on a setting: go to its User row), Space toggles a checkbox, Delete
    resets a User / Project row or removes a key / item, Tab goes through the controls.

A change made elsewhere (the file in a tab, another window) appears in the tree; a field you
are typing in is not overwritten.

## Notes

- If the editor refuses a write (a wrong type, an untrusted folder, a setting the plugin may not
  write) its message is shown as it is. If the permission was not granted the pane says so.
- Descriptions come from the editor (the same text as its settings reference). Nested
  elements have a description only inside the named-entry maps `lsp.servers` and
  `terminal.profiles` (the editor provides them there); an element inside a list has none.
- The page makes no network requests; every text from the schema or your settings is shown as
  plain text.
