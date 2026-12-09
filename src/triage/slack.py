from __future__ import annotations

import logging
import re
from typing import Any

import requests

from .models import ClassificationTag, ClassifiedEmail, TriageDigest

logger = logging.getLogger(__name__)

SLACK_CHUNK_LIMIT = 3500
SLACK_MAX_BLOCKS = 48
SLACK_SECTION_TEXT_LIMIT = 2800

# Accent colors for Slack attachment left-border strips
COLOR_ACTIONABLE = "#E01E5A"
COLOR_OPPORTUNITY = "#2EB67D"
COLOR_OPTIONAL = "#94A3B8"
COLOR_FILTERED = "#CBD5E1"
COLOR_ERROR = "#D97706"

_EMAIL_ANGLE_RE = re.compile(r"\s*<[^>]+>\s*$")
_MARKDOWN_DECORATION_RE = re.compile(r"[*_`]+")


def get_run_period(hour: int) -> str:
    """Map local hour (0-23) to Morning, Midday, or Evening."""
    if hour < 12:
        return "Morning"
    if hour < 17:
        return "Midday"
    return "Evening"


def _escape_slack(text: str) -> str:
    """Escape Slack special characters to prevent mention/link injection in text fallbacks."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _strip_markdown(text: str) -> str:
    """Remove raw markdown characters (*, _, `) so Slack never renders stray asterisks."""
    cleaned = _MARKDOWN_DECORATION_RE.sub("", text or "")
    return " ".join(cleaned.split()).strip()


def _clean_sender(sender: str) -> str:
    """Extract a concise display name from an email From header for mobile readability."""
    raw = (sender or "").strip()
    if not raw:
        return "Unknown"
    without_email = _EMAIL_ANGLE_RE.sub("", raw).strip().strip('"').strip("'")
    if without_email:
        return _strip_markdown(without_email)
    return _strip_markdown(raw.strip("<>"))


def _rt_text(text: str, *, bold: bool = False, italic: bool = False, code: bool = False) -> dict[str, Any]:
    """Create a Slack rich_text text element (never empty)."""
    safe_text = text if text else " "
    elem: dict[str, Any] = {"type": "text", "text": safe_text}
    style: dict[str, bool] = {}
    if bold:
        style["bold"] = True
    if italic:
        style["italic"] = True
    if code:
        style["code"] = True
    if style:
        elem["style"] = style
    return elem


def _rich_text_block(elements: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "rich_text", "elements": elements}


def _header_block(text: str) -> dict[str, Any]:
    return {
        "type": "header",
        "text": {"type": "plain_text", "text": text[:150], "emoji": True},
    }


def _context_block(text: str) -> dict[str, Any]:
    return {
        "type": "context",
        "elements": [{"type": "plain_text", "text": text[:2800], "emoji": True}],
    }


def _divider_block() -> dict[str, Any]:
    return {"type": "divider"}


def _format_card_item_text(item: ClassifiedEmail, index: int | None = None) -> str:
    """Format an actionable/opportunity item as clean plain text (zero asterisks)."""
    sender = _escape_slack(_clean_sender(item.email.sender))
    subject = _escape_slack(_strip_markdown(item.email.subject))
    account = _escape_slack(item.email.account_label)
    summary = _escape_slack(_strip_markdown(item.summary))
    next_step = _escape_slack(_strip_markdown(item.next_step))
    deadline = _escape_slack(_strip_markdown(item.deadline)) if item.deadline else ""

    prefix = f"{index}. " if index is not None else ""
    lines = [
        f"{prefix}{subject}",
        f"From: {sender}  |  {account}",
    ]
    if summary:
        lines.append(summary)
    if next_step:
        lines.append(f"→ Next: {next_step}")
    if deadline:
        lines.append(f"⏰ Due: {deadline}")
    return "\n".join(lines)


def _format_card_item_blocks(item: ClassifiedEmail, index: int | None = None) -> list[dict[str, Any]]:
    """Build native Slack rich_text elements for an actionable/opportunity item."""
    sender = _clean_sender(item.email.sender)
    subject = _strip_markdown(item.email.subject) or "(No Subject)"
    account = item.email.account_label
    summary = _strip_markdown(item.summary)
    next_step = _strip_markdown(item.next_step)
    deadline = _strip_markdown(item.deadline) if item.deadline else ""

    prefix = f"{index}. " if index is not None else ""
    section_elems: list[dict[str, Any]] = [
        _rt_text(f"{prefix}{subject}", bold=True),
        _rt_text(f"\n{sender}  •  {account}", italic=True),
    ]
    if summary:
        section_elems.append(_rt_text(f"\n{summary}"))

    rt_elements: list[dict[str, Any]] = [
        {"type": "rich_text_section", "elements": section_elems}
    ]

    if next_step or deadline:
        quote_elems: list[dict[str, Any]] = []
        if next_step:
            quote_elems.append(_rt_text("Next: ", bold=True))
            quote_elems.append(_rt_text(next_step))
        if deadline:
            if quote_elems:
                quote_elems.append(_rt_text("\n"))
            quote_elems.append(_rt_text(f"Due: {deadline}", bold=True))
        rt_elements.append({"type": "rich_text_quote", "elements": quote_elems})

    return [_rich_text_block(rt_elements)]


def _format_compact_item_text(item: ClassifiedEmail) -> str:
    """Format an optional/FYI item as clean plain text (zero asterisks)."""
    sender = _escape_slack(_clean_sender(item.email.sender))
    account = _escape_slack(item.email.account_label)
    summary = _escape_slack(_strip_markdown(item.summary))
    return f"• {sender} ({account}) — {summary}"


def _format_compact_item_section(item: ClassifiedEmail) -> dict[str, Any]:
    """Build a rich_text_section list item for an optional/FYI item."""
    sender = _clean_sender(item.email.sender)
    account = item.email.account_label
    summary = _strip_markdown(item.summary)
    elems: list[dict[str, Any]] = [
        _rt_text(sender, bold=True),
        _rt_text(f" ({account})"),
    ]
    if summary:
        elems.append(_rt_text(f" — {summary}"))
    return {"type": "rich_text_section", "elements": elems}


def _build_digest_units(digest: TriageDigest) -> list[tuple[str, list[dict[str, Any]], str | None]]:
    """Build logical (plain_text, blocks, attachment_color) units for chunking."""
    date_str = digest.run_at.strftime("%Y-%m-%d")
    actionable = [i for i in digest.items if i.tag == ClassificationTag.ACTIONABLE]
    opportunities = [i for i in digest.items if i.tag == ClassificationTag.GOOD_OPPORTUNITY]
    optional = [i for i in digest.items if i.tag == ClassificationTag.OPTIONAL_FYI]

    header_title = f"📬 Inbox Digest — {date_str} ({digest.run_period} Run)"
    counts_summary = (
        f"🔴 {len(actionable)} Actionable   •   "
        f"✨ {len(opportunities)} Opportunities   •   "
        f"📌 {len(optional)} FYI   •   "
        f"🔇 {digest.filtered_count} Filtered"
    )
    units: list[tuple[str, list[dict[str, Any]], str | None]] = [
        (
            f"{header_title}\n{counts_summary}",
            [_header_block(header_title), _context_block(counts_summary), _divider_block()],
            None,
        )
    ]

    if digest.account_errors:
        err_lines = ["⚠️ Account Errors:"]
        err_rt: list[dict[str, Any]] = [
            {"type": "rich_text_section", "elements": [_rt_text("⚠️ Account Errors", bold=True)]}
        ]
        err_list_items: list[dict[str, Any]] = []
        for acct, err in digest.account_errors.items():
            safe_acct = _escape_slack(acct)
            safe_err = _escape_slack(_strip_markdown(err))
            err_lines.append(f"• Account Fetch Error ([{safe_acct}]): {safe_err}")
            err_list_items.append(
                {
                    "type": "rich_text_section",
                    "elements": [
                        _rt_text(f"Account Fetch Error ([{acct}]): ", bold=True),
                        _rt_text(_strip_markdown(err)),
                    ],
                }
            )
        err_rt.append({"type": "rich_text_list", "style": "bullet", "elements": err_list_items})
        units.append(("\n".join(err_lines), [_rich_text_block(err_rt)], COLOR_ERROR))

    if not actionable and not opportunities and not optional and not digest.account_errors:
        clear_msg = f"✅ All clear — no actionable, opportunity, or FYI emails. Filtered {digest.filtered_count} low-priority/noise emails."
        units.append(
            (
                clear_msg,
                [_rich_text_block([{"type": "rich_text_section", "elements": [_rt_text(clear_msg)]}])],
                None,
            )
        )
        return units

    if actionable:
        heading = f"🔴 Actionable (Immediate) — {len(actionable)}"
        units.append(
            (
                heading,
                [_rich_text_block([{"type": "rich_text_section", "elements": [_rt_text(heading, bold=True)]}])],
                None,
            )
        )
        for idx, item in enumerate(actionable, start=1):
            units.append(
                (
                    _format_card_item_text(item, index=idx),
                    _format_card_item_blocks(item, index=idx),
                    COLOR_ACTIONABLE,
                )
            )

    if opportunities:
        heading = f"✨ Good Opportunities — {len(opportunities)}"
        units.append(
            (
                heading,
                [_rich_text_block([{"type": "rich_text_section", "elements": [_rt_text(heading, bold=True)]}])],
                None,
            )
        )
        for idx, item in enumerate(opportunities, start=1):
            units.append(
                (
                    _format_card_item_text(item, index=idx),
                    _format_card_item_blocks(item, index=idx),
                    COLOR_OPPORTUNITY,
                )
            )

    if optional:
        heading = f"📌 Optional / FYI — {len(optional)}"
        opt_lines = [heading]
        opt_list_items: list[dict[str, Any]] = []
        for item in optional:
            opt_lines.append(_format_compact_item_text(item))
            opt_list_items.append(_format_compact_item_section(item))
        units.append(
            (
                heading,
                [_rich_text_block([{"type": "rich_text_section", "elements": [_rt_text(heading, bold=True)]}])],
                None,
            )
        )
        units.append(
            (
                "\n".join(opt_lines[1:]),
                [_rich_text_block([{"type": "rich_text_list", "style": "bullet", "elements": opt_list_items}])],
                COLOR_OPTIONAL,
            )
        )

    footer_msg = f"🔇 Filtered {digest.filtered_count} low-priority/noise emails."
    units.append((footer_msg, [_context_block(footer_msg)], None))
    return units


def _split_oversized_text(text: str, limit: int) -> list[str]:
    """Split a single text block that exceeds limit along line or character boundaries."""
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


def _pack_payload(
    units: list[tuple[str, list[dict[str, Any]], str | None]],
    part_banner: str | None = None,
) -> dict[str, Any]:
    """Assemble a Slack webhook payload with top-level blocks and colored attachments."""
    blocks: list[dict[str, Any]] = []
    attachments: list[dict[str, Any]] = []
    text_parts: list[str] = []

    if part_banner:
        blocks.append(_context_block(part_banner))
        text_parts.append(part_banner)

    for unit_text, unit_blocks, color in units:
        text_parts.append(unit_text)
        if color is None:
            blocks.extend(unit_blocks)
        else:
            if attachments and attachments[-1]["color"] == color:
                attachments[-1]["blocks"].extend(unit_blocks)
            else:
                attachments.append({"color": color, "blocks": list(unit_blocks)})

    payload: dict[str, Any] = {
        "text": "\n\n".join(part for part in text_parts if part),
        "blocks": blocks,
    }
    if attachments:
        payload["attachments"] = attachments
    return payload


def _count_payload_blocks(units: list[tuple[str, list[dict[str, Any]], str | None]]) -> int:
    return sum(len(b) for _, b, _ in units)


def _chunk_units(
    units: list[tuple[str, list[dict[str, Any]], str | None]],
    max_chars: int = SLACK_CHUNK_LIMIT,
) -> list[list[tuple[str, list[dict[str, Any]], str | None]]]:
    """Group units into message chunks respecting both character and block limits."""
    safe_limit = max(max_chars - 60, 100)
    normalized: list[tuple[str, list[dict[str, Any]], str | None]] = []
    for unit_text, unit_blocks, color in units:
        if len(unit_text) <= safe_limit:
            normalized.append((unit_text, unit_blocks, color))
        else:
            for part in _split_oversized_text(unit_text, safe_limit):
                normalized.append(
                    (
                        part,
                        [_rich_text_block([{"type": "rich_text_section", "elements": [_rt_text(part)]}])],
                        color,
                    )
                )

    chunks: list[list[tuple[str, list[dict[str, Any]], str | None]]] = []
    current: list[tuple[str, list[dict[str, Any]], str | None]] = []
    current_len = 0
    current_blocks = 0

    for unit in normalized:
        unit_len = len(unit[0])
        unit_blk_count = len(unit[1])
        sep = 2 if current else 0
        if current and (
            current_len + sep + unit_len > safe_limit
            or current_blocks + unit_blk_count > SLACK_MAX_BLOCKS
        ):
            chunks.append(current)
            current = [unit]
            current_len = unit_len
            current_blocks = unit_blk_count
        else:
            current.append(unit)
            current_len += sep + unit_len
            current_blocks += unit_blk_count

    if current:
        chunks.append(current)
    return chunks


def format_digest_payloads(
    digest: TriageDigest, max_chars: int = SLACK_CHUNK_LIMIT
) -> list[dict[str, Any]]:
    """Format a TriageDigest into Slack Block Kit payloads using native rich_text blocks."""
    units = _build_digest_units(digest)
    total_text = "\n\n".join(u[0] for u in units)
    if len(total_text) <= max_chars and _count_payload_blocks(units) <= SLACK_MAX_BLOCKS:
        return [_pack_payload(units)]

    chunks = _chunk_units(units, max_chars=max_chars)
    total = len(chunks)
    if total == 1:
        return [_pack_payload(chunks[0])]

    date_str = digest.run_at.strftime("%Y-%m-%d")
    payloads: list[dict[str, Any]] = []
    for idx, chunk in enumerate(chunks, start=1):
        banner = f"📬 Inbox Digest — {date_str} ({digest.run_period} Run) (Part {idx}/{total})"
        payloads.append(_pack_payload(chunk, part_banner=banner))
    return payloads


def format_digest_messages(digest: TriageDigest, max_chars: int = SLACK_CHUNK_LIMIT) -> list[str]:
    """Format a TriageDigest into clean plain-text chunks (zero raw markdown asterisks)."""
    return [p["text"] for p in format_digest_payloads(digest, max_chars=max_chars)]


def post_to_slack(
    webhook_url: str, messages: list[str] | list[dict[str, Any]], timeout: int = 15
) -> None:
    """Post one or more Slack payloads/messages sequentially to a Slack incoming webhook."""
    for idx, msg in enumerate(messages, start=1):
        payload = {"text": msg} if isinstance(msg, str) else msg
        resp = requests.post(webhook_url, json=payload, timeout=timeout)
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Slack webhook failed on chunk {idx}/{len(messages)}: HTTP {resp.status_code} - {resp.text}"
            )
        logger.info("Posted Slack digest chunk %d/%d", idx, len(messages))
