"""SQL column types: the only module where a stdlib datetime appears."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Dialect, TypeDecorator
from whenever import Instant, PlainDateTime


class InstantType(TypeDecorator[Instant]):
    """An Instant stored as a UTC timestamp."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Instant | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.to_stdlib()

    def process_result_value(self, value: Any, dialect: Dialect) -> Instant | None:
        if value is None:
            return None
        # SQLite keeps no offset: the naive value read back is the UTC one written.
        return Instant(value) if value.tzinfo else PlainDateTime(value).assume_utc()
