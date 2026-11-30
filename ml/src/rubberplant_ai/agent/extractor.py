"""Deterministic fenced `.rp` and `<ACCEPT/>` output extractor (BP.4 §4.2)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

TurnKind = Literal["draft", "repair", "critique", "final_repair"]
ExtractKind = Literal["code", "accept", "extract_error"]

_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_RP_TAGS = frozenset({"rp", "rubberplant"})
_ACCEPT_TOKEN = "<ACCEPT/>"


@dataclass(frozen=True, slots=True)
class _FencedBlock:
    tag: str
    content: str


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    """Result of parsing one raw LLM response."""

    kind: ExtractKind
    source: str | None = None
    error: str | None = None


def _parse_fenced_blocks(text: str) -> tuple[list[_FencedBlock], str | None]:
    """Parse CommonMark-style fenced code blocks; return `(blocks, unclosed_error)`."""
    blocks: list[_FencedBlock] = []
    open_char: str | None = None
    open_len = 0
    open_tag = ""
    body_lines: list[str] = []

    for line in text.split("\n"):
        if open_char is None:
            match = _OPEN_FENCE_RE.match(line)
            if match is None:
                continue
            fence = match.group(1)
            info = match.group(2)
            # CommonMark: backtick info strings cannot contain backticks (avoids inline ```).
            if fence[0] == "`" and "`" in info:
                continue
            info_stripped = info.strip()
            tag = info_stripped.split(None, 1)[0].lower() if info_stripped else ""
            open_char = fence[0]
            open_len = len(fence)
            open_tag = tag
            body_lines = []
        else:
            stripped = line.lstrip(" ")
            leading_spaces = len(line) - len(stripped)
            if leading_spaces <= 3 and stripped.startswith(open_char * open_len):
                rest = stripped.lstrip(open_char)
                if rest.strip(" \t") == "":
                    blocks.append(_FencedBlock(tag=open_tag, content="\n".join(body_lines)))
                    open_char = None
                    open_len = 0
                    open_tag = ""
                    body_lines = []
                    continue
            body_lines.append(line)

    if open_char is not None:
        return blocks, "unclosed fenced code block"
    return blocks, None


def _normalize_extracted_source(content: str) -> str | None:
    cleaned = content.lstrip("\ufeff")
    if not cleaned.strip():
        return None
    return cleaned.rstrip("\n") + "\n"


def extract_response(raw_text: str, *, turn_kind: TurnKind) -> ExtractionResult:
    """Deterministically extract `.rp` code or `<ACCEPT/>` from raw model text."""
    normalized = raw_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks, fence_error = _parse_fenced_blocks(normalized)
    if fence_error is not None:
        return ExtractionResult(kind="extract_error", error=fence_error)

    rp_blocks = [b for b in blocks if b.tag in _RP_TAGS]
    if rp_blocks:
        chosen = _normalize_extracted_source(rp_blocks[-1].content)
        if chosen is None:
            return ExtractionResult(kind="extract_error", error="selected ```rp block is empty")
        return ExtractionResult(kind="code", source=chosen)

    if len(blocks) == 1 and blocks[0].tag == "":
        chosen = _normalize_extracted_source(blocks[0].content)
        if chosen is None:
            return ExtractionResult(kind="extract_error", error="fenced code block is empty")
        return ExtractionResult(kind="code", source=chosen)

    if len(blocks) > 0:
        if all(b.tag == "" for b in blocks):
            return ExtractionResult(
                kind="extract_error",
                error=(
                    f"ambiguous response: found {len(blocks)} untagged fenced blocks; "
                    "expected ```rp"
                ),
            )
        tags = ", ".join(repr(b.tag or "<untagged>") for b in blocks)
        return ExtractionResult(
            kind="extract_error",
            error=f"no ```rp fenced block found (saw fenced block tags: {tags})",
        )

    non_empty_lines = [ln.strip() for ln in normalized.split("\n") if ln.strip()]
    if non_empty_lines and non_empty_lines[-1] == _ACCEPT_TOKEN:
        if turn_kind == "critique":
            return ExtractionResult(kind="accept")
        return ExtractionResult(
            kind="extract_error",
            error=f"{_ACCEPT_TOKEN} is only allowed on critique turns, not {turn_kind!r}",
        )

    if not non_empty_lines:
        return ExtractionResult(
            kind="extract_error",
            error="empty model output; expected a fenced ```rp code block",
        )
    return ExtractionResult(
        kind="extract_error",
        error="expected a fenced ```rp code block"
        + (" or standalone <ACCEPT/> on the final line" if turn_kind == "critique" else ""),
    )


__all__ = [
    "ExtractKind",
    "ExtractionResult",
    "TurnKind",
    "extract_response",
]
