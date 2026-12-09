"""Slack digest formatting (Block Kit + mrkdwn) and Incoming Webhook delivery."""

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
    deadline_part = f"  `⏰ {_escape_slack(item.deadline)}`" if item.deadline else ""
    summary = _escape_slack(item.summary)
    lines = [
        f"{prefix}*{subject}*{deadline_part}",
        f"From: *{sender}* · `[{item.email.account_label}]`",
    ]
    if summary:
        lines.append(summary)
    if item.next_step:
        lines.append(f"> 👉 *Next:* {_escape_slack(item.next_step)}")
    return "\n".join(lines)


def _format_compact_item(item: ClassifiedEmail) -> str:
    """Format an Optional/FYI or Filtered email as a tight single-line bullet."""
    sender = _escape_slack(_clean_sender(item.email.sender))
    subject = _escape_slack(item.email.subject) or "(No subject)"
    summary = _escape_slack(item.summary)
    if summary and summary.lower() != subject.lower():
        return f"• *{sender}* `[{item.email.account_label}]` — *{subject}*: {summary}"
    return f"• *{sender}* `[{item.email.account_label}]` — {subject}"


def _section_block(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _context_block(text: str) -> dict[str, Any]:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}


def _header_block(text: str) -> dict[str, Any]:
    # Slack header plain_text limit is 150 chars
    clean = _strip_mrkdwn_stars(text)[:150]
    return {"type": "header", "text": {"type": "plain_text", "text": clean, "emoji": True}}


def _divider_block() -> dict[str, Any]:
    return {"type": "divider"}


def _build_digest_units(digest: TriageDigest) -> list[tuple[str, list[dict[str, Any]]]]:
    """Build logical (text, blocks) units that stay together unless split for size."""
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
    units: list[tuple[str, list[dict[str, Any]]]] = [
        (
            f"{title}\n{stats_line}",
            [_header_block(title), _context_block(stats_line), _divider_block()],
        )
    ]

    if digest.account_errors:
        err_lines = [
            f"⚠️ *Account Fetch Error (`[{acct}]`):* {_escape_slack(err)}"
            for acct, err in digest.account_errors.items()
        ]
        err_text = "\n".join(err_lines)
        units.append((err_text, [_section_block(err_text), _divider_block()]))

    if not actionable and not opportunities and not optional and not digest.account_errors:
        clear_text = f"✅ All clear! Filtered {digest.filtered_count} low-priority/noise emails."
        units.append((clear_text, [_section_block(clear_text)]))
        return units

    if actionable:
        heading = "*🔴 Actionable (Immediate)*"
        units.append((heading, [_section_block(heading)]))
        for idx, item in enumerate(actionable, start=1):
            card = _format_card_item(item, index=idx)
            units.append((card, [_section_block(card)]))
        units.append(("", [_divider_block()]))

    if opportunities:
        heading = "*✨ Good Opportunities*"
        units.append((heading, [_section_block(heading)]))
        for idx, item in enumerate(opportunities, start=1):
            card = _format_card_item(item, index=idx)
            units.append((card, [_section_block(card)]))
        units.append(("", [_divider_block()]))

    if optional:
        heading = f"*📌 Optional / FYI ({len(optional)})*"
        units.append((heading, [_section_block(heading)]))
        # Group compact FYI lines into scannable batches (~8 items per block)
        batch: list[str] = []
        batch_len = 0
        for item in optional:
            line = _format_compact_item(item)
            if batch and (len(batch) >= 8 or batch_len + len(line) + 1 > SLACK_SECTION_TEXT_LIMIT):
                batch_text = "\n".join(batch)
                units.append((batch_text, [_section_block(batch_text)]))
                batch = [line]
                batch_len = len(line)
            else:
                batch.append(line)
                batch_len += len(line) + (1 if len(batch) > 1 else 0)
        if batch:
            batch_text = "\n".join(batch)
            units.append((batch_text, [_section_block(batch_text)]))
        units.append(("", [_divider_block()]))

    if digest.filtered_items:
        heading = f"*🔇 Filtered / Low-Priority ({digest.filtered_count})*"
        units.append((heading, [_section_block(heading)]))
        for item in digest.filtered_items:
            line = _format_compact_item(item)
            units.append((line, [_section_block(line)]))
    else:
        footer = f"_Filtered {digest.filtered_count} low-priority/noise emails._"
        units.append((footer, [_context_block(footer)]))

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


def _chunk_units(
    units: list[tuple[str, list[dict[str, Any]]]],
    *,
    max_chars: int,
    max_blocks: int = SLACK_MAX_BLOCKS,
) -> list[dict[str, Any]]:
    """Pack logical units into Slack webhook payloads respecting char and block limits."""
    # Expand any unit whose text exceeds max_chars into smaller text/section units
    expanded: list[tuple[str, list[dict[str, Any]]]] = []
    for text, blocks in units:
        if len(text) > max_chars:
            for sub_text in _split_oversized_text(text, max_chars=max_chars):
                expanded.append((sub_text, [_section_block(sub_text)]))
        else:
            expanded.append((text, blocks))

    chunks: list[tuple[list[str], list[dict[str, Any]]]] = []
    cur_texts: list[str] = []
    cur_blocks: list[dict[str, Any]] = []
    cur_len = 0

    for text, blocks in expanded:
        sep_len = 2 if (cur_texts and text) else 0
        would_exceed_chars = bool(cur_texts) and text and (cur_len + sep_len + len(text) > max_chars)
        would_exceed_blocks = bool(cur_blocks) and (len(cur_blocks) + len(blocks) > max_blocks)
        if would_exceed_chars or would_exceed_blocks:
            # Strip trailing divider when splitting
            if cur_blocks and cur_blocks[-1].get("type") == "divider":
                cur_blocks.pop()
            chunks.append((cur_texts, cur_blocks))
            cur_texts = [text] if text else []
            cur_blocks = list(blocks)
            cur_len = len(text)
        else:
            if text:
                cur_texts.append(text)
                cur_len += sep_len + len(text)
            cur_blocks.extend(blocks)

    if cur_texts or cur_blocks:
        if cur_blocks and cur_blocks[-1].get("type") == "divider":
            cur_blocks.pop()
        chunks.append((cur_texts, cur_blocks))

    total = len(chunks)
    payloads: list[dict[str, Any]] = []
    for idx, (texts, blocks) in enumerate(chunks, start=1):
        combined_text = "\n\n".join(texts)
        chunk_blocks = list(blocks)
        if total > 1:
            part_label = f"_(Part {idx}/{total})_"
            combined_text = f"{combined_text}\n\n{part_label}"
            if len(chunk_blocks) < 50:
                chunk_blocks.append(_context_block(part_label))
        payloads.append({"text": combined_text, "blocks": chunk_blocks})

    return payloads


def format_digest_payloads(
    digest: TriageDigest,
    *,
    max_chars: int = SLACK_CHUNK_LIMIT,
) -> list[dict[str, Any]]:
    """Format a TriageDigest into one or more Slack Block Kit webhook payloads."""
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
