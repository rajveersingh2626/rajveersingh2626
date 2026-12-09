"""Strictly read-only Gmail IMAP ingestion using App Passwords."""

from __future__ import annotations

import email
import imaplib
import re
import time
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime

from .models import AccountConfig, AccountFetchResult, EmailMessage
from .sanitizer import sanitize_body

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
DEFAULT_TIMEOUT_SECONDS = 30

_THRID_RE = re.compile(rb"X-GM-THRID\s+(\d+)")
_FLAGS_RE = re.compile(rb"FLAGS\s+\(([^)]*)\)")


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, encoding in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(encoding or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _extract_body(msg: Message, max_chars: int) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            disposition = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            ctype = (part.get_content_type() or "").lower()
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if isinstance(payload, bytes):
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        return sanitize_body("\n".join(plain_parts), is_html=False, max_chars=max_chars)
    if html_parts:
        return sanitize_body("\n".join(html_parts), is_html=True, max_chars=max_chars)
    return ""


def _parse_received_at(raw_date: str | None) -> datetime:
    if raw_date:
        try:
            dt = parsedate_to_datetime(raw_date)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    return datetime.now(timezone.utc)


def _extract_thread_id(meta: bytes, msg: Message, fallback_id: str) -> str:
    match = _THRID_RE.search(meta)
    if match:
        return match.group(1).decode("ascii")
    refs = (msg.get("References") or "").strip().split()
    if refs:
        return refs[0]
    in_reply_to = (msg.get("In-Reply-To") or "").strip()
    if in_reply_to:
        return in_reply_to
    return fallback_id


def fetch_account_messages(
    account: AccountConfig,
    since: datetime,
    *,
    max_body_chars: int = 1500,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    search_text: str = "",
) -> AccountFetchResult:
    """Fetch messages from a single Gmail account in strictly read-only mode."""
    if not account.email or not account.app_password:
        return AccountFetchResult(
            account_label=account.label,
            error="Missing email or app password configuration.",
        )

    conn: imaplib.IMAP4_SSL | None = None
    try:
        conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=timeout)
        conn.login(account.email, account.app_password)

        # EXAMINE (readonly=True) guarantees no mailbox state or \Seen flags are modified.
        status, _ = conn.select("INBOX", readonly=True)
        if status != "OK":
            return AccountFetchResult(
                account_label=account.label,
                error="Failed to open INBOX in read-only mode.",
            )

        # IMAP SINCE has day-level granularity; subtract 1 day and filter exact timestamps below.
        # Apply a 15-minute overlap window so clock skew or in-flight deliveries aren't missed
        # (processed_messages deduplication prevents duplicate alerts).
        effective_since = since - timedelta(minutes=15)
        imap_since = (effective_since - timedelta(days=1)).strftime("%d-%b-%Y")
        if search_text.strip():
            safe_query = search_text.strip().replace('"', "")
            status, data = conn.uid("SEARCH", None, "SINCE", imap_since, "TEXT", f'"{safe_query}"')
        else:
            status, data = conn.uid("SEARCH", None, "SINCE", imap_since)
        if status != "OK" or not data or not data[0]:
            return AccountFetchResult(account_label=account.label, messages=[])

        uids = data[0].split()
        messages: list[EmailMessage] = []
        batch_size = 50

        for idx in range(0, len(uids), batch_size):
            batch = b",".join(uids[idx : idx + batch_size])
            # BODY.PEEK[] never marks messages as \Seen.
            fetch_status, msg_data = conn.uid(
                "FETCH", batch, "(UID FLAGS X-GM-THRID INTERNALDATE BODY.PEEK[])"
            )
            if fetch_status != "OK" or not msg_data:
                continue

            # Group tuple + optional trailing bytes per fetched message.
            i = 0
            while i < len(msg_data):
                item = msg_data[i]
                if not (isinstance(item, tuple) and len(item) >= 2):
                    i += 1
                    continue
                meta_chunks = [item[0]]
                raw_bytes = item[1]
                if i + 1 < len(msg_data) and isinstance(msg_data[i + 1], bytes):
                    meta_chunks.append(msg_data[i + 1])
                    i += 2
                else:
                    i += 1

                meta_bytes = b" ".join(meta_chunks)
                parsed = email.message_from_bytes(raw_bytes)
                internal_tuple = imaplib.Internaldate2tuple(meta_bytes)
                if internal_tuple is not None:
                    received_at = datetime.fromtimestamp(
                        time.mktime(internal_tuple), tz=timezone.utc
                    )
                else:
                    received_at = _parse_received_at(parsed.get("Date"))

                if received_at < effective_since:
                    continue

                message_id = (parsed.get("Message-ID") or f"uid-{idx}-{i}").strip()
                thread_id = _extract_thread_id(meta_bytes, parsed, message_id)
                flags_match = _FLAGS_RE.search(meta_bytes)
                flags_raw = flags_match.group(1).decode("ascii", "ignore") if flags_match else ""
                is_unread = "\\Seen" not in flags_raw

                messages.append(
                    EmailMessage(
                        account_label=account.label,
                        message_id=message_id,
                        thread_id=thread_id,
                        sender=_decode_mime_header(parsed.get("From")),
                        subject=_decode_mime_header(parsed.get("Subject")) or "(no subject)",
                        received_at=received_at,
                        body_text=_extract_body(parsed, max_chars=max_body_chars),
                        is_unread=is_unread,
                    )
                )

        return AccountFetchResult(account_label=account.label, messages=messages)

    except (imaplib.IMAP4.error, OSError, TimeoutError) as exc:
        return AccountFetchResult(
            account_label=account.label,
            error=f"{type(exc).__name__}: failed to fetch mailbox.",
        )
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass
