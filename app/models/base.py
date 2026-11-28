"""The declarative base, shared column types, and naming conventions of the database models."""

from datetime import UTC
from datetime import datetime
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final
from typing import override

from sqlalchemy import DateTime
from sqlalchemy import Dialect
from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import MappedAsDataclass
from sqlalchemy.types import TypeDecorator

from app.errors import NaiveDatetime

type JsonValue = str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]

# Fixed constraint names, so that later migrations can refer to them. SQLite
# needs this when a migration recreates a table to change a constraint.
_NAMING_CONVENTION: Final = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def enum_values(enum_type: type[StrEnum]) -> list[str]:
    """Store the values of an enum, not the names of its members."""
    return [member.value for member in enum_type]


class Base(MappedAsDataclass, DeclarativeBase, kw_only=True):
    """Base class of all tables. Models are dataclasses, so their constructors are type-checked."""

    metadata = MetaData(naming_convention=_NAMING_CONVENTION)


@final
class UtcDateTime(TypeDecorator[datetime]):
    """A point in time, stored as UTC without an offset and read back as an aware UTC datetime.

    Naive datetimes are rejected, so that a local time can never be stored by
    mistake.
    """

    impl = DateTime(timezone=False)
    cache_ok = True

    @override
    def process_bind_param(self, value: Optional[datetime], dialect: Dialect) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise NaiveDatetime("only timezone-aware datetimes can be stored")
        return value.astimezone(UTC).replace(tzinfo=None)

    @override
    def process_result_value(self, value: Optional[datetime], dialect: Dialect) -> Optional[datetime]:
        return None if value is None else value.replace(tzinfo=UTC)
