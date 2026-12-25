"""Shared token estimation, `.rp` block extraction, and exact fast similarity helpers."""

from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from ..corpus.let_params import RpSyntaxScanError, strip_comments_and_strings
from ..corpus.similarity import normalize_rules_tokens

# BP.5 §5.1 / §5.3 frozen budget & anti-leakage thresholds
VISION_TOKENS_PER_IMAGE = 1000
MAX_ASSISTANT_TRAINED_TOKENS = 3500
MAX_SFT_TOTAL_TOKENS = 11500
MAX_GRPO_PROMPT_TOKENS = 7800
HELDOUT_SIMILARITY_THRESHOLD = 0.72
CORPUS_TRAIN_GEN_CAP = 12

# BP.6 §4.3 bounded-thinking SFT token budgets (heuristic `ceil(chars/3.5)`)
MAX_ASSISTANT_TRAINED_TOKENS_THINKING = 4096
MAX_SFT_TOTAL_TOKENS_THINKING = 11800
MAX_THINK_TOKENS = 480
THINK_OPEN_TAG = "<think>"
THINK_CLOSE_TAG = "</think>"
_THINK_FENCE_LINE_RE = re.compile(r"^ {0,3}(?:`{3,}|~{3,})", re.MULTILINE)
_THINK_ANY_FENCE_RE = re.compile(r"`{3,}|~{3,}")
_THINK_BACKTICK_RUN_RE = re.compile(r"`{3,}")
_THINK_TILDE_RUN_RE = re.compile(r"~{3,}")

# Per-message chat template framing overhead (<|im_start|>role\n...<|im_end|>\n)
_MESSAGE_FRAMING_TOKENS = 6

_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_RP_TAGS = frozenset({"rp", "rubberplant"})
_RP_HEURISTIC_RE = re.compile(
    r"(?:\baxiom\s*:|\bsettings\s*\{|\blet\s+[A-Za-z_][A-Za-z0-9_]*\s*=|->"
    r"|\b[A-Za-z_][A-Za-z0-9_]*\s*(?:\([^)]*\))?\s+as\s+[^;\n]+;)"
)
_FALLBACK_TOKEN_RE = re.compile(
    r"\?[PH]\b|->|[A-Za-z_][A-Za-z0-9_]*|(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?|[^\s]"
)


