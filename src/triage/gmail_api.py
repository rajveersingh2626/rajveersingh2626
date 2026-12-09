"""Strictly read-only Gmail REST API ingestion using OAuth2 refresh tokens."""

from __future__ import annotations

import base64
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

from .models import AccountConfig, AccountFetchResult, EmailMessage
from .sanitizer import sanitize_body

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
DEFAULT_TIMEOUT_SECONDS = 20
MAX_PAGES = 5


def _refresh_access_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    data = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        OAUTH_TOKEN_URL,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    token = payload.get("access_token")
    if not token:
        raise ValueError("OAuth token response missing access_token.")
    return str(token)


def _gmail_get(url: str, access_token: str, *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")


def _extract_gmail_body(payload: dict[str, Any], *, max_chars: int) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def _walk(node: dict[str, Any]) -> None:
        mime = (node.get("mimeType") or "").lower()
        body_data = (node.get("body") or {}).get("data")
        if body_data and mime == "text/plain":
            plain_parts.append(_decode_b64url(body_data))
        elif body_data and mime == "text/html":
            html_parts.append(_decode_b64url(body_data))
        for child in node.get("parts") or []:
            _walk(child)

    _walk(payload)

    if plain_parts:
        return sanitize_body("\n".join(plain_parts), is_html=False, max_chars=max_chars)
    if html_parts:
        return sanitize_body("\n".join(html_parts), is_html=True, max_chars=max_chars)
    return ""


def fetch_gmail_api_messages(
    account: AccountConfig,
    since: datetime,
    *,
    max_body_chars: int = 1500,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> AccountFetchResult:
    """Fetch messages from Gmail REST API in strictly read-only mode."""
    if not account.uses_oauth:
        return AccountFetchResult(
            account_label=account.label,
            error="Missing Gmail OAuth2 credentials.",
        )

    effective_since = since - timedelta(minutes=15)
    after_epoch = max(0, int(effective_since.timestamp()) - 60)

    try:
        access_token = _refresh_access_token(
            account.oauth_client_id,
            account.oauth_client_secret,
            account.oauth_refresh_token,
            timeout=timeout,
        )

        message_ids: list[str] = []
        page_token: str | None = None
        for _ in range(MAX_PAGES):
            params: dict[str, str] = {"q": f"after:{after_epoch}", "maxResults": "100"}
            if page_token:
                params["pageToken"] = page_token
            list_url = f"{GMAIL_API_BASE}/messages?{urllib.parse.urlencode(params)}"
            list_resp = _gmail_get(list_url, access_token, timeout=timeout)
            for item in list_resp.get("messages") or []:
                if item.get("id"):
                    message_ids.append(str(item["id"]))
            page_token = list_resp.get("nextPageToken")
            if not page_token:
                break

        messages: list[EmailMessage] = []
        for gmail_id in message_ids:
            detail_url = f"{GMAIL_API_BASE}/messages/{urllib.parse.quote(gmail_id)}?format=full"
            detail = _gmail_get(detail_url, access_token, timeout=timeout)

            internal_ms = int(detail.get("internalDate", 0))
            received_at = (
                datetime.fromtimestamp(internal_ms / 1000.0, tz=timezone.utc)
                if internal_ms > 0
                else datetime.now(timezone.utc)
            )
            if received_at < effective_since:
                continue

            payload = detail.get("payload") or {}
            headers = {
                str(h.get("name", "")).lower(): str(h.get("value", ""))
                for h in payload.get("headers") or []
            }
            label_ids = set(detail.get("labelIds") or [])
            message_id = headers.get("message-id") or f"gmail-{gmail_id}"
            thread_id = str(detail.get("threadId") or message_id)

            messages.append(
                EmailMessage(
                    account_label=account.label,
                    message_id=message_id.strip(),
                    thread_id=thread_id,
                    sender=headers.get("from", "").strip(),
                    subject=(headers.get("subject") or "(no subject)").strip(),
                    received_at=received_at,
                    body_text=_extract_gmail_body(payload, max_chars=max_body_chars),
                    is_unread="UNREAD" in label_ids,
                )
            )

        return AccountFetchResult(account_label=account.label, messages=messages)

    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        KeyError,
        ValueError,
        json.JSONDecodeError,
    ) as exc:
        return AccountFetchResult(
            account_label=account.label,
            error=f"{type(exc).__name__}: failed to fetch mailbox via Gmail API.",
        )
