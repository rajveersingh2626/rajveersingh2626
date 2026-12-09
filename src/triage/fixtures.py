"""Sample fixtures for --dry-run validation and offline testing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .models import AccountFetchResult, EmailMessage
from .sanitizer import sanitize_body


def build_dry_run_fixture_results(now: datetime | None = None) -> list[AccountFetchResult]:
    """Return sample dual-account fetch results covering all tags, duplicates, and an error."""
    base = now or datetime.now(timezone.utc)

    acct1_messages = [
        EmailMessage(
            account_label="jasraj2626",
            message_id="<msg-action-1@example.com>",
            thread_id="thr-101",
            sender="Alex Rivera <alex@partner.io>",
            subject="Contract approval needed by Friday 5 PM",
            received_at=base - timedelta(hours=2),
            body_text=sanitize_body(
                "Hi Rajveer, please review and approve the Q1 partnership SOW. "
                "Deadline is Friday 5 PM IST so legal can countersign.",
                max_chars=1500,
            ),
            is_unread=True,
        ),
        EmailMessage(
            account_label="jasraj2626",
            message_id="<msg-opp-1@example.com>",
            thread_id="thr-102",
            sender="Priya Nair <priya@devtoolsconf.org>",
            subject="Speaking invite: AI Agents Summit (warm intro via Sam)",
            received_at=base - timedelta(hours=3),
            body_text=sanitize_body(
                "Sam recommended I reach out. We'd love to have you give a 20-minute "
                "talk on autonomous dev workflows next month.",
                max_chars=1500,
            ),
            is_unread=True,
        ),
        EmailMessage(
            account_label="jasraj2626",
            message_id="<msg-fyi-1@example.com>",
            thread_id="thr-103",
            sender="billing@cloudhost.dev",
            subject="Your monthly cloud receipt (#INV-8841)",
            received_at=base - timedelta(hours=4),
            body_text=sanitize_body(
                "Your automatic payment of $14.00 for November has been processed. "
                "No action is required.",
                max_chars=1500,
            ),
            is_unread=True,
        ),
        EmailMessage(
            account_label="jasraj2626",
            message_id="<msg-ignore-1@example.com>",
            thread_id="thr-104",
            sender="deals@saaspromo.com",
            subject="50% off annual plans — this week only!",
            received_at=base - timedelta(hours=5),
            body_text=sanitize_body(
                "Don't miss our biggest sale! Click here to upgrade. Unsubscribe anytime.",
                max_chars=1500,
            ),
            is_unread=True,
        ),
        # Duplicate message ID that will be pre-seeded in dry-run state to verify deduplication.
        EmailMessage(
            account_label="jasraj2626",
            message_id="<msg-dup-1@example.com>",
            thread_id="thr-105",
            sender="notifications@github.com",
            subject="Already processed notification",
            received_at=base - timedelta(hours=6),
            body_text="This message should be skipped by deduplication.",
            is_unread=False,
        ),
    ]

    return [
        AccountFetchResult(account_label="jasraj2626", messages=acct1_messages),
        AccountFetchResult(
            account_label="rajveer.marwah26",
            error="IMAP4.error: simulated single-account auth failure for dry-run.",
        ),
    ]