def compute_text_sha256(text: str) -> str:
    """Compute SHA-256 hex digest with LF-normalized line endings (matches bench/schema.py)."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def estimate_text_tokens(text: str) -> int:
    """Conservative calibrated token estimator: `ceil(len(text) / 3.5)` using exact integer math."""
    if not text:
        return 0
    return (len(text) * 2 + 6) // 7


def sanitize_think_body(raw_think: str) -> str:
    """Idempotently clean scratchpad text: strip BOM/CR, `<think>`/`</think>`, and fences."""
    cleaned = raw_think.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    while THINK_OPEN_TAG in cleaned or THINK_CLOSE_TAG in cleaned:
        cleaned = cleaned.replace(THINK_OPEN_TAG, "think").replace(THINK_CLOSE_TAG, "/think")
    safe_lines: list[str] = []
    for line in cleaned.split("\n"):
        if _THINK_FENCE_LINE_RE.match(line):
            continue
        # Collapse any run of 3+ backticks/tildes anywhere on the line (idempotent).
        line_clean = _THINK_BACKTICK_RUN_RE.sub("`", line)
        line_clean = _THINK_TILDE_RUN_RE.sub("~", line_clean)
        safe_lines.append(line_clean.rstrip())
    return "\n".join(safe_lines).strip()


def format_thinking_response(think_body: str, answer_body: str) -> str:
    """Format trimmed canonical `<think>\\n{think}\\n</think>\\n\\n{answer}` matching Qwen3.5."""
    clean_think = sanitize_think_body(think_body)
    clean_answer = answer_body.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not clean_think:
        raise ValueError("thinking scratchpad body must be non-empty")
    if not clean_answer:
        raise ValueError("post-</think> answer body must be non-empty")
    return f"{THINK_OPEN_TAG}\n{clean_think}\n{THINK_CLOSE_TAG}\n\n{clean_answer}"


def parse_sft_thinking_message(
    text: str,
    *,
    max_think_tokens: int = MAX_THINK_TOKENS,
) -> tuple[str | None, str, str | None]:
    """Validate and split canonical `<think>\\n{think}\\n</think>\\n\\n{answer}`.

    Returns `(think_body, answer_body, error)`. When `error` is not `None`, validation failed.
    """
    if text.startswith("\ufeff"):
        return None, text, "train=true assistant message must not start with UTF-8 BOM"
    if "\r" in text:
        return None, text, "train=true assistant message must use LF line endings (no CR/CRLF)"

    open_prefix = f"{THINK_OPEN_TAG}\n"
    if not text.startswith(open_prefix):
        return None, text, "train=true assistant message must start with '<think>\\n'"

    close_sep = f"\n{THINK_CLOSE_TAG}\n\n"
    sep_idx = text.find(close_sep, len(open_prefix))
    if sep_idx < 0:
        return (
            None,
            text,
            "train=true assistant message missing canonical '\\n</think>\\n\\n' delimiter",
        )

    think_body = text[len(open_prefix) : sep_idx]
    answer_body = text[sep_idx + len(close_sep) :]

    if not think_body or think_body != think_body.strip():
        return None, answer_body, "thinking block must be non-empty and trimmed"
    if not answer_body or answer_body != answer_body.strip():
        return None, answer_body, "post-</think> answer must be non-empty and trimmed"
    if THINK_OPEN_TAG in think_body or THINK_CLOSE_TAG in think_body:
        return None, answer_body, "duplicate <think> or </think> tag inside thinking block"
    if THINK_OPEN_TAG in answer_body or THINK_CLOSE_TAG in answer_body:
        return None, answer_body, "stray <think> or </think> tag in post-</think> answer"
    if _THINK_ANY_FENCE_RE.search(think_body):
        return None, answer_body, "fenced code block forbidden inside <think> scratchpad"

    think_toks = estimate_text_tokens(think_body)
    if think_toks > max_think_tokens:
        return (
            think_body,
            answer_body,
            f"thinking scratchpad estimated tokens={think_toks} > {max_think_tokens}",
        )
    return think_body, answer_body, None


def estimate_message_tokens(parts: Sequence[dict[str, Any]]) -> tuple[int, int]:
    """Return `(text_plus_framing_tokens, vision_tokens)` for one §5.3 message's `parts`."""
    text_toks = _MESSAGE_FRAMING_TOKENS
    vision_toks = 0
    for part in parts:
        ptype = part.get("type")
        if ptype == "text":
            text = part.get("text")
            if isinstance(text, str):
                text_toks += estimate_text_tokens(text)
        elif ptype == "image":
            vision_toks += VISION_TOKENS_PER_IMAGE
    return text_toks, vision_toks


