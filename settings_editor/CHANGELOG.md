# Changelog — Settings Editor (`settings_editor`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `settings_editor/vX.Y.Z`.

## [Unreleased]

## [0.1.0] - 2026-12-04

The first version. Needs Untitled 3000 0.8.0 (plugin API 1.6: the settings schema and
`settings.write_any`).

### Added

- **Preferences: Open Settings Editor** (`settings_editor.open`, also in the Preferences menu):
  the Settings pane, a collapsible tree that mirrors the settings JSON — namespaces, settings,
  and the keys and items inside object and list values — with the description of each
  element, generated from the editor's own settings schema.
- Inline editing: checkboxes, number and text inputs (Enter or leaving the field saves, Esc
  cancels); in objects and lists edit a value, add a key or item, remove one, or edit a node
  as JSON. Values are checked against the setting's type; a refusal is shown next to the
  field and what you typed stays.
- **User and Project values side by side.** Every setting shows the value that applies and
  two editable rows, User and Project (the latter only with a folder open): the one in effect
  is marked, a slot that is not set shows the inherited value dimmed, Reset removes a slot's
  value (with an undo line), nested keys of an object edit the value of their slot. In an
  untrusted folder the Project row of a machine-scoped setting is disabled with the reason.
  A **Show** list narrows the tree to settings set in User, in Project or in either.
- Search (key, description, value; matches highlighted, ancestors opened),
  *descriptions* switch, expand / collapse all; the expanded nodes are remembered.
  Keyboard: arrows, Enter / F2, Delete, Ctrl+F, Esc.
- On an editor older than 0.8.0 the command only says that a newer editor is needed.

[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/settings_editor/v0.1.0
