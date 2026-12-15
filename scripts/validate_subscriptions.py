"""Validate the manifest's subscription documents against a Saleor schema.

Usage: uv run python scripts/validate_subscriptions.py [3.23.45]
"""

from __future__ import annotations

import sys
import urllib.request

from graphql import build_schema, parse, validate

from saleor_app_stancer.manifest import WEBHOOKS

SCHEMA_URL = "https://raw.githubusercontent.com/saleor/saleor/{tag}/saleor/graphql/schema.graphql"
DEFAULT_TAG = "3.23.45"


def main(tag: str) -> int:
    with urllib.request.urlopen(SCHEMA_URL.format(tag=tag)) as response:
        sdl = response.read().decode()
    schema = build_schema(sdl, assume_valid_sdl=True)

    failures = 0
    for webhook in WEBHOOKS:
        errors = validate(schema, parse(webhook["query"]))
        print(f"{'OK  ' if not errors else 'FAIL'} {webhook['identifier']}")
        for error in errors:
            failures += 1
            print(f"      {error.message}")
    print(f"\nSaleor {tag}: {len(WEBHOOKS) - failures} of {len(WEBHOOKS)} documents valid")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TAG))
