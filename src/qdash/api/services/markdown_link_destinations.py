"""Drop invisible Unicode format characters from the link destinations of Markdown text.

Models sometimes put a format character (category ``Cf``, such as U+200C) in a link destination,
which turns a root-relative ``/task-results/...`` into a broken relative URL. Only destinations
change: link text, titles, prose, code spans, and fenced and indented code are kept as written.

The scanner follows CommonMark closely enough for model reports: fences indented by at most
three spaces, also inside nested block quotes and list items, which end an unclosed fence when
they end; indented code that cannot interrupt a paragraph; backslash escapes, code spans,
destinations in angle brackets or bare with balanced parentheses, and reference definitions
whose destination or title may sit on the next line.
"""

from __future__ import annotations

import re
import string
import unicodedata
from typing import NamedTuple

_QUOTE_MARKER = re.compile(r" {0,3}> ?")
_LIST_MARKER = re.compile(r" {0,3}(?:[-*+]|\d{1,9}[.)])(?=[ \t]|$)")
_THEMATIC_BREAK = re.compile(r" {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_FENCE_OPEN = re.compile(r" {0,3}(`{3,}|~{3,})")
_FENCE_CLOSE = re.compile(r" {0,3}(`{3,}|~{3,})[ \t]*$")
_INDENTED_CODE = re.compile(r"(?: {4}| {0,3}\t)")
# Single-line blocks after which an indented line opens code: ATX headings, thematic breaks.
_CLOSED_BLOCK = re.compile(r" {0,3}(?:#{1,6}(?:[ \t]|$)|([-*_])(?:[ \t]*\1){2,}[ \t]*$)")
_REFERENCE_LABEL = re.compile(r" {0,3}\[(?:[^\\\[\]\n]|\\.)+\]:")
_BLANK_LINE = re.compile(r"\n[ \t]*\n")
_ESCAPABLE = frozenset(string.punctuation)
_TITLE_CLOSERS = {'"': '"', "'": "'", "(": ")"}
# As in the CommonMark reference parser; it also keeps a run of unclosed `[a](` linear.
_MAX_PAREN_DEPTH = 32


def _has_format_chars(text: str) -> bool:
    return any(unicodedata.category(char) == "Cf" for char in text)


def _without_format_chars(text: str) -> str:
    return "".join(char for char in text if unicodedata.category(char) != "Cf")


def _is_escape(text: str, at: int) -> bool:
    return text[at] == "\\" and at + 1 < len(text) and text[at + 1] in _ESCAPABLE


def _skip_whitespace(text: str, at: int) -> int:
    """Skip spaces and tabs, with at most one line ending among them."""
    newline = False
    while at < len(text):
        if text[at] in " \t":
            at += 1
        elif text[at] == "\n" and not newline:
            newline = True
            at += 1
        else:
            break
    return at


def _destination(text: str, at: int) -> tuple[int, int, int] | None:
    """The destination at ``at`` as ``(start, end, after)``, its brackets excluded."""
    if text.startswith("<", at):
        index = at + 1
        while index < len(text):
            if _is_escape(text, index):
                index += 2
            elif text[index] == ">":
                return at + 1, index, index + 1
            elif text[index] in "<\n":
                return None
            else:
                index += 1
        return None
    index = at
    depth = 0
    while index < len(text):
        char = text[index]
        if _is_escape(text, index):
            index += 2
            continue
        if char.isascii() and (char.isspace() or not char.isprintable()):
            break
        if char == "(":
            depth += 1
            if depth > _MAX_PAREN_DEPTH:
                return None
        elif char == ")":
            if depth == 0:
                break
            depth -= 1
        index += 1
    if depth != 0 or index == at:
        return None
    return at, index, index


def _is_escaped(text: str, at: int) -> bool:
    """Whether the character at ``at`` follows an odd run of backslashes."""
    start = at
    while start > 0 and text[start - 1] == "\\":
        start -= 1
    return (at - start) % 2 == 1


def _title_end(text: str, at: int) -> int | None:
    """The index after the link title opening at ``at``, or None when there is none."""
    closer = _TITLE_CLOSERS.get(text[at : at + 1])
    if closer is None:
        return None
    blank = _BLANK_LINE.search(text, at)
    stop = blank.start() if blank else len(text)
    index = at + 1
    while True:
        close = text.find(closer, index, stop)
        if close < 0:
            return None
        # A parenthesized title cannot contain an unescaped opening parenthesis.
        if closer == ")":
            opening = text.find("(", index, close)
            if opening >= 0 and not _is_escaped(text, opening):
                return None
            if opening >= 0:
                index = opening + 1
                continue
        if not _is_escaped(text, close):
            return close + 1
        index = close + 1


def _inline_link(text: str, at: int) -> tuple[int, int, int] | None:
    """The destination of the ``(destination "title")`` part opening at ``at``."""
    found = _destination(text, _skip_whitespace(text, at + 1))
    if found is None:
        return None
    start, end, index = found
    index = _skip_whitespace(text, index)
    title = _title_end(text, index)
    if title is not None:
        index = _skip_whitespace(text, title)
    if not text.startswith(")", index):
        return None
    return start, end, index + 1


def _line_end(text: str, at: int) -> int:
    end = text.find("\n", at)
    return len(text) if end < 0 else end


def _reference_definition(text: str, at: int) -> tuple[int, int, int] | None:
    """A reference definition starting the line at ``at``: its destination, and its end."""
    label = _REFERENCE_LABEL.match(text, at)
    if label is None:
        return None
    found = _destination(text, _skip_whitespace(text, label.end()))
    if found is None:
        return None
    start, end, index = found
    line_end = _line_end(text, index)
    if text[index:line_end].strip(" \t") == "":
        # The title may sit on the next line; without one there, the definition ends here.
        title = _title_end(text, _skip_whitespace(text, index))
        if title is None or text[title : _line_end(text, title)].strip(" \t"):
            return start, end, line_end
        return start, end, _line_end(text, title)
    title = _title_end(text, _skip_whitespace(text, index))
    if title is None or text[title : _line_end(text, title)].strip(" \t"):
        return None
    return start, end, _line_end(text, title)


def _code_span_end(text: str, at: int, run: int) -> int | None:
    """The end of the code span whose opening run of ``run`` backticks is at ``at``."""
    blank = _BLANK_LINE.search(text, at)
    stop = blank.start() if blank else len(text)
    index = at + run
    while True:
        tick = text.find("`", index, stop)
        if tick < 0:
            return None
        close = tick
        while close < stop and text[close] == "`":
            close += 1
        if close - tick == run:
            return close
        index = close


def _definitions(text: str) -> dict[int, tuple[int, int, int]]:
    """Reference definitions by start, found where a paragraph could start."""
    found: dict[int, tuple[int, int, int]] = {}
    at = 0
    may_start = True
    while at <= len(text):
        definition = _reference_definition(text, at) if may_start else None
        if definition is not None:
            found[at] = definition
            at = definition[2] + 1
            continue
        end = _line_end(text, at)
        may_start = text[at:end].strip(" \t") == ""
        at = end + 1
    return found


def _destinations(text: str) -> list[tuple[int, int]]:
    """The destination spans of the links and reference definitions in a run of prose."""
    definitions = _definitions(text)
    spans: list[tuple[int, int]] = []
    brackets = 0
    at = 0
    while at < len(text):
        definition = definitions.get(at)
        if definition is not None:
            spans.append(definition[:2])
            brackets = 0
            at = definition[2]
            continue
        char = text[at]
        if _is_escape(text, at):
            at += 2
        elif char == "`":
            run = 1
            while text.startswith("`", at + run):
                run += 1
            at = _code_span_end(text, at, run) or at + run
        elif char == "[":
            brackets += 1
            at += 1
        elif char == "]" and brackets > 0:
            brackets -= 1
            link = _inline_link(text, at + 1) if text.startswith("(", at + 1) else None
            if link is None:
                at += 1
            else:
                spans.append(link[:2])
                at = link[2]
        else:
            if _BLANK_LINE.match(text, at):
                brackets = 0
            at += 1
    return spans


def _clean_prose(text: str) -> str:
    parts: list[str] = []
    last = 0
    for start, end in _destinations(text):
        parts.append(text[last:start])
        parts.append(_without_format_chars(text[start:end]))
        last = end
    parts.append(text[last:])
    return "".join(parts)


class _Container(NamedTuple):
    """An open block quote, or a list item and the indent of its content."""

    quote: bool
    indent: int = 0


class _Fence(NamedTuple):
    """An open fence: its marker, and how many enclosing containers its lines must continue."""

    marker: str
    depth: int


def _continued(line: str, containers: list[_Container]) -> tuple[int, int]:
    """How many of the open containers the line continues, and where the rest of it starts."""
    at = 0
    for count, container in enumerate(containers):
        if container.quote:
            quote = _QUOTE_MARKER.match(line, at)
            if quote is None:
                return count, at
            at = quote.end()
            continue
        rest = line[at:]
        if rest.strip(" \t") == "":
            continue
        if len(rest) - len(rest.lstrip(" ")) < container.indent:
            return count, at
        at += container.indent
    return len(containers), at


def _opened(line: str, at: int) -> tuple[list[_Container], int]:
    """The block quotes and list items opening at ``at``, and where their content starts."""
    opened: list[_Container] = []
    while not _THEMATIC_BREAK.match(line, at):
        quote = _QUOTE_MARKER.match(line, at)
        if quote is not None:
            opened.append(_Container(quote=True))
            at = quote.end()
            continue
        marker = _LIST_MARKER.match(line, at)
        if marker is None:
            break
        after = marker.end()
        spaces = len(line) - after - len(line[after:].lstrip(" "))
        # Five or more spaces after the marker start indented code one space in, and so does
        # a tab; an empty item's content starts one space in as well.
        if spaces == 0 or spaces > 4 or line[after:].strip(" \t") == "":
            spaces = 1
        opened.append(_Container(quote=False, indent=after - at + spaces))
        at = min(after + spaces, len(line))
    return opened, at


def _starts_block(rest: str) -> bool:
    """Whether a line's rest starts a block, so it cannot lazily continue a paragraph."""
    return any(
        pattern.match(rest) is not None
        for pattern in (_QUOTE_MARKER, _LIST_MARKER, _FENCE_OPEN, _CLOSED_BLOCK)
    )


def _fence_marker(rest: str) -> str | None:
    opened = _FENCE_OPEN.match(rest)
    if opened is None:
        return None
    marker = str(opened[1])
    # A backtick fence's info string cannot contain a backtick.
    if marker[0] == "`" and "`" in rest[opened.end() :]:
        return None
    return marker


def _closes_fence(rest: str, fence: _Fence) -> bool:
    close = _FENCE_CLOSE.match(rest)
    if close is None:
        return False
    marker = str(close[1])
    return marker[0] == fence.marker[0] and len(marker) >= len(fence.marker)


def sanitize_link_destinations(markdown: str) -> str:
    """Drop Unicode format characters from link destinations, keeping everything else."""
    if not _has_format_chars(markdown):
        return markdown
    output: list[str] = []
    prose: list[str] = []
    containers: list[_Container] = []
    fence: _Fence | None = None
    indented = False
    opens_code = True
    in_paragraph = False

    def flush() -> None:
        if prose:
            output.append(_clean_prose("\n".join(prose)))
            prose.clear()

    for line in markdown.split("\n"):
        matched, at = _continued(line, containers)
        rest = line[at:]
        blank = rest.strip(" \t") == ""
        if fence is not None:
            if matched >= fence.depth:
                output.append(line)
                if _closes_fence(rest, fence):
                    fence = None
                    opens_code = True
                continue
            # A block quote or list item around the fence ended, and the fence with it.
            fence = None
            opens_code = True
        if matched < len(containers):
            if in_paragraph and not blank and not _starts_block(rest):
                # A lazy paragraph continuation keeps every container open.
                prose.append(line)
                continue
            del containers[matched:]
        opened, at = _opened(line, at)
        if opened:
            containers.extend(opened)
            opens_code = True
            indented = False
            in_paragraph = False
        rest = line[at:]
        blank = rest.strip(" \t") == ""
        if _INDENTED_CODE.match(rest) and not blank and (opens_code or indented):
            flush()
            output.append(line)
            indented = True
            in_paragraph = False
            continue
        if not blank:
            indented = False
        marker = _fence_marker(rest)
        if marker is not None:
            flush()
            output.append(line)
            fence = _Fence(marker, len(containers))
            in_paragraph = False
            continue
        prose.append(line)
        in_paragraph = not blank and _CLOSED_BLOCK.match(rest) is None
        opens_code = blank or not in_paragraph
    flush()
    return "\n".join(output)
