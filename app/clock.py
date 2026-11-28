"""The source of the current time, so code that depends on it can be tested with a controlled clock."""

from datetime import UTC
from datetime import datetime
from typing import Protocol
from typing import final


class Clock(Protocol):
    """Tells the current time."""

    def now(self) -> datetime:
        """Return the current time as an aware datetime in UTC."""
        ...


@final
class SystemClock:
    """The real clock of the machine."""

    def now(self) -> datetime:
        return datetime.now(UTC)
