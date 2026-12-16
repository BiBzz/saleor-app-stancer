"""Validate the manifest's subscription documents, and the reconciliation mutation, against a Saleor schema.

Usage: uv run python scripts/validate_subscriptions.py --tag 3.23.45
"""

from __future__ import annotations

import urllib.request
from typing import Annotated

from graphql import build_schema, parse, validate
from typer import Exit, Option, Typer, echo

from saleor_app_stancer.manifest import WEBHOOKS
from saleor_app_stancer.reconcile import REPORT_EVENT

SCHEMA_URL = "https://raw.githubusercontent.com/saleor/saleor/{tag}/saleor/graphql/schema.graphql"

cli = Typer(add_completion=False, help=__doc__)


@cli.command()
def main(
    tag: Annotated[str, Option(help="The Saleor release whose schema to validate against.")] = "3.23.45",
) -> None:
    with urllib.request.urlopen(SCHEMA_URL.format(tag=tag)) as response:
        schema = build_schema(response.read().decode())

    documents = {webhook["identifier"]: webhook["query"] for webhook in WEBHOOKS}
    documents["transaction-event-report"] = REPORT_EVENT
    failures = 0
    for name, document in documents.items():
        errors = validate(schema, parse(document))
        if errors:
            failures += 1
            echo(f"{name}: invalid")
            for error in errors:
                echo(f"  {error.message}")
        else:
            echo(f"{name}: valid")

    echo(f"{len(documents) - failures} of {len(documents)} documents valid against Saleor {tag}")
    if failures:
        raise Exit(code=1)


if __name__ == "__main__":
    cli()
