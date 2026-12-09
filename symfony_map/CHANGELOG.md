# Changelog — Symfony Map (`symfony_map`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `symfony_map/vX.Y.Z`.

## [Unreleased]

The first version. Needs Untitled 3000 0.8.2 (the PHP and Twig syntaxes; plugin API 1.4).

### Added

- **Route names and template names** in PHP and Twig files: go to definition (the controller
  action, the template file), hover (methods, path and controller; *not found* for a typo)
  and completion inside `path()`, `url()`, `generateUrl()`, `redirectToRoute()`,
  `render()`, `{% extends %}`, `{% include %}` …
- The **Symfony Routes** pane (a native tree with a filter) and *Symfony: Go to Route…*.
- *Symfony: Uses of This Template*: the controllers that render a template and the
  templates that extend or include it.
- *Symfony: Show Entity Diagram*: the Doctrine entities (`#[ORM\Entity]`, columns,
  associations) as a Mermaid ER diagram in a Markdown tab, read from the source.
- *Symfony: Run Console Command…*: a console command's output in a new tab.
- A **static** reading of the source (`#[Route]`, `config/routes*.yaml`, `#[AsCommand]`,
  `templates/`) that runs nothing, and a **live** one that asks the project's
  `bin/console` (`debug:router`, `list`) — only in a trusted folder; `symfony_map.php` and
  `symfony_map.console` are machine settings, so a folder cannot choose what is run.
