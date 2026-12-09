# Symfony Map (`symfony_map`)

A map of a **Symfony** project inside [Untitled 3000](https://github.com/mstaniszczak/untitled3000):
go to definition, hover and completion for route names and template names in PHP and Twig, a
pane with every route, the uses of a template, the project's console commands, a diagram of
its Doctrine entities.

Needs **Untitled 3000 0.8.2** (the PHP and Twig syntaxes; plugin API 1.4: tree views,
completion providers, trusted folders).

## Install

**Plugins: Install from URL…** with

```
https://github.com/mstaniszczak/untitled3000-plugins#symfony_map
```

The plugin installs nothing and has no settings you must touch. It is active in a project
that has a `bin/console`, a `symfony.lock` or `symfony/framework-bundle` in its
`composer.json`; other PHP projects are left alone.

## How it reads the project

**From the source** — always, and nothing of the project runs:

* routes: `#[Route]` attributes on controllers (the class's prefix and name prefix, the
  default names Symfony gives routes without one) and the plain entries of
  `config/routes.yaml` and `config/routes/*.yaml` (`path` + `controller`);
* templates: the `*.twig` files below `templates/`;
* console commands: `#[AsCommand]`;
* Doctrine entities: `#[ORM\Entity]` classes with their `#[ORM\Column]` and association
  attributes.

Only the folders of `composer.json`'s `autoload` (`src/`) are read — never `vendor/` or
`var/`. This reading is light, not a PHP parser: routes built in PHP code, imported with a
prefix, or coming from a bundle are not seen.

**From `bin/console`** — in a **trusted** folder (*Project: Trust This Folder*) with
`symfony_map.live` on, routes come from `php bin/console debug:router --format=json` and
commands from `list --format=json`: complete, including bundles, prefixes and YAML / XML /
PHP route files. Running the console runs the project's code, which is why an untrusted
folder is only read from the source. When the console cannot be run (no PHP, a kernel that
does not boot) the status bar says why, once, and the source is used.

PHP in a container, or the Symfony CLI's PHP: set `symfony_map.php` in your **user** settings
(it is a machine setting — a project cannot choose the program that runs):

```jsonc
"symfony_map": {
  "php": ["docker", "compose", "exec", "-T", "php", "php"]
  // or ["symfony", "php"]
}
```

What was read is kept until a PHP, Twig or YAML file of the project is saved, a
`symfony_map` setting or the folder's trust changes, or you run **Symfony: Refresh**.

## What you get

### Route names and template names (PHP and Twig)

In `path('blog_show')`, `url(…)`, `$this->generateUrl(…)`, `$this->redirectToRoute(…)` and
`$router->generate(…)` the first string is a **route name**; any quoted string that ends in
`.twig` is a **template name** (`render('blog/show.html.twig')`, `{% extends %}`,
`{% include %}`, `{{ include() }}`, `#[Template]`).

* **Go to definition** (F12): a route name opens its controller action, a template name the
  template file.
* **Hover**: the route's methods, path and controller, or the template's file — and
  *not found* when there is none (a typo).
* **Completion**: inside the quotes of a route call the route names (with their path),
  after `render(` / `extends` / `include` … the template names.

Twig's own language features (blocks, filters, variables) come from the `twiggy` language
server, PHP's from `intelephense` — see the editor's *PHP and web projects* guide; this
plugin adds what needs to know Symfony.

### Commands

| Command | Does |
|---|---|
| **Symfony: Go to Route** | pick a route by name or path, open its action |
| **Symfony: Toggle Routes Pane** | the *Symfony Routes* pane: every route with methods and path; type to filter, Enter or a double click opens the action |
| **Symfony: Uses of This Template** | where the tab's template (or the template name at the caret) is rendered by a controller, or extended / included by another template |
| **Symfony: Show Entity Diagram** | the Doctrine entities as an ER diagram (Mermaid) in a Markdown tab with its preview: columns, primary keys, associations — each association once, from its owning side. No database is contacted |
| **Symfony: Run Console Command** | pick a console command, run `php bin/console <command> --no-interaction` in the project folder, show its output in a new tab. Trusted folders only; commands that need arguments or ask questions are better run in the terminal |
| **Symfony: Refresh** | read the project again |

None has a key binding; add your own in the key bindings file, e.g.
`{"keys": ["ctrl+alt+r"], "command": "symfony.go_to_route"}`.

## Settings

| Setting | Default | |
|---|---|---|
| `live` | `true` | ask `bin/console` in a trusted folder (off: the source only) |
| `php` | `"php"` | the PHP that runs `bin/console`: a command, a path, or a list (machine setting) |
| `console` | `"bin/console"` | the console script, relative to the project folder (machine setting) |
| `timeout` | `30` | seconds a `bin/console` call that reads the project may take |
| `command_timeout` | `120` | seconds a command started with *Run Console Command* may run |

Write them as `"symfony_map": {"live": false}` in `settings.jsonc`, or per project in
`.untitled/project.json` (`"settings"`).

## Limits

* Routes in annotations (`@Route` docblocks), in XML or built in PHP are only seen by the
  live reading.
* Templates of bundles (`@Bundle/…`) and Twig namespaces are not resolved; overriding ones
  in `templates/bundles/` are plain files and are.
* The entity diagram reads attributes only — not XML / YAML mappings, not embeddables'
  columns inside their owner.
* Services are not listed (go to definition of a class is the PHP language server's job).
* The live reading has been tested against a stand-in console that answers in Symfony's
  JSON format, not yet against a full Symfony installation.
