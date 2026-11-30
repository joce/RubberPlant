"""Top-level prelude scanner, `let` numeric-literal parser, and span rewriter for `.rp`."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass

RP_KEYWORDS: frozenset[str] = frozenset(
    {
        "settings",
        "let",
        "fn",
        "include",
        "ignore",
        "consider",
        "axiom",
        "module",
        "as",
        "when",
        "else",
        "weight",
        "at",
        "empty",
    }
)

RP_SETTINGS: frozenset[str] = frozenset(
    {
        "derivations",
        "angle",
        "step",
        "width",
        "taper",
        "tropism",
        "elasticity",
        "time",
        "width_scale",
    }
)

RP_BUILTINS: frozenset[str] = frozenset(
    {
        "sin",
        "cos",
        "tan",
        "asin",
        "acos",
        "atan",
        "atan2",
        "sqrt",
        "exp",
        "log",
        "abs",
        "floor",
        "ceil",
        "round",
        "min",
        "max",
        "clamp",
        "lerp",
        "smoothstep",
    }
)

RP_RESERVED_NAMES: frozenset[str] = RP_KEYWORDS | RP_SETTINGS | RP_BUILTINS

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER_RE = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+\-\u2212]?[0-9]+)?")
_PRELUDE_KEYWORDS = frozenset(
    {"settings", "let", "fn", "include", "ignore", "consider", "axiom"}
)
_WEIGHT_RE = re.compile(r"\bweight\b")
_RANGE_TAG_RE = re.compile(r"@range\b", re.IGNORECASE)


class RpSyntaxScanError(ValueError):
    """Raised when `.rp` prelude scanning encounters malformed comments, strings, or `let`s."""


@dataclass(frozen=True, slots=True)
class LetDeclaration:
    """One top-level `let name = expr;` declaration in the `.rp` prelude."""

    name: str
    value: float | None
    is_numeric_literal: bool
    value_span: tuple[int, int] | None
    line: int


@dataclass(frozen=True, slots=True)
class IncludeDecl:
    """One top-level `include Name = "path";` declaration in the `.rp` prelude."""

    name: str
    path: str
    line: int


def is_valid_rp_let_ident(name: str) -> bool:
    """Return True iff `name` is a valid non-reserved ASCII `.rp` identifier for `let`."""
    if not name or name == "_" or _IDENT_RE.fullmatch(name) is None:
        return False
    return name not in RP_RESERVED_NAMES


def _line_at(source: str, pos: int) -> int:
    return source.count("\n", 0, pos) + 1


def _skip_comment(source: str, pos: int) -> int:
    """Skip a nested `(* ... *)` comment starting at `pos`."""
    n = len(source)
    start = pos
    pos += 2
    depth = 1
    while pos < n and depth > 0:
        two = source[pos : pos + 2]
        if two == "(*":
            depth += 1
            pos += 2
        elif two == "*)":
            depth -= 1
            pos += 2
        else:
            pos += 1
    if depth != 0:
        raise RpSyntaxScanError(f"unterminated comment starting at line {_line_at(source, start)}")
    return pos


def _skip_trivia(source: str, pos: int) -> int:
    """Skip whitespace and nested `(* ... *)` comments starting at `pos`."""
    n = len(source)
    while pos < n:
        ch = source[pos]
        if ch in " \t\n\r":
            pos += 1
        elif source[pos : pos + 2] == "(*":
            pos = _skip_comment(source, pos)
        else:
            break
    return pos


def _read_string_literal(source: str, pos: int) -> tuple[str, int]:
    """Read a double-quoted `.rp` string literal starting at `pos`."""
    n = len(source)
    if pos >= n or source[pos] != '"':
        raise RpSyntaxScanError(f"expected string literal at line {_line_at(source, pos)}")
    start = pos
    pos += 1
    chars: list[str] = []
    while pos < n:
        ch = source[pos]
        if ch == '"':
            if not chars:
                raise RpSyntaxScanError(
                    f"empty include string literal at line {_line_at(source, start)}"
                )
            return "".join(chars), pos + 1
        if ch in "\n\r\0":
            raise RpSyntaxScanError(
                f"invalid character in string literal at line {_line_at(source, start)}"
            )
        chars.append(ch)
        pos += 1
    raise RpSyntaxScanError(f"unterminated string literal at line {_line_at(source, start)}")


def _skip_until_semicolon(source: str, pos: int) -> int:
    """Advance past `;`, skipping nested comments and string literals."""
    n = len(source)
    while pos < n:
        ch = source[pos]
        if ch == ";":
            return pos + 1
        if source[pos : pos + 2] == "(*":
            pos = _skip_comment(source, pos)
        elif ch == '"':
            _, pos = _read_string_literal(source, pos)
        else:
            pos += 1
    raise RpSyntaxScanError(f"expected ';' before end of file (line {_line_at(source, pos)})")


def _skip_braced_block(source: str, pos: int) -> int:
    """Advance past `{ ... }`, skipping nested comments."""
    n = len(source)
    if pos >= n or source[pos] != "{":
        raise RpSyntaxScanError(f"expected '{{' at line {_line_at(source, pos)}")
    start = pos
    pos += 1
    depth = 1
    while pos < n and depth > 0:
        ch = source[pos]
        if source[pos : pos + 2] == "(*":
            pos = _skip_comment(source, pos)
        elif ch == "{":
            depth += 1
            pos += 1
        elif ch == "}":
            depth -= 1
            pos += 1
        else:
            pos += 1
    if depth != 0:
        raise RpSyntaxScanError(f"unterminated '{{' block at line {_line_at(source, start)}")
    return pos


def _parse_numeric_literal_rhs(
    source: str, rhs_start: int, stmt_line: int
) -> tuple[bool, float | None, tuple[int, int] | None, int]:
    """Parse a `let` RHS up to `;` and classify whether it is a single numeric literal."""
    n = len(source)
    pos = rhs_start
    tokens: list[tuple[str, int, int]] = []

    while pos < n:
        pos = _skip_trivia(source, pos)
        if pos >= n:
            raise RpSyntaxScanError(f"unterminated `let` declaration at line {stmt_line}")
        ch = source[pos]
        if ch == ";":
            semicolon_end = pos + 1
            break
        if ch == '"':
            raise RpSyntaxScanError(f"unexpected string in `let` at line {_line_at(source, pos)}")
        if ch in ("-", "\u2212"):
            tokens.append(("-", pos, pos + 1))
            pos += 1
            continue
        num_m = _NUMBER_RE.match(source, pos)
        if num_m is not None:
            tokens.append(("NUM", pos, num_m.end()))
            pos = num_m.end()
            continue
        tokens.append(("OTHER", pos, pos + 1))
        pos += 1
    else:
        raise RpSyntaxScanError(f"unterminated `let` declaration at line {stmt_line}")

    if len(tokens) == 1 and tokens[0][0] == "NUM":
        s_idx, e_idx = tokens[0][1], tokens[0][2]
        raw = source[s_idx:e_idx].replace("\u2212", "-")
        val = float(raw)
        if not math.isfinite(val):
            return False, None, None, semicolon_end
        return True, 0.0 if val == 0.0 else val, (s_idx, e_idx), semicolon_end

    if len(tokens) == 2 and tokens[0][0] == "-" and tokens[1][0] == "NUM":
        s_idx, e_idx = tokens[0][1], tokens[1][2]
        raw_num = source[tokens[1][1] : tokens[1][2]].replace("\u2212", "-")
        val = -float(raw_num)
        if not math.isfinite(val):
            return False, None, None, semicolon_end
        return True, 0.0 if val == 0.0 else val, (s_idx, e_idx), semicolon_end

    return False, None, None, semicolon_end


def scan_prelude(source: str) -> tuple[dict[str, LetDeclaration], list[IncludeDecl]]:
    """Scan the `.rp` prelude, extracting top-level `let`s and `include` declarations."""
    n = len(source)
    pos = 0
    lets: dict[str, LetDeclaration] = {}
    includes: list[IncludeDecl] = []

    while pos < n:
        pos = _skip_trivia(source, pos)
        if pos >= n:
            break

        ident_m = _IDENT_RE.match(source, pos)
        if ident_m is None:
            # Reached the first rule head (symbol/wildcard/etc.).
            break

        kw = ident_m.group(0)
        if kw not in _PRELUDE_KEYWORDS:
            # Reached the first rule head.
            break

        stmt_line = _line_at(source, pos)
        pos = _skip_trivia(source, ident_m.end())

        if kw == "settings":
            pos = _skip_braced_block(source, pos)
            continue

        if kw == "let":
            name_m = _IDENT_RE.match(source, pos)
            if name_m is None:
                raise RpSyntaxScanError(f"expected identifier after `let` at line {stmt_line}")
            let_name = name_m.group(0)
            if let_name in lets:
                raise RpSyntaxScanError(
                    f"duplicate `let` declaration `{let_name}` at line {stmt_line}"
                )
            pos = _skip_trivia(source, name_m.end())
            if pos >= n or source[pos] != "=":
                raise RpSyntaxScanError(
                    f"expected `=` after `let {let_name}` at line {stmt_line}"
                )
            is_lit, val, span, pos = _parse_numeric_literal_rhs(source, pos + 1, stmt_line)
            lets[let_name] = LetDeclaration(
                name=let_name,
                value=val,
                is_numeric_literal=is_lit,
                value_span=span,
                line=stmt_line,
            )
            continue

        if kw == "include":
            inc_name_m = _IDENT_RE.match(source, pos)
            if inc_name_m is not None:
                inc_name = inc_name_m.group(0)
                pos = _skip_trivia(source, inc_name_m.end())
            elif pos < n:
                inc_name = source[pos]
                pos = _skip_trivia(source, pos + 1)
            else:
                raise RpSyntaxScanError(
                    f"expected surface name after `include` at line {stmt_line}"
                )
            if pos >= n or source[pos] != "=":
                raise RpSyntaxScanError(
                    f"expected `=` after `include {inc_name}` at line {stmt_line}"
                )
            pos = _skip_trivia(source, pos + 1)
            inc_path, pos = _read_string_literal(source, pos)
            pos = _skip_trivia(source, pos)
            if pos >= n or source[pos] != ";":
                raise RpSyntaxScanError(
                    f"expected `;` after `include {inc_name}` at line {stmt_line}"
                )
            pos += 1
            includes.append(IncludeDecl(name=inc_name, path=inc_path, line=stmt_line))
            continue

        # `fn`, `ignore`, `consider`, `axiom`: advance cleanly past terminating `;`.
        pos = _skip_until_semicolon(source, pos)

    return lets, includes


def parse_top_level_lets(source: str) -> dict[str, LetDeclaration]:
    """Return top-level `let` declarations indexed by identifier."""
    lets, _ = scan_prelude(source)
    return lets


def parse_includes(source: str) -> list[IncludeDecl]:
    """Return top-level `include` declarations in source order."""
    _, includes = scan_prelude(source)
    return includes


def format_rp_float(value: float) -> str:
    """Format a finite float as a clean ASCII `.rp` numeric literal."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"expected numeric value, got {type(value).__name__}")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"expected finite float, got {value!r}")
    if f == 0.0:
        return "0"
    return repr(f)


