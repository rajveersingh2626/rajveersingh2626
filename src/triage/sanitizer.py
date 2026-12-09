"""Email body sanitization: HTML stripping, reply/signature removal, and truncation."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser


class _HTMLTextExtractor(HTMLParser):
    """Extract visible text from HTML while ignoring script and style blocks."""

    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in {"script", "style", "head"}:
            self._skip_depth += 1
        elif tag_lower in {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"}:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "head"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        return "".join(self._chunks)


_REPLY_BOUNDARY_RE = re.compile(
    r"(?im)^(?:"
    r"On .+wrote:\s*$|"
    r"-{2,}\s*Original Message\s*-{2,}\s*$|"
    r"From:\s+.+$"
    r")"
)
_SIGNATURE_RE = re.compile(
    r"(?im)^(?:"
    r"--\s*$|"
    r"Sent from my (?:iPhone|iPad|Android|Pixel|Galaxy).*$|"
    r"Get Outlook for .*$"
    r")"
)


def strip_html(raw_html: str) -> str:
    """Convert HTML content into plain text."""
    parser = _HTMLTextExtractor()
    parser.feed(raw_html)
    parser.close()
    return html.unescape(parser.get_text())


def sanitize_body(
    raw_text: str,
    *,
    is_html: bool = False,
    max_chars: int = 1500,
) -> str:
    """Strip HTML, quoted reply history, and signatures, then truncate safely."""
    text = strip_html(raw_text) if is_html else raw_text

    # Remove quoted reply lines starting with '>'
    lines = [line for line in text.splitlines() if not line.lstrip().startswith(">")]
    cleaned_lines: list[str] = []

    for line in lines:
        if _REPLY_BOUNDARY_RE.match(line.strip()) or _SIGNATURE_RE.match(line.strip()):
            break
        cleaned_lines.append(line)

    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines))
    collapsed = re.sub(r"[ \t]{2,}", " ", collapsed).strip()

    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max(0, max_chars - 3)].rstrip() + "..."
