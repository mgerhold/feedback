"""Exception types for errors in our own domain.

Pydantic validators wrap any exception into a `ValidationError`, so these
derive from `ValueError` to keep that behaviour.
"""

from typing import Final
from typing import Optional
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


class AuthenticationError(DomainError):
    """An administrator could not be authenticated or managed."""


@final
class AuthenticationRequired(AuthenticationError):
    """A request to an administrator page has no valid session."""


@final
class LoginRateLimited(AuthenticationError):
    """Too many failed login attempts came from one address or for one username."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("too many failed login attempts")
        self.retry_after_seconds: Final = retry_after_seconds


@final
class InvalidUsername(AuthenticationError):
    """A username is empty, too long, or contains whitespace or control characters."""


@final
class InvalidPassword(AuthenticationError):
    """A new password does not meet the length requirements."""


@final
class AdminUserExists(AuthenticationError):
    """An administrator with the username exists already."""


@final
class AdminUserNotFound(AuthenticationError):
    """No administrator has the username."""


@final
class PasswordMismatch(AuthenticationError):
    """The password and its confirmation differ."""


@final
class PasswordEntryAborted(AuthenticationError):
    """The terminal input ended or was interrupted while a password was asked for."""


@final
class CsrfTokenInvalid(DomainError):
    """A state-changing request has no valid CSRF token."""


class QuestionLibraryError(DomainError):
    """A request for the question library cannot be carried out."""


@final
class QuestionTemplateNotFound(QuestionLibraryError):
    """There is no question template with the key."""


@final
class BuiltinQuestionTemplate(QuestionLibraryError):
    """A built-in question template cannot be deleted."""


class QuestionnaireTemplateError(DomainError):
    """A request for the questionnaire templates cannot be carried out."""


@final
class QuestionnaireTemplateNotFound(QuestionnaireTemplateError):
    """There is no questionnaire template with the id."""


@final
class BuiltinQuestionnaireTemplate(QuestionnaireTemplateError):
    """A built-in questionnaire template cannot be deleted."""


@final
class QuestionnaireTemplateInUse(QuestionnaireTemplateError):
    """A questionnaire template that events refer to cannot be deleted."""

    def __init__(self, event_count: int) -> None:
        super().__init__("questionnaire template is used by events")
        self.event_count: Final = event_count


@final
class InvalidQuestionnaireTitle(QuestionnaireTemplateError):
    """A questionnaire title is empty or too long. The message is meant for the user."""


class QuestionnaireBuilderError(DomainError):
    """A change to the element list of a questionnaire cannot be carried out."""


@final
class ElementNotFound(QuestionnaireBuilderError):
    """The questionnaire has no element with the id."""


@final
class InvalidReorder(QuestionnaireBuilderError):
    """A new element order does not list every element exactly once."""


@final
class ElementsLocked(QuestionnaireBuilderError):
    """The element list cannot be changed any more, for example because the event was published."""


@final
class BuilderLocked(QuestionnaireBuilderError):
    """The builder was opened for an element list that cannot be changed any more.

    Carries what the explanation page shows: the title, the navigation entry,
    where the details live, and the read-only view of the frozen questionnaire.
    """

    def __init__(
        self, title: str, active_nav: str, back_path: str, back_label: str, snapshot_path: Optional[str]
    ) -> None:
        super().__init__(title)
        self.title: Final = title
        self.active_nav: Final = active_nav
        self.back_path: Final = back_path
        self.back_label: Final = back_label
        self.snapshot_path: Final = snapshot_path


class EventError(DomainError):
    """A request for a training event cannot be carried out."""


@final
class EventNotFound(EventError):
    """There is no training event with the id."""


@final
class InvalidEventTransition(EventError):
    """The event is not in a status that allows the requested change, for example closing a draft."""

    def __init__(self, current_status: str, action: str) -> None:
        super().__init__(f"cannot {action} an event in status {current_status}")
        self.current_status: Final = current_status
        self.action: Final = action


@final
class QuestionnaireNotPublishable(EventError):
    """The draft questionnaire is invalid or has no question. The message is meant for the user."""


@final
class InvalidEventDetails(EventError):
    """Event metadata failed validation. `errors` maps field names to messages meant for the user."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("the event details are not valid")
        self.errors: Final = errors


class SubmissionError(DomainError):
    """Feedback cannot be accepted."""


@final
class FeedbackNotAccepted(SubmissionError):
    """The event does not accept feedback: it is a draft or closed."""

    def __init__(self, current_status: str) -> None:
        super().__init__(f"an event in status {current_status} does not accept feedback")
        self.current_status: Final = current_status


class NotificationError(DomainError):
    """A notification setting cannot be changed."""


@final
class InvalidNotificationSettings(NotificationError):
    """Notification settings failed validation. `errors` maps field names to messages meant for the user."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("the notification settings are not valid")
        self.errors: Final = errors


class EmailError(DomainError):
    """An email cannot be sent."""


@final
class EmailNotConfigured(EmailError):
    """Email is not configured (`SMTP_HOST` is empty), or there is no recipient."""


@final
class EmailDeliveryFailed(EmailError):
    """The SMTP server could not be reached or refused the message.

    The message is a short technical description without addresses or other
    personal data, so that it can be stored and shown to administrators.
    """
