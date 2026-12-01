"""Comment/string-aware `.rp` static analysis and active-usage checks."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_AXIOM_COLON_RE = re.compile(r"\baxiom\s*:")
_FN_DEF_RE = re.compile(r"^fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*=\s*(.+)$", re.DOTALL)
_LET_DEF_RE = re.compile(r"^let\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$", re.DOTALL)
_MOD_HEADER_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?:\(([^)]*)\))?")
_QUERY_CALL_RE = re.compile(r"(\?[PH])\s*\(([^()]*)\)")
_WEIGHT_CLAUSE_RE = re.compile(r"\bweight\b")
_WHEN_CLAUSE_RE = re.compile(r"\bwhen\b")
_ELSE_CLAUSE_RE = re.compile(r"\belse\b")


def strip_comments_and_strings(source: str) -> str:
    """Replace nested `(* ... *)` comments and `\"...\"` strings with spaces, preserving lines."""
    normalized = source.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    i = 0
    n = len(normalized)
    depth = 0
    in_string = False

    while i < n:
        ch = normalized[i]
        if depth > 0:
            if normalized[i : i + 2] == "(*":
                depth += 1
                out.extend((" ", " "))
                i += 2
            elif normalized[i : i + 2] == "*)":
                depth -= 1
                out.extend((" ", " "))
                i += 2
            else:
                out.append("\n" if ch == "\n" else " ")
                i += 1
            continue

        if in_string:
            if ch == '"':
                in_string = False
                out.append(" ")
            elif ch == "\n":
                in_string = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if normalized[i : i + 2] == "(*":
            depth = 1
            out.extend((" ", " "))
            i += 2
        elif ch == '"':
            in_string = True
            out.append(" ")
            i += 1
        else:
            out.append(ch)
            i += 1

    return "".join(out)


def inject_axiom_prefix(source: str, prefix: str) -> str:
    """Insert `prefix` immediately after `axiom:` outside comments/strings."""
    normalized = source.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    stripped = strip_comments_and_strings(normalized)
    match = _AXIOM_COLON_RE.search(stripped)
    if match is None:
        raise ValueError("source does not contain an `axiom:` declaration")
    pos = match.end()
    return f"{normalized[:pos]} {prefix} {normalized[pos:].lstrip()}"


@dataclass(frozen=True, slots=True)
class ParsedRule:
    """One production rule statement parsed from comment-stripped `.rp` text."""

    start_line: int
    left_context: str
    predecessor: str
    arity: int
    right_context: str
    body: str
    full_text: str


@dataclass(frozen=True, slots=True)
class ParsedAsRule:
    """One `as` homomorphism rule parsed from comment-stripped `.rp` text."""

    start_line: int
    left_context: str
    predecessor: str
    arity: int
    right_context: str
    body: str
    full_text: str


@dataclass(frozen=True, slots=True)
class ParsedRpSource:
    """Lightweight structural breakdown of comment/string-stripped `.rp` source."""

    stripped: str
    has_include: bool
    settings_body: str
    lets: dict[str, str]
    fns: dict[str, tuple[tuple[str, ...], str]]
    axiom_body: str | None
    production_rules: tuple[ParsedRule, ...]
    as_rules: tuple[ParsedAsRule, ...]


def _split_top_level_statements(stripped: str) -> list[tuple[int, str]]:
    """Split `;`-terminated statements outside `{ ... }` blocks, preserving 1-based start line."""
    statements: list[tuple[int, str]] = []
    brace_depth = 0
    stmt_start = 0

    for i, ch in enumerate(stripped):
        if ch == "{":
            brace_depth += 1
        elif ch == "}":
            if brace_depth > 0:
                brace_depth -= 1
            if brace_depth == 0:
                # `settings { ... }` ends at `}` without requiring a trailing `;`
                chunk = stripped[stmt_start : i + 1].strip()
                if re.match(r"^settings\b", chunk):
                    line = stripped.count("\n", 0, stmt_start) + 1
                    statements.append((line, chunk))
                    stmt_start = i + 1
        elif ch == ";" and brace_depth == 0:
            chunk = stripped[stmt_start:i].strip()
            if chunk:
                # Compute line of first non-whitespace char in chunk
                ws = 0
                while stmt_start + ws < i and stripped[stmt_start + ws].isspace():
                    ws += 1
                line = stripped.count("\n", 0, stmt_start + ws) + 1
                statements.append((line, chunk))
            stmt_start = i + 1

    return statements


def _find_top_level_arrow(text: str) -> int:
    """Return index of first `->` outside parentheses, or -1."""
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif depth == 0 and text[i : i + 2] == "->":
            return i
        i += 1
    return -1


def _find_top_level_colon(text: str) -> int:
    """Return index of `:` splitting head from clauses outside parens, or -1."""
    depth = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == ":" and depth == 0:
            return i
    return -1


def _split_params(raw_params: str | None) -> tuple[str, ...]:
    if not raw_params or not raw_params.strip():
        return ()
    return tuple(p.strip() for p in raw_params.split(",") if p.strip())


def _parse_head(head_text: str) -> tuple[str, str, int, str] | None:
    """Parse `<left < ] pred(params) [ > right>` into `(left, pred, arity, right)`."""
    # Find top-level `<` and `>` outside parens
    depth = 0
    lt_idx = -1
    gt_idx = -1
    for i, ch in enumerate(head_text):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif depth == 0:
            if ch == "<" and lt_idx == -1:
                lt_idx = i
            elif ch == ">" and gt_idx == -1:
                gt_idx = i

    left_ctx = head_text[:lt_idx].strip() if lt_idx >= 0 else ""
    mid_start = lt_idx + 1 if lt_idx >= 0 else 0
    mid_end = gt_idx if gt_idx >= 0 else len(head_text)
    mid = head_text[mid_start:mid_end].strip()
    right_ctx = head_text[gt_idx + 1 :].strip() if gt_idx >= 0 else ""

    if mid.startswith("?P") or mid.startswith("?H"):
        m_q = re.match(r"^(\?[PH])\s*(?:\(([^)]*)\))?$", mid)
        if m_q is None:
            return None
        params = _split_params(m_q.group(2))
        return left_ctx, m_q.group(1), len(params), right_ctx

    m = _MOD_HEADER_RE.match(mid)
    if m is None:
        return None
    pred = m.group(1)
    params = _split_params(m.group(2))
    return left_ctx, pred, len(params), right_ctx


def parse_rp_source(source: str) -> ParsedRpSource:
    """Parse comment/string-stripped `.rp` into prelude sections, rules, and `as` rules."""
    stripped = strip_comments_and_strings(source)
    stmts = _split_top_level_statements(stripped)

    has_include = False
    settings_chunks: list[str] = []
    lets: dict[str, str] = {}
    fns: dict[str, tuple[tuple[str, ...], str]] = {}
    axiom_body: str | None = None
    prod_rules: list[ParsedRule] = []
    as_rules: list[ParsedAsRule] = []

    for line, stmt in stmts:
        first_m = _IDENT_RE.match(stmt)
        kw = first_m.group(0) if first_m else ""

        if kw == "settings":
            settings_chunks.append(stmt)
            continue
        if kw == "include":
            has_include = True
            continue
        if kw == "let":
            m_let = _LET_DEF_RE.match(stmt)
            if m_let:
                lets[m_let.group(1)] = m_let.group(2).strip()
            continue
        if kw == "fn":
            m_fn = _FN_DEF_RE.match(stmt)
            if m_fn:
                fns[m_fn.group(1)] = (_split_params(m_fn.group(2)), m_fn.group(3).strip())
            continue
        if kw in ("ignore", "consider", "module"):
            continue
        if kw == "axiom" and re.match(r"^axiom\s*:", stmt):
            axiom_body = stmt.split(":", 1)[1].strip()
            continue

        # Check `Pred(...) as ...` or guarded `Pred(...) : when ... as ...`
        arrow_idx = _find_top_level_arrow(stmt)
        colon_idx = _find_top_level_colon(stmt)

        if arrow_idx < 0:
            head_part: str | None = None
            body_part: str | None = None
            if colon_idx >= 0 and re.search(r"\bas\b", stmt[colon_idx + 1 :]) is not None:
                head_part = stmt[:colon_idx].strip()
                body_part = stmt[colon_idx + 1 :].strip()
            elif colon_idx < 0:
                as_match = re.search(r"\bas\b", stmt)
                if as_match is not None:
                    head_part = stmt[: as_match.start()].strip()
                    body_part = stmt[as_match.end() :].strip()
            if head_part is not None and body_part is not None:
                parsed_head = _parse_head(head_part)
                if parsed_head is not None:
                    left_ctx, pred, arity, right_ctx = parsed_head
                    as_rules.append(
                        ParsedAsRule(
                            start_line=line,
                            left_context=left_ctx,
                            predecessor=pred,
                            arity=arity,
                            right_context=right_ctx,
                            body=body_part,
                            full_text=stmt,
                        )
                    )
                    continue

        if arrow_idx >= 0:
            head_section = (
                stmt[:colon_idx].strip() if 0 <= colon_idx < arrow_idx else stmt[:arrow_idx].strip()
            )
            body_section = (
                stmt[colon_idx + 1 :].strip()
                if 0 <= colon_idx < arrow_idx
                else stmt[arrow_idx + 2 :].strip()
            )
            parsed_head = _parse_head(head_section)
            if parsed_head is not None:
                left_ctx, pred, arity, right_ctx = parsed_head
                prod_rules.append(
                    ParsedRule(
                        start_line=line,
                        left_context=left_ctx,
                        predecessor=pred,
                        arity=arity,
                        right_context=right_ctx,
                        body=body_section,
                        full_text=stmt,
                    )
                )

    return ParsedRpSource(
        stripped=stripped,
        has_include=has_include,
        settings_body="\n".join(settings_chunks),
        lets=lets,
        fns=fns,
        axiom_body=axiom_body,
        production_rules=tuple(prod_rules),
        as_rules=tuple(as_rules),
    )


def _token_present(text: str, token: str) -> bool:
    if not text:
        return False
    if token.startswith("?"):
        return re.search(re.escape(token) + r"(?![A-Za-z0-9_])", text) is not None
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token):
        return re.search(rf"\b{re.escape(token)}\b", text) is not None
    return token in text


def _fired_rule_keys(
    stats: Mapping[str, Any] | None,
) -> tuple[set[tuple[int, str, int]], set[tuple[str, int]], bool]:
    if not isinstance(stats, Mapping):
        return set(), set(), False
    deriv = stats.get("derivation")
    if not isinstance(deriv, Mapping):
        return set(), set(), False
    firings = deriv.get("rule_firings")
    if not isinstance(firings, list):
        return set(), set(), False
    by_line: set[tuple[int, str, int]] = set()
    by_sig: set[tuple[str, int]] = set()
    has_line_info = False
    for entry in firings:
        if not isinstance(entry, Mapping):
            continue
        line = entry.get("line")
        if isinstance(line, int) and not isinstance(line, bool):
            has_line_info = True
        count = entry.get("count")
        pred = entry.get("predecessor")
        arity = entry.get("arity")
        if (
            isinstance(count, int)
            and not isinstance(count, bool)
            and count > 0
            and isinstance(pred, str)
            and isinstance(arity, int)
            and not isinstance(arity, bool)
        ):
            by_sig.add((pred, arity))
            if isinstance(line, int) and not isinstance(line, bool):
                by_line.add((line, pred, arity))
    return by_line, by_sig, has_line_info


def _is_rule_fired(
    rule: ParsedRule,
    by_line: set[tuple[int, str, int]],
    by_sig: set[tuple[str, int]],
    has_line_info: bool,
) -> bool:
    if has_line_info:
        return (rule.start_line, rule.predecessor, rule.arity) in by_line
    return (rule.predecessor, rule.arity) in by_sig


def _surviving_idents(
    parsed: ParsedRpSource,
    fired_rules: list[ParsedRule],
    derived_idents: set[str],
    stats: Mapping[str, Any] | None,
) -> set[str]:
    """Conservatively approximate which module identifiers survive into the final derived string."""
    deriv = stats.get("derivation") if isinstance(stats, Mapping) else None
    steps = deriv.get("steps") if isinstance(deriv, Mapping) else None
    if not isinstance(steps, int) or isinstance(steps, bool) or steps < 0:
        return set(derived_idents)

    rules_by_pred: dict[str, list[ParsedRule]] = {}
    for rule in parsed.production_rules:
        rules_by_pred.setdefault(rule.predecessor, []).append(rule)
    fired_set = set(fired_rules)

    uncond_consumed: dict[str, list[ParsedRule]] = {}
    for pred, pred_rules in rules_by_pred.items():
        if not all(not r.left_context and not r.right_context for r in pred_rules):
            continue
        if len({r.arity for r in pred_rules}) != 1:
            continue
        pred_fired = [r for r in pred_rules if r in fired_set]
        if any(
            not _WHEN_CLAUSE_RE.search(r.body) or _ELSE_CLAUSE_RE.search(r.body)
            for r in pred_fired
        ):
            uncond_consumed[pred] = pred_fired

    curr: set[str] = set(_IDENT_RE.findall(parsed.axiom_body or ""))
    fired_by_pred: dict[str, list[ParsedRule]] = {}
    for r in fired_rules:
        fired_by_pred.setdefault(r.predecessor, []).append(r)

    for _ in range(min(steps, 256)):
        nxt: set[str] = set()
        for sym in curr:
            if sym in uncond_consumed:
                for r in uncond_consumed[sym]:
                    nxt.update(_IDENT_RE.findall(r.body))
            else:
                nxt.add(sym)
                for r in fired_by_pred.get(sym, ()):
                    nxt.update(_IDENT_RE.findall(r.body))
        if nxt == curr:
            break
        curr = nxt
    return curr


def _active_contexts(
    parsed: ParsedRpSource, stats: Mapping[str, Any] | None
) -> tuple[list[ParsedRule], list[ParsedAsRule], set[str], str]:
    """Return `(fired_rules, active_as_rules, active_module_names, active_text)`."""
    by_line, by_sig, has_line_info = _fired_rule_keys(stats)
    if stats is None:
        fired_rules = list(parsed.production_rules)
    else:
        fired_rules = [
            r
            for r in parsed.production_rules
            if _is_rule_fired(r, by_line, by_sig, has_line_info)
        ]

    emitted_chunks: list[str] = []
    if parsed.axiom_body:
        emitted_chunks.append(parsed.axiom_body)
    for r in fired_rules:
        emitted_chunks.append(r.body)

    derived_idents: set[str] = set()
    for chunk in emitted_chunks:
        derived_idents.update(_IDENT_RE.findall(chunk))

    surviving_idents = _surviving_idents(parsed, fired_rules, derived_idents, stats)

    # `as` homomorphism rules execute in a single parallel pass over surviving derived symbols.
    active_as: list[ParsedAsRule] = [
        ar for ar in parsed.as_rules if ar.predecessor in surviving_idents
    ]
    active_idents = set(derived_idents)
    for ar in active_as:
        active_idents.update(_IDENT_RE.findall(ar.body))

    active_text = "\n".join(
        [
            parsed.settings_body,
            parsed.axiom_body or "",
            *(r.body for r in fired_rules),
            *(ar.body for ar in active_as),
        ]
    )
    return fired_rules, active_as, active_idents, active_text


def check_token_usage(
    source: str,
    token: str,
    *,
    stats: Mapping[str, Any] | None,
    require_used: bool = True,
) -> tuple[bool, str]:
    """Verify `token` appears in stripped `.rp` source and is actively exercised."""
    parsed = parse_rp_source(source)

    if not require_used:
        ok = _token_present(parsed.stripped, token)
        return ok, (
            f"token {token!r} found in comment-stripped source"
            if ok
            else f"token {token!r} not found in comment-stripped source"
        )

    fired_rules, active_as, active_idents, active_text = _active_contexts(parsed, stats)
    emitted_only = "\n".join([parsed.axiom_body or "", *(r.body for r in fired_rules)])

    if token == "fn":
        if not parsed.fns:
            return False, "no `fn` declarations found outside comments"
        # Reachable functions starting from settings + axiom + fired rules + active `as` rules
        called: set[str] = set()
        queue = [
            parsed.settings_body,
            parsed.axiom_body or "",
            *(r.body for r in fired_rules),
            *(ar.body for ar in active_as),
        ]
        visited_lets: set[str] = set()
        visited_fns: set[str] = set()
        while queue:
            expr = queue.pop()
            for let_name, let_rhs in parsed.lets.items():
                if let_name not in visited_lets and re.search(rf"\b{re.escape(let_name)}\b", expr):
                    visited_lets.add(let_name)
                    queue.append(let_rhs)
            for fn_name, (_, fn_body) in parsed.fns.items():
                if re.search(rf"\b{re.escape(fn_name)}\s*\(", expr):
                    called.add(fn_name)
                    if fn_name not in visited_fns:
                        visited_fns.add(fn_name)
                        queue.append(fn_body)
        if not called:
            return False, "declared `fn` helper(s) are never called by active code"
        return True, f"active `fn` call(s): {', '.join(sorted(called))}"

    if token in ("?P", "?H"):
        has_emitted_query = re.search(rf"{re.escape(token)}\s*\(", emitted_only) is not None
        if not has_emitted_query:
            return False, f"{token}(...) is never emitted in axiom or fired rules"

        # Verify at least one active production or `as` rule consumes a bound non-`_` param
        candidate_contexts: list[ParsedRule | ParsedAsRule] = [
            r
            for r in parsed.production_rules
            if (r.predecessor in active_idents or r in fired_rules)
            and (r.left_context or r.right_context)
        ]
        candidate_contexts.extend(
            ar for ar in active_as if ar.left_context or ar.right_context
        )
        for rule in candidate_contexts:
            for ctx in (rule.left_context, rule.right_context):
                if not ctx:
                    continue
                for q_match in _QUERY_CALL_RE.finditer(ctx):
                    if q_match.group(1) != token:
                        continue
                    params = [p.strip() for p in q_match.group(2).split(",")]
                    bound = [
                        p
                        for p in params
                        if p and p != "_" and _IDENT_RE.fullmatch(p) is not None
                    ]
                    if not bound:
                        continue
                    # Must reference at least one bound variable in the rule clauses/body
                    if any(re.search(rf"\b{re.escape(b)}\b", rule.body) for b in bound):
                        return (
                            True,
                            f"{token} emitted and bound param(s) {bound} "
                            f"used in rule for {rule.predecessor}",
                        )
        return (
            False,
            f"{token} is emitted, but no active rule binds and uses a {token}(...) parameter",
        )

    if token == "weight":
        stoch_rules = [
            r
            for r in parsed.production_rules
            if (r in fired_rules or r.predecessor in active_idents)
            and len(_WEIGHT_CLAUSE_RE.findall(r.body)) >= 2
        ]
        if not stoch_rules:
            return False, "no active production rule has >= 2 `weight` alternatives"
        return True, f"active stochastic rule(s): {len(stoch_rules)}"

    if token == "as":
        if not active_as:
            return False, "no active `as` interpretation rule reached by derived symbols"
        return True, f"active `as` rule(s): {', '.join(ar.predecessor for ar in active_as[:6])}"

    # General construct token (ContourCup, StartGC, $, %, etc.)
    if _token_present(active_text, token):
        return True, f"token {token!r} actively used in executed model"
    return False, f"token {token!r} is missing or only present in comments/dead rules"


__all__ = [
    "ParsedAsRule",
    "ParsedRpSource",
    "ParsedRule",
    "check_token_usage",
    "inject_axiom_prefix",
    "parse_rp_source",
    "strip_comments_and_strings",
]
