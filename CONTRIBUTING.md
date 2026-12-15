# Contributing

## Issues and pull requests

Report bugs, ask questions and propose changes on
[GitHub](https://github.com/BiBzz/saleor-app-stancer): [issues](https://github.com/BiBzz/saleor-app-stancer/issues) and pull requests against `development`
are welcome there, and your commits do not need to be signed.

The code is reviewed and merged on
[GitLab](https://gitlab.com/businessagile/saleor-app-stancer), which mirrors itself to
GitHub. A pull request is picked up into a GitLab merge request that links
back to it, keeps you as the author of your commits, and runs the full CI.
Once merged, the mirror brings the commits to GitHub, which marks the pull
request as merged; if they had to be rebased, the pull request is closed with
a link to the commit. Do not expect the GitHub merge button to work: only the
mirror writes to `development`.

## Security

Do not open a public issue for a vulnerability: write to
contact@businessagile.eu instead.

## Setting up

The project is managed with [uv](https://docs.astral.sh/uv/):

```bash
uv sync --all-extras
```

## The checks

These are the gates CI runs on every merge request on GitLab, and GitHub
Actions on every pull request:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
```
