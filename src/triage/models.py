"""Data models for dual-Gmail triage and Slack digest generation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class ClassificationTag(str, Enum):
    """Primary triage classification tags."""

    ACTIONABLE = "ACTIONABLE"
    GOOD_OPPORTUNITY = "GOOD_OPPORTUNITY"
    OPTIONAL_FYI = "OPTIONAL_FYI"
    IGNORE = "IGNORE"


@dataclass(frozen=True)
class AccountConfig:
    """Configuration for a single Gmail account (IMAP App Password or OAuth2)."""

    label: str
    email: str
    app_password: str = ""
    oauth_client_id: str = ""
    oauth_client_secret: str = ""
    oauth_refresh_token: str = ""

    @property
    def uses_oauth(self) -> bool:
        return bool(self.oauth_client_id and self.oauth_client_secret and self.oauth_refresh_token)


@dataclass(frozen=True)
class EmailMessage:
    """Normalized read-only email representation."""

    account_label: str
    message_id: str
    thread_id: str
    sender: str
    subject: str
    received_at: datetime
    body_text: str
    is_unread: bool = True


@dataclass(frozen=True)
class AccountFetchResult:
    """Result of fetching messages from one Gmail account."""

    account_label: str
    messages: list[EmailMessage] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True)
class ClassifiedEmail:
    """Email enriched with LLM triage classification."""

    email: EmailMessage
    tag: ClassificationTag
    summary: str
    next_step: str = ""
    deadline: str = ""
    priority_rank: int = 5


@dataclass(frozen=True)
class TriageDigest:
    """Complete triage output for a single scheduled run."""

    run_at: datetime
    run_period: str
    items: list[ClassifiedEmail]
    account_errors: dict[str, str]
    filtered_count: int
    filtered_items: list[ClassifiedEmail] = field(default_factory=list)
    title_override: str = ""