def rewrite_let_values(source: str, overrides: Mapping[str, float]) -> str:
    """Replace numeric-literal `let` values in-place while preserving formatting & comments."""
    if not overrides:
        return source

    lets = parse_top_level_lets(source)
    edits: list[tuple[int, int, str]] = []
    for name, raw_val in overrides.items():
        decl = lets.get(name)
        if decl is None:
            raise KeyError(f"missing top-level `let {name}` in `.rp` source")
        if not decl.is_numeric_literal or decl.value_span is None:
            raise ValueError(
                f"`let {name}` (line {decl.line}) is not a single numeric literal and cannot be "
                "overridden directly"
            )
        replacement = format_rp_float(raw_val)
        edits.append((decl.value_span[0], decl.value_span[1], replacement))

    # Apply right-to-left so earlier character spans remain exact.
    edits.sort(key=lambda item: item[0], reverse=True)
    out = source
    for start, end, replacement in edits:
        out = out[:start] + replacement + out[end:]
    return out


def strip_comments_and_strings(source: str) -> str:
    """Strip nested `(* ... *)` comments and `\"...\"` literals for token inspection."""
    n = len(source)
    out: list[str] = []
    pos = 0
    while pos < n:
        ch = source[pos]
        if source[pos : pos + 2] == "(*":
            end = _skip_comment(source, pos)
            out.append("\n" * source.count("\n", pos, end) or " ")
            pos = end
        elif ch == '"':
            out.append(" ")
            pos += 1
            while pos < n and source[pos] != '"':
                if source[pos] == "\n":
                    out.append("\n")
                pos += 1
            if pos < n:
                pos += 1
        else:
            out.append(ch)
            pos += 1
    return "".join(out)


def has_weight_keyword(source: str) -> bool:
    """Return True if `weight` appears outside comments/strings (i.e. stochastic rules)."""
    stripped = strip_comments_and_strings(source)
    return _WEIGHT_RE.search(stripped) is not None


def has_forbidden_range_tag(source: str) -> bool:
    """Return True if non-standard `@range` annotations appear anywhere in the `.rp` source."""
    return _RANGE_TAG_RE.search(source) is not None


__all__ = [
    "IncludeDecl",
    "LetDeclaration",
    "RP_BUILTINS",
    "RP_KEYWORDS",
    "RP_RESERVED_NAMES",
    "RP_SETTINGS",
    "RpSyntaxScanError",
    "format_rp_float",
    "has_forbidden_range_tag",
    "has_weight_keyword",
    "is_valid_rp_let_ident",
    "parse_includes",
    "parse_top_level_lets",
    "rewrite_let_values",
    "scan_prelude",
    "strip_comments_and_strings",
]
