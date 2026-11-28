"""Administrator accounts."""

from datetime import datetime
from typing import final

from sqlalchemy import CheckConstraint
from sqlalchemy import String
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from app.models.base import Base
from app.models.base import UtcDateTime


@final
class AdminUser(Base):
    """A locally managed administrator account. The password is stored only as an Argon2id hash."""

    __tablename__ = "admin_users"
    __table_args__ = (
        CheckConstraint("length(trim(username)) > 0", name="username_not_blank"),
        CheckConstraint("preferred_language IN ('en', 'de')", name="preferred_language_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Used for the emails sent in the background, where no browser tells the language.
    preferred_language: Mapped[str] = mapped_column(String(2))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    # Sessions created before this time are no longer valid.
    password_changed_at: Mapped[datetime] = mapped_column(UtcDateTime())
