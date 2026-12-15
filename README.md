# Djanki

Djanki is a MediaWiki rewrite in Django. It keeps MediaWiki semantics at the edges
while using a cleaner internal model: one immutable revision per edit, named content
slots, titles and categories as rebuildable projections, structured protection and
blocks, and a versioned REST API.

## Status

The project is feature-complete for its documented scope:

- unified `Revision` + `Content` + `RevisionSlot` model, global revid and readable slug
- page create/edit/move/delete/restore/protect/suppress services
- title, category, file-usage, template and link-graph projections with rebuild commands
- structured page protection with change log, block/unblock history and IP/range blocks
- DRF API at `/api/v1/`, OpenAPI at `/api/schema/`, and a MediaWiki `api.php` adapter
- server-rendered web UI, including the `/special/` listing and maintenance suite
- file upload/download, watchlists, operation log, template transclusion and search
- Rust parse/render/markdown/search services behind versioned contracts
- SQLite tests plus a PostgreSQL CI job; mypy, ruff, black and coverage in CI

Deferred future goals (Scribunto/Lua, full MediaWiki parity, file categories and
similar) are listed in [docs/todo.md](docs/todo.md). Global/central special pages are
not a current goal.

## Quick start

```bash
uv sync --extra dev
uv run python manage.py compilemessages
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

Then open `/` for the wiki, `/api/docs/` for the API, or `/admin/`.
`compilemessages` builds the Chinese interface catalogues; without it the
chrome falls back to English source strings (needs GNU gettext's `msgfmt`).

If your package mirror uses a private certificate, use `uv sync --extra dev --system-certs`.

## Documentation

- [All documentation](docs/index.md)
- [Project architecture](docs/arch/project.md)
- [Architecture decisions](docs/arch/decisions/index.md)
- [App documentation](docs/apps/index.md)
- [Development guide](docs/development/index.md)
- [Known tasks and history](docs/todo.md)

Documentation is mandatory in this repository: every code change must update the
matching file under `docs/` and add docstrings to public functions.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
