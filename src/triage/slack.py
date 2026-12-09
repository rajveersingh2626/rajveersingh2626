"""Slack digest formatting (Block Kit + colored attachment cards) and Webhook delivery."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

from .models import ClassificationTag, ClassifiedEmail, TriageDigest

SLACK_CHUNK_LIMIT = 3500
SLACK_MAX_BLOCKS = 48  # Leave headroom below Slack's 50-block hard limit
SLACK_SECTION_TEXT_LIMIT = 2800

COLOR_ACTIONABLE = "#E01E5A"   # Crimson red left bar
COLOR_OPPORTUNITY = "#2EB67D"  # Emerald green left bar
COLOR_OPTIONAL = "#94A3B8"     # Muted slate gray left bar
COLOR_FILTERED = "#CBD5E1"     # Light gray left bar

_EMAIL_ADDR_RE = re.compile(r"^(?P<name>.*?)<(?P<addr>[^<>]+)>\s*$")


def get_run_period(hour: int) -> str:
    """Map local hour to Morning, Midday, or Evening run label."""
    if hour < 12:
        return "Morning"
    if hour < 17:
        return "Midday"
    return "Evening"


def _escape_slack(text: str) -> str:
    """Escape Slack mrkdwn special chars and collapse newlines to prevent mention injection."""
    single_line = " ".join(text.splitlines()).strip()
    return single_line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _clean_sender(sender: str) -> str:
    """Extract a concise display name from an email From header for mobile readability."""
    raw = " ".join(sender.splitlines()).strip()
    match = _EMAIL_ADDR_RE.match(raw)
    if match:
        name = match.group("name").strip().strip('"').strip("'")
        addr = match.group("addr").strip()
        return name if name else addr
    return raw


def _strip_mrkdwn_stars(text: str) -> str:
    """Remove simple mrkdwn bold markers for plain_text header blocks."""
    return text.replace("*", "")


def _format_card_item(item: ClassifiedEmail, *, index: int | None = None) -> str:
    """Format an Actionable or Good Opportunity email as a scannable mobile card."""
    prefix = f"*{index}.* " if index is not None else "• "
    subject = _escape_slack(item.email.subject) or "(No subject)"
    sender = _escape_slack(_clean_sender(item.email.sender))
    meta_parts = []
    if item.deadline:
        meta_parts.append(f"`⏰ {_escape_slack(item.deadline)}`")
    meta_parts.append(f"*{sender}*")
    meta_parts.append(f"`[{item.email.account_label}]`")

    lines = [
        f"{prefix}*{subject}*",
        " · ".join(meta_parts),
    ]
    summary = _escape_slack(item.summary)
    if summary:
        lines.append(summary)
    if item.next_step:
        lines.append(f"👉 *Next:* {_escape_slack(item.next_step)}")
    return "\n".join(lines)


def _format_compact_item(item: ClassifiedEmail) -> str:
    """Format an Optional/FYI or Filtered email as a tight single-line bullet."""
    sender = _escape_slack(_clean_sender(item.email.sender))
    subject = _escape_slack(item.email.subject) or "(No subject)"
    summary = _escape_slack(item.summary)
    if summary and summary.lower() != subject.lower() and subject.lower() not in summary.lower():
        return f"• *{sender}* `[{item.email.account_label}]` — *{subject}*: {summary}"
    return f"• *{sender}* `[{item.email.account_label}]` — {subject}"


def _section_block(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _context_block(text: str) -> dict[str, Any]:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}


def _header_block(text: str) -> dict[str, Any]:
    clean = _strip_mrkdwn_stars(text)[:150]
    return {"type": "header", "text": {"type": "plain_text", "text": clean, "emoji": True}}


def _divider_block() -> dict[str, Any]:
    return {"type": "divider"}


def _build_digest_units(
    digest: TriageDigest,
) -> list[tuple[str, list[dict[str, Any]], str | None]]:
    """Build logical (text, blocks, attachment_color) units.

    Units with attachment_color=None render in top-level `blocks`.
    Units with a hex color render inside colored Slack `attachments` cards.
    """
    actionable = sorted(
        [i for i in digest.items if i.tag == ClassificationTag.ACTIONABLE],
        key=lambda i: (i.priority_rank, i.email.received_at),
    )
    opportunities = sorted(
        [i for i in digest.items if i.tag == ClassificationTag.GOOD_OPPORTUNITY],
        key=lambda i: (i.priority_rank, i.email.received_at),
    )
    optional = [i for i in digest.items if i.tag == ClassificationTag.OPTIONAL_FYI]

    date_str = digest.run_at.strftime("%Y-%m-%d")
    title = digest.title_override or f"📬 *Inbox Digest — {date_str} ({digest.run_period} Run)*"
    stats_line = (
        f"🔴 *{len(actionable)}* Actionable  ·  "
        f"✨ *{len(opportunities)}* Opportunities  ·  "
        f"📌 *{len(optional)}* Optional  ·  "
        f"🔇 *{digest.filtered_count}* Filtered"
    )
    units: list[tuple[str, list[dict[str, Any]], str | None]] = [
        (
            f"{title}\n{stats_line}",
            [_header_block(title), _context_block(stats_line), _divider_block()],
            None,
        )
    ]

    if digest.account_errors:
        err_lines = [
            f"⚠️ *Account Fetch Error (`[{acct}]`):* {_escape_slack(err)}"
            for acct, err in digest.account_errors.items()
        ]
        err_text = "\n".join(err_lines)
        units.append((err_text, [_section_block(err_text), _divider_block()], None))

    if not actionable and not opportunities and not optional and not digest.account_errors:
        clear_text = f"✅ All clear! Filtered {digest.filtered_count} low-priority/noise emails."
        units.append((clear_text, [_section_block(clear_text)], None))
        return units

    if actionable:
        heading = "*🔴 Actionable (Immediate)*"
        units.append((heading, [_section_block(heading)], COLOR_ACTIONABLE))
        for idx, item in enumerate(actionable, start=1):
            card = _format_card_item(item, index=idx)
            units.append((card, [_section_block(card)], COLOR_ACTIONABLE))

    if opportunities:
        heading = "*✨ Good Opportunities*"
        units.append((heading, [_section_block(heading)], COLOR_OPPORTUNITY))
        for idx, item in enumerate(opportunities, start=1):
            card = _format_card_item(item, index=idx)
            units.append((card, [_section_block(card)], COLOR_OPPORTUNITY))

    if optional:
        heading = f"*📌 Optional / FYI ({len(optional)})*"
        units.append((heading, [_section_block(heading)], COLOR_OPTIONAL))
        batch: list[str] = []
        batch_len = 0
        for item in optional:
            line = _format_compact_item(item)
            if batch and (len(batch) >= 8 or batch_len + len(line) + 1 > SLACK_SECTION_TEXT_LIMIT):
                batch_text = "\n".join(batch)
                units.append((batch_text, [_section_block(batch_text)], COLOR_OPTIONAL))
                batch = [line]
                batch_len = len(line)
            else:
                batch.append(line)
                batch_len += len(line) + (1 if len(batch) > 1 else 0)
        if batch:
            batch_text = "\n".join(batch)
            units.append((batch_text, [_section_block(batch_text)], COLOR_OPTIONAL))

    if digest.filtered_items:
        heading = f"*🔇 Filtered / Low-Priority ({digest.filtered_count})*"
        units.append((heading, [_section_block(heading)], COLOR_FILTERED))
        batch = []
        batch_len = 0
        for item in digest.filtered_items:
            line = _format_compact_item(item)
            if batch and (len(batch) >= 10 or batch_len + len(line) + 1 > SLACK_SECTION_TEXT_LIMIT):
                batch_text = "\n".join(batch)
                units.append((batch_text, [_section_block(batch_text)], COLOR_FILTERED))
                batch = [line]
                batch_len = len(line)
            else:
                batch.append(line)
                batch_len += len(line) + (1 if len(batch) > 1 else 0)
        if batch:
            batch_text = "\n".join(batch)
            units.append((batch_text, [_section_block(batch_text)], COLOR_FILTERED))
    else:
        footer = f"_Filtered {digest.filtered_count} low-priority/noise emails._"
        units.append((footer, [_context_block(footer)], None))

    return units


def _split_oversized_text(text: str, *, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    parts: list[str] = []
    current_lines: list[str] = []
    current_len = 0
    for line in text.splitlines():
        line_len = len(line) + (1 if current_lines else 0)
        if current_lines and current_len + line_len > max_chars:
            parts.append("\n".join(current_lines))
            current_lines = [line]
            current_len = len(line)
        else:
            current_lines.append(line)
            current_len += line_len
    if current_lines:
        parts.append("\n".join(current_lines))
    return parts


def _pack_payload(
    texts: list[str],
    items: list[tuple[list[dict[str, Any]], str | None]],
    *,
    part_label: str = "",
) -> dict[str, Any]:
    combined_text = "\n\n".join(texts)
    if part_label:
        combined_text = f"{combined_text}\n\n{part_label}"

    top_blocks: list[dict[str, Any]] = []
    attachments: list[dict[str, Any]] = []
    for blocks, color in items:
        if color is None:
            top_blocks.extend(blocks)
        else:
            if attachments and attachments[-1]["color"] == color and len(attachments[-1]["blocks"]) + len(blocks) <= 45:
                attachments[-1]["blocks"].extend(blocks)
            else:
                attachments.append({"color": color, "blocks": list(blocks)})

    if part_label:
        if attachments:
            attachments.append({"color": COLOR_FILTERED, "blocks": [_context_block(part_label)]})
        else:
            top_blocks.append(_context_block(part_label))

    payload: dict[str, Any] = {"text": combined_text}
    if top_blocks:
        payload["blocks"] = top_blocks
    if attachments:
        payload["attachments"] = attachments
    return payload


def _chunk_units(
    units: list[tuple[str, list[dict[str, Any]], str | None]],
    *,
    max_chars: int,
    max_blocks: int = SLACK_MAX_BLOCKS,
) -> list[dict[str, Any]]:
    """Pack logical units into Slack webhook payloads respecting char and block limits."""
    expanded: list[tuple[str, list[dict[str, Any]], str | None]] = []
    for text, blocks, color in units:
        if len(text) > max_chars:
            for sub_text in _split_oversized_text(text, max_chars=max_chars):
                expanded.append((sub_text, [_section_block(sub_text)], color))
        else:
            expanded.append((text, blocks, color))

    chunks: list[tuple[list[str], list[tuple[list[dict[str, Any]], str | None]]]] = []
    cur_texts: list[str] = []
    cur_items: list[tuple[list[dict[str, Any]], str | None]] = []
    cur_len = 0
    cur_block_count = 0

    for text, blocks, color in expanded:
        sep_len = 2 if (cur_texts and text) else 0
        would_exceed_chars = bool(cur_texts) and text and (cur_len + sep_len + len(text) > max_chars)
        would_exceed_blocks = bool(cur_items) and (cur_block_count + len(blocks) > max_blocks)
        if would_exceed_chars or would_exceed_blocks:
            chunks.append((cur_texts, cur_items))
            cur_texts = [text] if text else []
            cur_items = [(blocks, color)]
            cur_len = len(text)
            cur_block_count = len(blocks)
        else:
            if text:
                cur_texts.append(text)
                cur_len += sep_len + len(text)
            cur_items.append((blocks, color))
            cur_block_count += len(blocks)

    if cur_texts or cur_items:
        chunks.append((cur_texts, cur_items))

    total = len(chunks)
    return [
        _pack_payload(
            texts,
            items,
            part_label=f"_(Part {idx}/{total})_" if total > 1 else "",
        )
        for idx, (texts, items) in enumerate(chunks, start=1)
    ]


def format_digest_payloads(
    digest: TriageDigest,
    *,
    max_chars: int = SLACK_CHUNK_LIMIT,
) -> list[dict[str, Any]]:
    """Format a TriageDigest into one or more Slack Block Kit + attachment payloads."""
    units = _build_digest_units(digest)
    return _chunk_units(units, max_chars=max_chars)


def format_digest_messages(digest: TriageDigest, *, max_chars: int = SLACK_CHUNK_LIMIT) -> list[str]:
    """Format a TriageDigest into one or more readable Slack mrkdwn text messages."""
    return [payload["text"] for payload in format_digest_payloads(digest, max_chars=max_chars)]


def post_to_slack(
    webhook_url: str,
    messages: list[str] | list[dict[str, Any]],
    *,
    timeout: int = 15,
) -> None:
    """Post formatted digest chunks (text or Block Kit payloads) to a Slack Incoming Webhook."""
    if not webhook_url:
        raise ValueError("SLACK_WEBHOOK_URL is not configured.")

    for item in messages:
        body = {"text": item} if isinstance(item, str) else item
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"Slack webhook returned HTTP {resp.status}")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Failed to post to Slack webhook: {type(exc).__name__}") from exc
