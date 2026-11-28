"""Exception types for errors in our own domain.

Pydantic validators wrap any exception into a `ValidationError`, so these
derive from `ValueError` to keep that behaviour.
"""

from typing import final


class DomainError(ValueError):
    """An error in our own domain."""


@final
class ConfigurationError(DomainError):
    """The environment configuration is missing a value or holds an invalid one."""


class DatabaseError(DomainError):
    """The database is not in the state the application needs."""


@final
class DatabaseNotMigrated(DatabaseError):
    """The database schema is not at the newest migration."""


@final
class InvalidBeginMode(DatabaseError):
    """A connection was given a transaction begin mode that SQLite does not know."""


@final
class ForeignKeyViolation(DatabaseError):
    """A migration left rows that reference missing rows."""


@final
class WriteOutsideTransaction(DatabaseError):
    """Changes were flushed outside of `write_transaction()`."""


@final
class PendingChangesBeforeWrite(DatabaseError):
    """A write transaction was started while the session still held unsaved changes."""


@final
class NestedWriteTransaction(DatabaseError):
    """A write transaction was started inside another one on the same session."""


@final
class NaiveDatetime(DomainError):
    """A datetime without a time zone was given where only UTC-aware values are allowed."""


@final
class InvalidPublicToken(DomainError):
    """A public access token does not have the shape of a token."""


class BackupError(DomainError):
    """A database backup could not be made."""


@final
class BackupSourceMissing(BackupError):
    """The database file to back up does not exist."""


@final
class BackupTargetExists(BackupError):
    """The backup target file exists already and would be overwritten."""
