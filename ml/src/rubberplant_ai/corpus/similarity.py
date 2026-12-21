"""Structural grammar similarity checker across corpus splits and `examples/` exemplars."""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ..agent.prompts import EXEMPLAR_SPECS
from .let_params import RP_BUILTINS, RP_KEYWORDS, RP_SETTINGS, strip_comments_and_strings
from .schema import CorpusManifest

_TOKEN_RE = re.compile(
    r"\?[PH]\b|->|[A-Za-z_][A-Za-z0-9_]*|(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?|[^\s]"
)
_PRELUDE_STOP_KEYWORDS = frozenset(
    {"settings", "let", "fn", "include", "ignore", "consider", "axiom"}
)
_ALNUM_TOKEN_RE = re.compile(r"[a-z0-9]+")
_NON_ALNUM_RUN_RE = re.compile(r"[^a-z0-9]+")


def find_banned_token_hits(text: str, banned_tokens: Iterable[str]) -> list[str]:
    """Return sorted banned tokens matching `text` on word boundaries (single or multi-word)."""
    lowered = text.lower()
    word_set = set(_ALNUM_TOKEN_RE.findall(lowered))
    padded_norm = f" {_NON_ALNUM_RUN_RE.sub(' ', lowered).strip()} "

    hits: list[str] = []
    for raw_tok in sorted({tok.strip().lower() for tok in banned_tokens if tok and tok.strip()}):
        if _NON_ALNUM_RUN_RE.search(raw_tok):
            phrase = _NON_ALNUM_RUN_RE.sub(" ", raw_tok).strip()
            if phrase and f" {phrase} " in padded_norm:
                hits.append(raw_tok)
        elif raw_tok in word_set:
            hits.append(raw_tok)
    return hits


@dataclass(frozen=True, slots=True)
class SimilarityMatch:
    """One pair of `.rp` grammars whose normalized rule similarity exceeds `warn_threshold`."""

    left_id: str
    left_split: str
    right_id: str
    right_split: str
    cross_split: bool
    jaccard_3gram: float
    sequence_ratio: float

    @property
    def score(self) -> float:
        return max(self.jaccard_3gram, self.sequence_ratio)


def _extract_rules_text(stripped: str) -> str:
    """Return the portion of comment/string-stripped `.rp` text starting at the first rule."""
    # Find `axiom:` then its terminating `;` so prelude declarations do not skew rule similarity.
    m = re.search(r"\baxiom\s*:", stripped)
    if m is None:
        return stripped
    semi = stripped.find(";", m.end())
    if semi < 0:
        return stripped
    rest = stripped[semi + 1 :]
    # If prelude items appeared after axiom, advance past the last prelude keyword statement.
    lines = rest.splitlines()
    rule_lines: list[str] = []
    in_settings = False
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if in_settings:
            if "}" in s:
                in_settings = False
            continue
        first_word_m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\b", s)
        if first_word_m and first_word_m.group(1) in _PRELUDE_STOP_KEYWORDS:
            if first_word_m.group(1) == "settings" and "}" not in s:
                in_settings = True
            continue
        rule_lines.append(s)
    return "\n".join(rule_lines)


def normalize_rules_tokens(source: str) -> tuple[str, ...]:
    """Tokenize `.rp` rules into structural tokens (numbers -> `#`, user names -> `IDk`)."""
    stripped = strip_comments_and_strings(source)
    rules_text = _extract_rules_text(stripped)
    raw_tokens = _TOKEN_RE.findall(rules_text)

    id_map: dict[str, str] = {}
    out: list[str] = []
    for tok in raw_tokens:
        if tok[0].isdigit() or (tok[0] == "." and len(tok) > 1 and tok[1].isdigit()):
            out.append("#")
        elif tok in RP_KEYWORDS or tok in RP_SETTINGS or tok in RP_BUILTINS or tok in {"?P", "?H"}:
            out.append(tok)
        elif tok[0].isalpha() or tok[0] == "_":
            # Preserve single-letter turtle symbols (`F`, `f`, `G`) so drawing vs structural ops
            # stay distinct, while canonicalizing multi-letter user module/param names.
            if tok in {"F", "f", "G"}:
                out.append(tok)
            else:
                mapped = id_map.get(tok)
                if mapped is None:
                    mapped = f"ID{len(id_map)}"
                    id_map[tok] = mapped
                out.append(mapped)
        else:
            out.append(tok)
    return tuple(out)


def _trigram_set(tokens: tuple[str, ...]) -> set[tuple[str, str, str]]:
    if len(tokens) < 3:
        return {("", "", tok) for tok in tokens}
    return {(tokens[i], tokens[i + 1], tokens[i + 2]) for i in range(len(tokens) - 2)}


def _jaccard(a: set[tuple[str, str, str]], b: set[tuple[str, str, str]]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def check_grammar_similarity(
    manifest: CorpusManifest,
    corpus_dir: Path,
    *,
    examples_dir: Path | None = None,
    warn_threshold: float = 0.72,
) -> list[SimilarityMatch]:
    """Compare normalized rule structures across all families (and optionally `examples/`)."""
    entries: list[tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]]] = []
    for fam in manifest.families:
        rp_path = corpus_dir / fam.path
        if not rp_path.is_file():
            continue
        toks = normalize_rules_tokens(rp_path.read_text(encoding="utf-8"))
        entries.append((fam.family_id, fam.split, toks, _trigram_set(toks)))

    exemplar_entries: list[tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]]] = []
    if examples_dir is not None and examples_dir.is_dir():
        for filename, _ in EXEMPLAR_SPECS:
            ex_path = examples_dir / filename
            if ex_path.is_file():
                toks = normalize_rules_tokens(ex_path.read_text(encoding="utf-8"))
                exemplar_entries.append(
                    (f"example:{filename}", "exemplar", toks, _trigram_set(toks))
                )

    matches: list[SimilarityMatch] = []
    n = len(entries)
    for i in range(n):
        lid, lsplit, ltoks, lgrams = entries[i]
        for j in range(i + 1, n):
            rid, rsplit, rtoks, rgrams = entries[j]
            jac = _jaccard(lgrams, rgrams)
            sm = difflib.SequenceMatcher(None, ltoks, rtoks, autojunk=False)
            if jac < warn_threshold and sm.quick_ratio() < warn_threshold:
                continue
            seq = sm.ratio()
            if max(jac, seq) >= warn_threshold:
                matches.append(
                    SimilarityMatch(
                        left_id=lid,
                        left_split=lsplit,
                        right_id=rid,
                        right_split=rsplit,
                        cross_split=(lsplit != rsplit),
                        jaccard_3gram=round(jac, 4),
                        sequence_ratio=round(seq, 4),
                    )
                )

        for rid, rsplit, rtoks, rgrams in exemplar_entries:
            jac = _jaccard(lgrams, rgrams)
            sm = difflib.SequenceMatcher(None, ltoks, rtoks, autojunk=False)
            if jac < warn_threshold and sm.quick_ratio() < warn_threshold:
                continue
            seq = sm.ratio()
            if max(jac, seq) >= warn_threshold:
                matches.append(
                    SimilarityMatch(
                        left_id=lid,
                        left_split=lsplit,
                        right_id=rid,
                        right_split=rsplit,
                        cross_split=True,
                        jaccard_3gram=round(jac, 4),
                        sequence_ratio=round(seq, 4),
                    )
                )

    matches.sort(key=lambda m: (not m.cross_split, -m.score, m.left_id, m.right_id))
    return matches


__all__ = [
    "SimilarityMatch",
    "check_grammar_similarity",
    "find_banned_token_hits",
    "normalize_rules_tokens",
]