def estimate_sft_record_tokens(messages: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Return `{'total', 'vision', 'assistant_trained', 'max_assistant_turn'}` for SFT messages."""
    total_text = 0
    total_vision = 0
    assistant_trained = 0
    max_assistant_turn = 0

    for msg in messages:
        parts = msg.get("parts") or ()
        t_toks, v_toks = estimate_message_tokens(parts)
        total_text += t_toks
        total_vision += v_toks
        if msg.get("role") == "assistant" and msg.get("train") is True:
            body_only = sum(
                estimate_text_tokens(p["text"])
                for p in parts
                if p.get("type") == "text" and isinstance(p.get("text"), str)
            )
            assistant_trained += body_only
            if body_only > max_assistant_turn:
                max_assistant_turn = body_only

    return {
        "total": total_text + total_vision,
        "vision": total_vision,
        "assistant_trained": assistant_trained,
        "max_assistant_turn": max_assistant_turn,
    }


def estimate_grpo_prompt_tokens(prompt_messages: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Return `{'total', 'vision', 'assistant_trained'}` for GRPO `prompt_messages`."""
    total_text = 0
    total_vision = 0
    for msg in prompt_messages:
        t_toks, v_toks = estimate_message_tokens(msg.get("parts") or ())
        total_text += t_toks
        total_vision += v_toks
    return {
        "total": total_text + total_vision,
        "vision": total_vision,
        "assistant_trained": 0,
    }


def extract_rp_blocks_and_residual(text: str) -> tuple[list[str], str]:
    """Extract EVERY `.rp`-like fenced block (regardless of fence tag) plus non-fenced residual.

    Handles unclosed trailing fences defensively and captures ANY fenced block whose tag is in
    `_RP_TAGS` OR whose body matches `_RP_HEURISTIC_RE` (e.g. `l-system`, `txt`, etc.).
    Non-fenced lines outside all code blocks are returned as the residual string so callers can
    also scan for unfenced `.rp` leaks alongside clean fenced blocks.
    """
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[str] = []
    outside_lines: list[str] = []
    open_char: str | None = None
    open_len = 0
    open_tag = ""
    body_lines: list[str] = []

    def _maybe_append(tag: str, lines: list[str]) -> None:
        content = "\n".join(lines).strip("\n")
        if not content.strip():
            return
        if tag in _RP_TAGS or _RP_HEURISTIC_RE.search(content):
            blocks.append(content + "\n")

    for line in normalized.split("\n"):
        if open_char is None:
            m = _OPEN_FENCE_RE.match(line)
            if m is None:
                outside_lines.append(line)
                continue
            fence, info = m.group(1), m.group(2)
            if fence[0] == "`" and "`" in info:
                outside_lines.append(line)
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
                    _maybe_append(open_tag, body_lines)
                    open_char = None
                    open_len = 0
                    open_tag = ""
                    body_lines = []
                    continue
            body_lines.append(line)

    if open_char is not None:
        _maybe_append(open_tag, body_lines)

    return blocks, "\n".join(outside_lines)


def extract_all_rp_blocks(text: str) -> list[str]:
    """Extract EVERY `.rp`-like fenced block from a message regardless of fence language tag."""
    return extract_rp_blocks_and_residual(text)[0]


def looks_like_rp_source(text: str) -> bool:
    """Return True when raw unfenced text appears to contain an `.rp` program."""
    return bool(_RP_HEURISTIC_RE.search(text))


def normalize_rules_tokens_safe(source: str) -> tuple[str, ...]:
    """Run `normalize_rules_tokens` with resilient fallback for fault-injected broken `.rp`."""
    try:
        return normalize_rules_tokens(source)
    except RpSyntaxScanError:
        # Fallback when a fault-injected repair Turn 1 has e.g. an unclosed comment/string.
        raw_tokens = _FALLBACK_TOKEN_RE.findall(source)
        id_map: dict[str, str] = {}
        out: list[str] = []
        for tok in raw_tokens:
            if tok[0].isdigit() or (tok[0] == "." and len(tok) > 1 and tok[1].isdigit()):
                out.append("#")
            elif tok in {"F", "f", "G", "?P", "?H"}:
                out.append(tok)
            elif tok[0].isalpha() or tok[0] == "_":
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


def _jaccard(
    a: AbstractSet[tuple[str, str, str]], b: AbstractSet[tuple[str, str, str]]
) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _prep_lcs_masks(seq: tuple[str, ...]) -> tuple[int, dict[str, int]]:
    masks: dict[str, int] = {}
    for idx, tok in enumerate(seq):
        masks[tok] = masks.get(tok, 0) | (1 << idx)
    return len(seq), masks


def _bit_parallel_lcs_len(seq_a: tuple[str, ...], n_b: int, masks_b: dict[str, int]) -> int:
    """Exact Allison-Dix bit-parallel LCS length using Python C-speed big-int bitwise ops.

    Because every matching block in `difflib.SequenceMatcher` is a common subsequence,
    `2 * LCS(a, b) / (|a| + |b|) >= SequenceMatcher(None, a, b, autojunk=False).ratio()`
    is a 100% mathematically sound zero-false-negative upper bound (~100x faster).
    """
    if not seq_a or not n_b:
        return 0
    mask_all = (1 << n_b) - 1
    state = mask_all
    for tok in seq_a:
        m = masks_b.get(tok, 0)
        if m:
            u = state & m
            state = ((state + u) | (state - u)) & mask_all
    return n_b - state.bit_count()


@dataclass(frozen=True, slots=True)
class HeldoutRef:
    """Pre-indexed held-out `.rp` reference for fast exact Level-2 similarity auditing."""

    label: str
    sha256: str
    tokens: tuple[str, ...]
    trigrams: frozenset[tuple[str, str, str]]
    lcs_len_b: int
    lcs_masks_b: dict[str, int]


class HeldoutSimilarityIndex:
    """Zero-false-negative Level-2 SHA-256 and structural similarity index with memoization."""

    def __init__(
        self,
        references: Sequence[tuple[str, str]],
        extra_forbidden_hashes: Sequence[tuple[str, str]] = (),
        *,
        threshold: float = HELDOUT_SIMILARITY_THRESHOLD,
    ) -> None:
        self.threshold = threshold
        self._hash_to_label: dict[str, str] = {}
        self._refs: list[HeldoutRef] = []
        seen_tokens: set[tuple[str, ...]] = set()

        for label, sha in extra_forbidden_hashes:
            self._hash_to_label.setdefault(sha, label)

        for label, src in references:
            sha = compute_text_sha256(src)
            self._hash_to_label.setdefault(sha, label)
            toks = normalize_rules_tokens_safe(src)
            if toks and toks not in seen_tokens:
                seen_tokens.add(toks)
                nb, mb = _prep_lcs_masks(toks)
                self._refs.append(
                    HeldoutRef(
                        label=label,
                        sha256=sha,
                        tokens=toks,
                        trigrams=frozenset(_trigram_set(toks)),
                        lcs_len_b=nb,
                        lcs_masks_b=mb,
                    )
                )

        # Cache similarity lookup by normalized token tuple (all alpha-renamed / param-perturbed
        # variants of a topology map to the exact same token tuple!).
        self._sim_cache: dict[tuple[str, ...], tuple[str, float, float] | None] = {}

    @property
    def forbidden_hashes(self) -> dict[str, str]:
        return self._hash_to_label

    @property
    def reference_count(self) -> int:
        return len(self._refs)

    def check_source(self, source: str) -> tuple[str | None, tuple[str, float, float] | None]:
        """Check `source` against all held-out hashes & normalized rule sequences.

        Returns `(sha_match_label, sim_violation)` where `sim_violation` is
        `(matched_label, jaccard_3gram, sequence_ratio)` if `max(jac, seq) >= threshold`.
        """
        sha = compute_text_sha256(source)
        sha_hit = self._hash_to_label.get(sha)
        if sha_hit is not None:
            return sha_hit, None

        toks = normalize_rules_tokens_safe(source)
        if not toks:
            return None, None

        if toks in self._sim_cache:
            return None, self._sim_cache[toks]

        grams = _trigram_set(toks)
        n_a = len(toks)
        thresh = self.threshold
        violation: tuple[str, float, float] | None = None

        for ref in self._refs:
            jac = _jaccard(grams, ref.trigrams)
            if jac >= thresh:
                seq = difflib.SequenceMatcher(None, toks, ref.tokens, autojunk=False).ratio()
                violation = (ref.label, round(jac, 4), round(seq, 4))
                break

            n_b = ref.lcs_len_b
            denom = n_a + n_b
            if denom == 0:
                continue
            if (2.0 * min(n_a, n_b)) / denom < thresh:
                continue
            lcs_ub = (2.0 * _bit_parallel_lcs_len(toks, n_b, ref.lcs_masks_b)) / denom
            if lcs_ub < thresh:
                continue

            seq = difflib.SequenceMatcher(None, toks, ref.tokens, autojunk=False).ratio()
            if seq >= thresh:
                violation = (ref.label, round(jac, 4), round(seq, 4))
                break

        self._sim_cache[toks] = violation
        return None, violation


def detect_rp_features(source: str) -> set[str]:
    """Detect active `.rp` language constructs outside comments/strings."""
    try:
        stripped = strip_comments_and_strings(source)
    except RpSyntaxScanError:
        stripped = source
    features: set[str] = set()
    if re.search(r"\bStartGC\b", stripped):
        features.add("StartGC")
    if re.search(r"\bContourCircle\b", stripped):
        features.add("ContourCircle")
    if re.search(r"\bContourCup\b", stripped):
        features.add("ContourCup")
    if re.search(r"\bContourV\b", stripped):
        features.add("ContourV")
    if re.search(r"\bfn\s+[A-Za-z_]", stripped):
        features.add("fn")
    if re.search(r"\bas\b", stripped):
        features.add("as")
    if re.search(r"\bweight\b", stripped):
        features.add("weight")
    if "?P" in stripped:
        features.add("?P")
    if "?H" in stripped:
        features.add("?H")
    if re.search(r"\btropism\s*=", stripped):
        features.add("tropism")
    if re.search(r"\binclude\s+", stripped):
        features.add("include")
    return features


__all__ = [
    "CORPUS_TRAIN_GEN_CAP",
    "HELDOUT_SIMILARITY_THRESHOLD",
    "MAX_ASSISTANT_TRAINED_TOKENS",
    "MAX_ASSISTANT_TRAINED_TOKENS_THINKING",
    "MAX_GRPO_PROMPT_TOKENS",
    "MAX_SFT_TOTAL_TOKENS",
    "MAX_SFT_TOTAL_TOKENS_THINKING",
    "MAX_THINK_TOKENS",
    "THINK_CLOSE_TAG",
    "THINK_OPEN_TAG",
    "VISION_TOKENS_PER_IMAGE",
    "HeldoutRef",
    "HeldoutSimilarityIndex",
    "compute_text_sha256",
    "detect_rp_features",
    "estimate_grpo_prompt_tokens",
    "estimate_message_tokens",
    "estimate_sft_record_tokens",
    "estimate_text_tokens",
    "extract_all_rp_blocks",
    "extract_rp_blocks_and_residual",
    "format_thinking_response",
    "looks_like_rp_source",
    "normalize_rules_tokens_safe",
    "parse_sft_thinking_message",
    "sanitize_think_body",
]
