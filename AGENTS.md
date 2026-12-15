# Agent guide

Python conventions for this repository. They are Business Agile standing
rules, repeated here so the repository stands on its own. Read this before
writing code; every item below has already been raised in review at least
once.

## Libraries

- **`httpx2`, never `httpx`.** httpx has had no stable release since
  December 2024; httpx2 is its successor, maintained by Pydantic, with the
  same API. httpx may remain as a third party's transitive dependency, never
  as an import of ours. `httpx-retries` does not work with an httpx2 client:
  use `stamina` if retries are needed.
- **`whenever` for every date and time computation.** `Instant` for an
  absolute moment, `ZonedDateTime` for a moment seen in a named zone,
  `Date` / `TimeDelta` for civil dates and durations. The standard library
  `datetime` appears only at a boundary, an ORM column or a pydantic schema,
  always timezone aware and in UTC, converted explicitly with `.to_stdlib()`.
- **pytest only.** No `unittest`, no `unittest.mock`. Replace an attribute
  with `monkeypatch`, and write small explicit fakes that record their calls
  rather than mocks that accept anything.

## Style

- **Import the names used, not the module.** `from httpx2 import
  AsyncClient`, never `import httpx2` followed by `httpx2.AsyncClient`.
  Alias on a clash, `from httpx2 import Response as HTTPXResponse`. Standard
  library namespace modules (`asyncio`, `json`, `logging`, `re`) are the
  exception.
- **Named HTTP status codes.** `from fastapi import status`, then
  `status.HTTP_404_NOT_FOUND`, never `404`, neither in the code nor in the
  tests. `http.HTTPStatus` is only for a library without FastAPI.
- **Comments are a failure of clear code.** At most one line, in English,
  and only for something the code cannot say itself, such as a verified
  trap. Design rationale belongs in `docs/architecture.md` and in commit
  messages.

## HTTP surface

No route path ends with a slash, the root aside: a collection is `@router.get("")`
inside a prefixed router. The application is built with `redirect_slashes=False`,
so a client calls exactly the declared path and the wrong form answers 404 rather
than being redirected. A test walks `app.routes` and fails on any path that ends
with a slash.

## Command lines

Typer, never argparse, and never a hand rolled `sys.argv` reader, even in a short
script: `Annotated[..., Option()]` for the arguments, `echo` for the output,
`Exit(code=1)` for a failure.

## Configuration

A configuration value lives in the `pydantic-settings` object, never in a module
constant: service URLs, retry policies, delays, thresholds, model names. What
stays a module constant is what describes the code rather than the deployment,
such as enum members and regular expressions. Enum members are written in capitals
and the database stores the value, never the name.

## Dependencies

A new dependency is pinned with `==` on a version published at least two
weeks ago, transitive dependencies included. Check the upload dates on PyPI
and pull a too recent transitive back down with `uv lock -P name==version`.

## Checks

`uv run ruff check . && uv run ruff format --check . && uv run mypy --strict
src tests && uv run pytest` must be green before a merge request is ready.
