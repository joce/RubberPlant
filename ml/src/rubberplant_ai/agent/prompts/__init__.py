"""Compact `.rp` prompt packs (`v1` and `v2`) and turn prompt builders (BP.4 §4.1)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ...bridge.discovery import find_repo_root

MAX_PROMPT_PACK_TOKENS = 4000

PromptPackVersion = Literal["v1", "v2"]
DEFAULT_PROMPT_PACK_VERSION: PromptPackVersion = "v2"

# Frozen historical v1 exemplars (strictly from examples/)
EXEMPLAR_SPECS: tuple[tuple[str, str], ...] = (
    ("fig2-6a.rp", "Monopodial $ tree (Honda)"),
    ("fig2-8a.rp", "Ternary branching with tropism"),
    ("stochastic.rp", "Stochastic branching (weight)"),
    ("fig3-5-capsella.rp", "Polygons, G, % cut & as/when"),
    ("fig4-4-sunflower.rp", "Phyllotaxis & .s surface includes"),
    ("organ-berry-cluster.rp", "Pinched GC organs & fn curves"),
    ("query-crown-tree.rp", "?P crown-enveloped tree & fn"),
    ("query-weeping-tree.rp", "?P/?H ground-aware weeping tree"),
)

# Prompt Pack v2 exemplars: 6 examples/ + 2 concise train-derived hero idioms (<4k tokens)
# Each entry is (source_kind, filename, title) where source_kind is "examples" or "idioms".
EXEMPLAR_SPECS_V2: tuple[tuple[Literal["examples", "idioms"], str, str], ...] = (
    ("examples", "fig2-8a.rp", "Ternary branching with tropism"),
    ("examples", "fig3-5-capsella.rp", "Polygons, G, % cut & as/when"),
    ("examples", "fig4-4-sunflower.rp", "Phyllotaxis & .s surface includes"),
    ("examples", "organ-berry-cluster.rp", "Pinched GC organs & fn curves"),
    ("examples", "query-crown-tree.rp", "?P crown-enveloped tree & fn"),
    ("examples", "query-weeping-tree.rp", "?P/?H ground-aware weeping tree"),
    (
        "idioms",
        "hero_conifer_whorl.rp",
        "Asymmetric stochastic conifer whorls & 3D needle sprays",
    ),
    (
        "idioms",
        "hero_gc_trunk_organ.rp",
        "Lockstep StartGC trunk skin & ContourCup swept blades",
    ),
)

_PROMPTS_DIR = Path(__file__).resolve().parent
_DIGEST_V1_PATH = _PROMPTS_DIR / "language_digest.md"
_DIGEST_V2_PATH = _PROMPTS_DIR / "language_digest_v2.md"
_IDIOMS_DIR = _PROMPTS_DIR / "idioms"


def estimate_tokens(text: str) -> int:
    """Conservative ~4 chars/token estimate for prompt budget enforcement."""
    if not text:
        return 0
    return (len(text) + 3) // 4


def strip_rp_comments(source: str) -> str:
    """Strip nested `(* ... *)` comments while preserving string literals and newlines."""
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
                i += 2
            elif normalized[i : i + 2] == "*)":
                depth -= 1
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue

        if in_string:
            out.append(ch)
            if ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif normalized[i : i + 2] == "(*":
            depth = 1
            i += 2
        else:
            out.append(ch)
            i += 1

    lines = [line.rstrip() for line in "".join(out).split("\n")]
    compact: list[str] = []
    for line in lines:
        if line or (compact and compact[-1]):
            compact.append(line)
    return "\n".join(compact).strip()


@dataclass(frozen=True, slots=True)
class Exemplar:
    """One curated prompt exemplar loaded from `examples/` or `prompts/idioms/`."""

    filename: str
    title: str
    source: str
    origin: Literal["examples", "idioms"] = "examples"


def compute_prompt_pack_hash(system_prompt: str) -> str:
    """Compute a deterministic SHA-256 hex digest of the normalized system prompt."""
    normalized = system_prompt.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class PromptPack:
    """Loaded Language Digest + curated exemplars."""

    digest: str
    exemplars: tuple[Exemplar, ...]
    system_prompt: str
    digest_tokens: int
    exemplars_tokens: int
    total_tokens: int
    version: PromptPackVersion = DEFAULT_PROMPT_PACK_VERSION
    sha256: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sha256", compute_prompt_pack_hash(self.system_prompt))


def load_prompt_pack(
    repo_root: Path | None = None,
    *,
    version: PromptPackVersion = DEFAULT_PROMPT_PACK_VERSION,
) -> PromptPack:
    """Load the `.rp` Language Digest and curated exemplars for `version` (`v1` or `v2`)."""
    if version not in ("v1", "v2"):
        raise ValueError(f"unsupported prompt pack version {version!r} (expected 'v1' or 'v2')")

    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    examples_dir = (root / "examples").resolve()
    if not examples_dir.is_dir():
        raise FileNotFoundError(f"examples directory not found: {examples_dir}")

    digest_path = _DIGEST_V1_PATH if version == "v1" else _DIGEST_V2_PATH
    digest = digest_path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()

    specs: Sequence[tuple[Literal["examples", "idioms"], str, str]] = (
        [("examples", fname, title) for fname, title in EXEMPLAR_SPECS]
        if version == "v1"
        else EXEMPLAR_SPECS_V2
    )

    exemplars: list[Exemplar] = []
    exemplar_sections: list[str] = ["## Curated `.rp` Exemplars (`base_dir = examples`)"]
    for origin, filename, title in specs:
        base_dir = examples_dir if origin == "examples" else _IDIOMS_DIR
        candidate = (base_dir / filename).resolve()
        if not candidate.is_relative_to(base_dir):
            raise ValueError(f"exemplar path escaped {origin}/: {candidate}")
        if not candidate.is_file():
            raise FileNotFoundError(f"missing prompt exemplar: {candidate}")
        raw = candidate.read_text(encoding="utf-8")
        cleaned = strip_rp_comments(raw)
        exemplars.append(Exemplar(filename=filename, title=title, source=cleaned, origin=origin))
        exemplar_sections.append(f"### {title} (`{filename}`)\n```rp\n{cleaned}\n```")

    exemplars_text = "\n\n".join(exemplar_sections)
    system_prompt = f"{digest}\n\n{exemplars_text}\n"
    digest_tokens = estimate_tokens(digest)
    exemplars_tokens = estimate_tokens(exemplars_text)
    total_tokens = estimate_tokens(system_prompt)
    if total_tokens > MAX_PROMPT_PACK_TOKENS:
        raise ValueError(
            f"prompt pack ({version}) exceeds {MAX_PROMPT_PACK_TOKENS} token budget: {total_tokens}"
        )

    return PromptPack(
        digest=digest,
        exemplars=tuple(exemplars),
        system_prompt=system_prompt,
        digest_tokens=digest_tokens,
        exemplars_tokens=exemplars_tokens,
        total_tokens=total_tokens,
        version=version,
    )


def build_generate_user_prompt(instruction: str) -> str:
    """Build Turn 1 (`Draft`) user prompt for from-scratch generation."""
    return (
        "Task: Create a complete `.rp` L-system from scratch matching the request below.\n\n"
        f"Instruction:\n{instruction.strip()}\n\n"
        'If you use predefined `.s` surfaces, include them as `"surfaces/<name>.s"`.\n'
        "Return brief reasoning (optional) followed by a single fenced ```rp block with the "
        "complete `.rp` file. Do NOT emit `<ACCEPT/>`."
    )


def build_edit_user_prompt(
    starter_source: str,
    instruction: str,
    *,
    starter_stats_summary: str | None = None,
    starter_diagnostics: str | None = None,
    has_starter_image: bool = False,
) -> str:
    """Build Turn 1 (`Draft`) user prompt for editing an existing `.rp` file."""
    parts = [
        "Task: Edit the `.rp` L-system below according to the instruction.",
        f"Instruction:\n{instruction.strip()}",
        f"Starter `.rp`:\n```rp\n{starter_source.rstrip()}\n```",
    ]
    if starter_stats_summary:
        parts.append(f"Starter morphology stats:\n{starter_stats_summary}")
    if starter_diagnostics:
        parts.append(f"Starter diagnostics:\n{starter_diagnostics}")
    if has_starter_image:
        parts.append(
            "Attached image: 2x2 contact sheet (FRONT, SIDE +90, 3/4 ISO, TOP) "
            "of the starter model."
        )
    parts.append(
        "Return brief reasoning (optional) followed by a single fenced ```rp block containing the "
        "COMPLETE edited `.rp` file (never a diff). Do NOT emit `<ACCEPT/>`."
    )
    return "\n\n".join(parts)


def build_repair_user_prompt(
    *,
    attempt_source: str | None,
    status: str,
    diagnostics: Sequence[str],
    extract_error: str | None = None,
    is_final_repair: bool = False,
) -> str:
    """Build Turn 2 (`Repair`) or Turn 3 (`Final Repair`) user prompt."""
    turn_label = "Final Repair" if is_final_repair else "Repair"
    parts = [
        f"{turn_label} required (`status={status}`). `<ACCEPT/>` is FORBIDDEN on this turn."
    ]
    if extract_error:
        parts.append(f"Output extraction error:\n{extract_error}")
    if diagnostics:
        diag_block = "\n".join(diagnostics)
        parts.append(f"Engine diagnostics / stderr:\n```\n{diag_block}\n```")
    if attempt_source is not None:
        parts.append(f"Previous `.rp` attempt:\n```rp\n{attempt_source.rstrip()}\n```")
    parts.append(
        "Fix every error, warning (`RP03xx`), budget overrun, or empty/blank render.\n"
        "Return brief reasoning (optional) followed by a single fenced ```rp block with the "
        "complete corrected `.rp` file."
    )
    return "\n\n".join(parts)


def build_critique_user_prompt(
    *,
    instruction: str,
    current_source: str,
    stats_summary: str,
    has_image: bool,
    is_first_visual_critique: bool = False,
) -> str:
    """Build Turn 2 (`Critique`) or Turn 3 (`First Visual Critique`) user prompt."""
    header = "First Visual Critique" if is_first_visual_critique else "Critique"
    parts = [
        f"{header}: The current `.rp` compiled cleanly with 0 warnings "
        "and rendered non-empty geometry.",
        f"Original instruction:\n{instruction.strip()}",
        f"Current `.rp`:\n```rp\n{current_source.rstrip()}\n```",
        f"Morphology & derivation telemetry:\n{stats_summary}",
    ]
    if has_image:
        parts.append(
            "Attached image: 2x2 contact sheet (FRONT, SIDE +90, 3/4 ISO, TOP) "
            "of the current model."
        )
    else:
        parts.append(
            "Vision is unavailable for this model; evaluate proportions, counts, and rule "
            "coverage from the telemetry above."
        )
    parts.append(
        "Verify botanical plausibility, 3D spread, and fidelity to the instruction.\n"
        "Note on unexercised productions (`count == 0`): this is informational coverage "
        "telemetry for this run — dormant `?P`/`?H` boundary rules, future-stage rules, or "
        "unvisited stochastic branches can legitimately have `count == 0` in one run. "
        "Only fix genuinely unreachable or mistyped rules; do NOT strip valid conditional "
        "behavior just to eliminate `count == 0`.\n"
        "- If satisfied, emit no code block and end with `<ACCEPT/>` alone on the final line.\n"
        "- Otherwise, return brief reasoning followed by a single fenced ```rp block with the "
        "complete improved `.rp` file."
    )
    return "\n\n".join(parts)


__all__ = [
    "DEFAULT_PROMPT_PACK_VERSION",
    "EXEMPLAR_SPECS",
    "EXEMPLAR_SPECS_V2",
    "MAX_PROMPT_PACK_TOKENS",
    "Exemplar",
    "PromptPack",
    "PromptPackVersion",
    "build_critique_user_prompt",
    "build_edit_user_prompt",
    "build_generate_user_prompt",
    "build_repair_user_prompt",
    "compute_prompt_pack_hash",
    "estimate_tokens",
    "load_prompt_pack",
    "strip_rp_comments",
]
