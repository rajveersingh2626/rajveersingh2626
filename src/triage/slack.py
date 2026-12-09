"""Slack digest formatting and Incoming Webhook delivery."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .models import ClassificationTag, ClassifiedEmail, TriageDigest

SLACK_CHUNK_LIMIT = 3500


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


def _format_actionable_or_opportunity(item: ClassifiedEmail) -> str:
    deadline_part = f" *(Deadline: {_escape_slack(item.deadline)})*" if item.deadline else ""
    next_step_part = f"\n  _Next step:_ {_escape_slack(item.next_step)}" if item.next_step else ""
    return (
        f"• `[{item.email.account_label}]` *{_escape_slack(item.email.sender)}* — "
        f"{_escape_slack(item.email.subject)}{deadline_part}\n"
        f"  {_escape_slack(item.summary)}{next_step_part}"
    )


def format_digest_messages(digest: TriageDigest, *, max_chars: int = SLACK_CHUNK_LIMIT) -> list[str]:
    """Format a TriageDigest into one or more Slack Markdown messages."""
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
    header = (
        f"{title}\n"
        f"🔴 Actionable: *{len(actionable)}* | "
        f"✨ Opportunities: *{len(opportunities)}* | "
        f"📌 Optional: *{len(optional)}* | "
        f"🔇 Filtered: *{digest.filtered_count}*"
    )

    blocks: list[str] = [header]

    if digest.account_errors:
        err_lines = [f"⚠️ *Account Fetch Error (`[{acct}]`):* {err}" for acct, err in digest.account_errors.items()]
        blocks.append("\n".join(err_lines))

    if not actionable and not opportunities and not optional:
        if not digest.account_errors:
            blocks.append(f"✅ All clear! Filtered {digest.filtered_count} low-priority/noise emails.")
            return ["\n\n".join(blocks)]

    if actionable:
        lines = ["*🔴 Actionable (Immediate)*"]
        lines.extend(_format_actionable_or_opportunity(item) for item in actionable)
        blocks.append("\n".join(lines))

    if opportunities:
        lines = ["*✨ Good Opportunities*"]
        lines.extend(_format_actionable_or_opportunity(item) for item in opportunities)
        blocks.append("\n".join(lines))

    if optional:
        lines = ["*📌 Optional / FYI*"]
        lines.extend(_format_actionable_or_opportunity(item) for item in optional)
        blocks.append("\n".join(lines))

    if digest.filtered_items:
        lines = [f"*🔇 Filtered / Low-Priority ({digest.filtered_count})*"]
        lines.extend(
            f"• `[{item.email.account_label}]` {_escape_slack(item.email.sender)} — {_escape_slack(item.email.subject)}"
            for item in digest.filtered_items
        )
        blocks.append("\n".join(lines))
    else:
        blocks.append(f"_Filtered {digest.filtered_count} low-priority/noise emails._")

    return _chunk_blocks(blocks, max_chars=max_chars)


def _chunk_blocks(blocks: list[str], *, max_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for block in blocks:
        for sub_block in _split_oversized_block(block, max_chars=max_chars):
            sep_len = 2 if current else 0
            if current and current_len + sep_len + len(sub_block) > max_chars:
                chunks.append("\n\n".join(current))
                current = [sub_block]
                current_len = len(sub_block)
            else:
                current.append(sub_block)
                current_len += sep_len + len(sub_block)

    if current:
        chunks.append("\n\n".join(current))

    if len(chunks) > 1:
        total = len(chunks)
        chunks = [f"{chunk}\n\n_(Part {idx}/{total})_" for idx, chunk in enumerate(chunks, start=1)]

    return chunks


def _split_oversized_block(block: str, *, max_chars: int) -> list[str]:
    if len(block) <= max_chars:
        return [block]
    parts: list[str] = []
    current_lines: list[str] = []
    current_len = 0
    for line in block.splitlines():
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


def post_to_slack(webhook_url: str, messages: list[str], *, timeout: int = 15) -> None:
    """Post formatted digest chunks to a Slack Incoming Webhook."""
    if not webhook_url:
        raise ValueError("SLACK_WEBHOOK_URL is not configured.")

    for text in messages:
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps({"text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"Slack webhook returned HTTP {resp.status}")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Failed to post to Slack webhook: {type(exc).__name__}") from exc
