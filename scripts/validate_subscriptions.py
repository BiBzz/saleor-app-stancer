"""Validate the manifest's subscription documents against a Saleor schema.

Usage: uv run python scripts/validate_subscriptions.py --tag 3.23.45
"""

from __future__ import annotations

import urllib.request
from typing import Annotated

from graphql import build_schema, parse, validate
from typer import Exit, Option, Typer, echo

from saleor_app_stancer.manifest import WEBHOOKS

SCHEMA_URL = "https://raw.githubusercontent.com/saleor/saleor/{tag}/saleor/graphql/schema.graphql"

cli = Typer(add_completion=False, help=__doc__)


@cli.command()
def main(
    tag: Annotated[str, Option(help="The Saleor release whose schema to validate against.")] = "3.23.45",
) -> None:
    with urllib.request.urlopen(SCHEMA_URL.format(tag=tag)) as response:
        schema = build_schema(response.read().decode())

    failures = 0
    for webhook in WEBHOOKS:
        errors = validate(schema, parse(webhook["query"]))
        if errors:
            failures += 1
            echo(f"{webhook['identifier']}: invalid")
            for error in errors:
                echo(f"  {error.message}")
        else:
            echo(f"{webhook['identifier']}: valid")

    echo(f"{len(WEBHOOKS) - failures} of {len(WEBHOOKS)} documents valid against Saleor {tag}")
    if failures:
        raise Exit(code=1)


if __name__ == "__main__":
    cli()
