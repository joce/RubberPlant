"""Multi-worker Prompt Pack `v2` synthetic dataset builder (`rp-ai synth-build`, BP.5 §5.2–§5.3).

Produces deterministic, leakage-free, token-budgeted datasets matching the frozen §5.3 JSONL
contracts validated by both `rp-ai synth-validate` and `ml/training/dataset.py`:
- `<out_dir>/train.jsonl`       (SFT multi-turn conversations across all 5 §5.2 slices)
- `<out_dir>/sft_dev.jsonl`     (SFT dev holdout over strictly disjoint `train` topologies)
- `<out_dir>/grpo_train.jsonl`  (Single-turn text-only verifiable CLI-only GRPO tasks)
- `<out_dir>/build_manifest.json`
- `<out_dir>/images/*.png`      (768x768 2x2 contact sheets when rendering is enabled)
"""

from __future__ import annotations

import copy
import json
import math
import random
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from ..agent.extractor import TurnKind, extract_response
from ..agent.prompts import (
    PromptPack,
    build_critique_user_prompt,
    build_edit_user_prompt,
    build_generate_user_prompt,
    build_repair_user_prompt,
    load_prompt_pack,
)
from ..agent.stats_summary import format_stats_summary
from ..bench.assertions import evaluate_assertions
from ..bench.schema import AssertionSpec
from ..bridge import (
    DEFAULT_BUDGET,
    BridgeError,
    CliWorker,
    CliWorkerPool,
    ExecutionBudget,
    ViewerWorker,
    ViewerWorkerPool,
    default_cli_workers,
    find_repo_root,
)
from ..corpus.let_params import RpSyntaxScanError, parse_top_level_lets, rewrite_let_values
from ..corpus.similarity import normalize_rules_tokens
from .captions import (
    UNSEEN_BENCH_BANNED_TOKENS,
    CaptionOverride,
    analyze_param_deltas,
    build_critique_accept_turn,
    build_critique_refine_turn,
    build_generation_assistant_turn,
    build_generation_instruction_and_assertions,
    build_param_edit_assistant_turn,
    build_param_edit_instruction,
    build_repair_draft_turn,
    build_repair_fix_turn,
    build_struct_edit_assistant_turn,
    build_struct_edit_instruction_and_assertions,
    extract_geom_metrics,
    load_caption_overrides,
)
from .sources import (
    ALLOWED_SOURCE_ORIGINS,
    SourceArchetype,
    SourceInventory,
    load_training_sources,
)
from .tokens import (
    CORPUS_TRAIN_GEN_CAP,
    MAX_ASSISTANT_TRAINED_TOKENS,
    MAX_ASSISTANT_TRAINED_TOKENS_THINKING,
    MAX_GRPO_PROMPT_TOKENS,
    MAX_SFT_TOTAL_TOKENS,
    MAX_SFT_TOTAL_TOKENS_THINKING,
    THINK_CLOSE_TAG,
    THINK_OPEN_TAG,
    VISION_TOKENS_PER_IMAGE,
    compute_text_sha256,
    detect_rp_features,
    estimate_grpo_prompt_tokens,
    estimate_sft_record_tokens,
    estimate_text_tokens,
    format_thinking_response,
    parse_sft_thinking_message,
)
from .validate import HeldoutGateContext, load_heldout_gate_context

_WARNING_CODE_RE = re.compile(r"\bwarning\s+(RP03\d\d)\b")
_ASSERTIONS_ADAPTER: TypeAdapter[list[AssertionSpec]] = TypeAdapter(list[AssertionSpec])

# Wire names matching `src/RubberPlant.Synth/Types.fs` (`MutationOp.toWireName`)
PARAM_OPS: tuple[str, ...] = (
    "param_let_single",
    "param_let_multi",
    "param_settings",
    "param_fn_const",
)
PARAM_OP_WEIGHTS: tuple[float, ...] = (0.40, 0.30, 0.20, 0.10)

STRUCT_OPS: tuple[str, ...] = (
    "struct_strip_weight",
    "struct_add_weight",
    "struct_inline_fn",
    "struct_inline_as",
    "struct_strip_query_p",
    "struct_truncate_order",
    "struct_strip_gc_organs",
    "struct_poly_gc_swap",
)

FAULT_OPS: tuple[str, ...] = (
    "fault_syntax",
    "fault_scope",
    "fault_budget_or_domain",
    "fault_warning_or_blank",
)
# BP.6 §4.1: oversample BP.5/A3 top failures (RP0018/RP0019/RP0103 syntax, RP0206 budget, RP0305 GC)
FAULT_OP_WEIGHTS_THINKING: tuple[float, ...] = (0.30, 0.15, 0.25, 0.30)

# Canonical PascalCase op names for provenance readability (matching §5.1 docs)
_OP_PROVENANCE_NAME: dict[str, str] = {
    "alpha_rename": "AlphaRename",
    "param_let_single": "ParamLetSingle",
    "param_let_multi": "ParamLetMulti",
    "param_settings": "ParamSettings",
    "param_fn_const": "ParamFnConst",
    "struct_strip_weight": "StructStripWeight",
    "struct_add_weight": "StructAddWeight",
    "struct_inline_fn": "StructInlineFn",
    "struct_inline_as": "StructInlineAs",
    "struct_strip_query_p": "StructStripQueryP",
    "struct_truncate_order": "StructTruncateOrder",
    "struct_strip_gc_organs": "StructStripGcOrgans",
    "struct_poly_gc_swap": "StructPolyGcSwap",
    "fault_syntax": "FaultSyntax",
    "fault_scope": "FaultScope",
    "fault_budget_or_domain": "FaultBudgetOrDomain",
    "fault_warning_or_blank": "FaultWarningOrBlank",
}

SFT_SLICE_WEIGHTS: dict[str, float] = {
    "param_edit": 0.20,
    "struct_edit": 0.24,
    "generation": 0.20,
    "repair": 0.14,
    "critique": 0.22,
}

# BP.6 §4.1: slightly richer Critique slice (24%) for quantitative Turn-2 verification
SFT_SLICE_WEIGHTS_THINKING: dict[str, float] = {
    "param_edit": 0.20,
    "struct_edit": 0.24,
    "generation": 0.18,
    "repair": 0.14,
    "critique": 0.24,
}

GRPO_SLICE_WEIGHTS: dict[str, float] = {
    "param_edit": 0.35,
    "struct_edit": 0.35,
    "generation": 0.30,
}

RenderContactSheetFn = Callable[[str, Path, int, int], bytes | None]


@dataclass(frozen=True, slots=True)
class PreparedSource:
    """One verified `train`-only source with canonical formatted text, stats, and features."""

    archetype: SourceArchetype
    formatted_source: str
    baseline_stats: dict[str, Any]
    features: frozenset[str]
    max_branch_order: int
    total_primitives: int
    width_max: float
    has_polygon: bool


@dataclass(frozen=True, slots=True)
class SynthBuildConfig:
    """Configuration for `build_synth_dataset` / `rp-ai synth-build`."""

    out_dir: Path
    seed: int = 42
    target_sft: int = 6000
    target_grpo: int = 1000
    target_sft_dev: int | None = None
    ablation_45_only: bool = False
    workers: int | None = None
    render: bool = True
    contact_sheet_size: int = 768
    cli_binary: str | Path | Sequence[str] | None = None
    viewer_binary: str | Path | Sequence[str] | None = None
    captions_json: Path | None = None
    extra_repair_traces: Path | None = None
    repo_root: Path | None = None
    budget: ExecutionBudget = DEFAULT_BUDGET
    cli_timeout_s: float = 15.0
    thinking: bool = False


@dataclass(frozen=True, slots=True)
class SynthBuildReport:
    """Summary returned by `build_synth_dataset` and serialized to `build_manifest.json`."""

    out_dir: str
    seed: int
    ablation_45_only: bool
    render_enabled: bool
    prompt_pack_version: str
    prompt_pack_sha256: str
    train_count: int
    sft_dev_count: int
    grpo_count: int
    images_written: int
    train_slice_counts: dict[str, int]
    sft_dev_slice_counts: dict[str, int]
    grpo_category_counts: dict[str, int]
    origin_counts: dict[str, int]
    skipped_counts: dict[str, int]
    train_family_ids: tuple[str, ...]
    sft_dev_family_ids: tuple[str, ...]
    token_summary: dict[str, Any]
    elapsed_s: float = 0.0
    thinking_mode: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "out_dir": self.out_dir,
            "seed": self.seed,
            "ablation_45_only": self.ablation_45_only,
            "render_enabled": self.render_enabled,
            "thinking_mode": self.thinking_mode,
            "prompt_pack_version": self.prompt_pack_version,
            "prompt_pack_sha256": self.prompt_pack_sha256,
            "counts": {
                "train": self.train_count,
                "sft_dev": self.sft_dev_count,
                "grpo_train": self.grpo_count,
                "images_written": self.images_written,
            },
            "train_slice_counts": dict(self.train_slice_counts),
            "sft_dev_slice_counts": dict(self.sft_dev_slice_counts),
            "grpo_category_counts": dict(self.grpo_category_counts),
            "origin_counts": dict(self.origin_counts),
            "skipped_counts": dict(self.skipped_counts),
            "train_family_ids": list(self.train_family_ids),
            "sft_dev_family_ids": list(self.sft_dev_family_ids),
            "token_summary": self.token_summary,
            "elapsed_s": round(self.elapsed_s, 3),
        }


@dataclass(frozen=True, slots=True)
class _GrpoEvalTask:
    assertions: list[AssertionSpec]
    seed: int


@dataclass
class _DraftRecord:
    """Pre-ID record holding pending renders (`slot -> (src, base_dir, seed, canonical_src)`)."""

    kind: str  # SFT task_kind or GRPO category
    payload: dict[str, Any]
    pending_images: dict[str, tuple[str, Path, int, str]] = field(default_factory=dict)
    # Maps message_idx -> slot_name ("starter" or "turn1") for attaching ImagePartSpec
    image_slots_by_msg: dict[int, str] = field(default_factory=dict)


def _adaptive_batch_size(
    remaining: int,
    round_idx: int,
    accepted_so_far: int,
    attempted_so_far: int,
) -> int:
    """Compute adaptive oversampling batch size (1.2x in round 0, scaling up on retries)."""
    if remaining <= 0:
        return 0
    if round_idx == 0:
        return max(remaining + 2, math.ceil(remaining * 1.2))
    yield_rate = max(0.30, accepted_so_far / max(1, attempted_so_far))
    scaled = math.ceil((remaining * 1.25) / yield_rate)
    return min(max(remaining * 3, remaining + 8), max(remaining + 3, scaled))


def _cap_other_refine_target(
    refine_target: int,
    param_built: int,
    *,
    has_param_sources: bool,
) -> int:
    """Cap non-param Refine slots so `param / (param + other) >= 0.45` holds even on shortfall."""
    if refine_target <= 0:
        return 0
    if not has_param_sources:
        return refine_target
    remaining = max(0, refine_target - param_built)
    # param / (param + other) >= 9/20  <=>  other <= floor(11 * param / 9)
    max_other = (11 * max(0, param_built)) // 9
    return min(remaining, max_other)


def _allocate_targets(total: int, weights: Mapping[str, float]) -> dict[str, int]:
    """Allocate integer counts summing to `total`, ensuring >=1/slice when possible."""
    keys = list(weights.keys())
    if total <= 0:
        return {k: 0 for k in keys}
    if total < len(keys):
        out = {k: 0 for k in keys}
        for k in keys[:total]:
            out[k] = 1
        return out

    raw = {k: max(1.0, total * weights[k]) for k in keys}
    out = {k: int(math.floor(v)) for k, v in raw.items()}
    diff = total - sum(out.values())
    if diff > 0:
        fracs = sorted(keys, key=lambda k: (-(raw[k] - out[k]), k))
        for k in fracs[:diff]:
            out[k] += 1
    elif diff < 0:
        reducible = sorted(keys, key=lambda k: (-out[k], k))
        idx = 0
        while diff < 0:
            k = reducible[idx % len(reducible)]
            if out[k] > 1:
                out[k] -= 1
                diff += 1
            idx += 1
    return out


def _split_diag_lines(stderr: str) -> list[str]:
    return [ln.strip() for ln in stderr.replace("\r\n", "\n").split("\n") if ln.strip()]


def _extract_warnings(stderr: str) -> list[str]:
    return [ln for ln in _split_diag_lines(stderr) if _WARNING_CODE_RE.search(ln)]


def _eval_clean_stats(
    worker: CliWorker,
    source: str,
    *,
    base_dir: Path,
    seed: int,
    budget: ExecutionBudget,
) -> dict[str, Any] | None:
    """Verify `source` compiles with 0 warnings and returns finite non-empty geometry stats."""
    chk = worker.check(source=source, base_dir=base_dir)
    if not chk.ok or _extract_warnings(chk.stderr):
        return None
    st_resp = worker.stats(
        source=source,
        base_dir=base_dir,
        args=["--seed", str(seed)],
        budget=budget,
    )
    if not st_resp.ok or _extract_warnings(st_resp.stderr):
        return None
    stats = st_resp.json_stdout()
    m = extract_geom_metrics(stats)
    if m["total_primitives"] < 1:
        return None
    geom = stats.get("geometry")
    if not isinstance(geom, dict) or not isinstance(geom.get("bbox"), dict):
        return None
    if m["height"] <= 0.0 and m["crown_width"] <= 0.0:
        return None
    return stats


def _diagnose_broken_source(
    worker: CliWorker,
    broken_source: str,
    *,
    base_dir: Path,
    seed: int,
    budget: ExecutionBudget,
) -> tuple[str, list[str]] | None:
    """Run real `check` -> `stats` on a faulted `.rp` to obtain `(status, diagnostics)`."""
    chk = worker.check(source=broken_source, base_dir=base_dir)
    chk_warns = _extract_warnings(chk.stderr)
    if not chk.ok:
        diags = _split_diag_lines(chk.stderr) or ["rubberplant check failed"]
        return "compile_error", diags

    st_resp = worker.stats(
        source=broken_source,
        base_dir=base_dir,
        args=["--seed", str(seed)],
        budget=budget,
    )
    st_warns = _extract_warnings(st_resp.stderr)
    if not st_resp.ok:
        diags = _split_diag_lines(st_resp.stderr) or ["rubberplant stats failed"]
        is_budget = "RP0206" in st_resp.stderr or "RP0207" in st_resp.stderr
        return ("budget_exceeded" if is_budget else "runtime_error"), diags

    all_warns = list(dict.fromkeys(chk_warns + st_warns))
    if all_warns:
        return "warning", all_warns

    stats = st_resp.json_stdout()
    m = extract_geom_metrics(stats)
    if m["total_primitives"] < 1 or (m["height"] <= 0.0 and m["crown_width"] <= 0.0):
        return "empty_geometry", [
            "model produced 0 geometry primitives (no segments, polygons, GCs, or surfaces)"
        ]
    return None


def _prepare_single_source(
    worker: CliWorker,
    arch: SourceArchetype,
    *,
    repo_root: Path,
    budget: ExecutionBudget,
) -> PreparedSource | None:
    base_dir = (repo_root / arch.base_dir).resolve()
    try:
        fmt_resp = worker.fmt(source=arch.source_text)
    except BridgeError:
        return None
    if not fmt_resp.ok or not fmt_resp.stdout.strip():
        return None
    formatted = fmt_resp.stdout.replace("\r\n", "\n")
    if not formatted.endswith("\n"):
        formatted += "\n"

    try:
        stats = _eval_clean_stats(
            worker, formatted, base_dir=base_dir, seed=arch.default_seed, budget=budget
        )
    except BridgeError:
        return None
    if stats is None:
        return None

    geom = stats.get("geometry", {})
    bbox = geom.get("bbox") or {}
    ext = bbox.get("extent") or [0.0, 0.0, 0.0]
    # For abop_example, enforce true 3D extent & >= 5 primitives automatically
    if arch.origin == "abop_example" and not (
        isinstance(ext, list) and len(ext) == 3 and all(float(v) > 1e-4 for v in ext)
    ):
        return None

    m = extract_geom_metrics(stats)
    if m["total_primitives"] < 5:
        return None

    feats = frozenset(detect_rp_features(formatted))
    return PreparedSource(
        archetype=arch,
        formatted_source=formatted,
        baseline_stats=stats,
        features=feats,
        max_branch_order=int(m["max_branch_order"]),
        total_primitives=int(m["total_primitives"]),
        width_max=m["width_max"],
        has_polygon=("{" in formatted and "}" in formatted),
    )


def _eligible_struct_ops(
    prep: PreparedSource,
    ops: Sequence[str] = STRUCT_OPS,
) -> list[str]:
    """Filter structural mutators to those applicable to `prep` to avoid wasted CLI RPCs."""
    checks: dict[str, bool] = {
        "struct_strip_weight": "weight" in prep.features,
        "struct_add_weight": "weight" not in prep.features,
        "struct_inline_fn": "fn" in prep.features,
        "struct_inline_as": "as" in prep.features,
        "struct_strip_query_p": "?P" in prep.features,
        "struct_truncate_order": prep.max_branch_order >= 2,
        "struct_strip_gc_organs": (
            "StartGC" in prep.features and "ContourCircle" in prep.features
        ),
        "struct_poly_gc_swap": (
            prep.has_polygon or "ContourCup" in prep.features or "ContourV" in prep.features
        ),
    }
    return [op for op in ops if checks.get(op, False)]


def _detect_blade_contour(source: str, target_rule: str = "") -> str | None:
    """Detect the active swept-blade contour (`ContourCup` or `ContourV`) in `source`."""
    feats = detect_rp_features(source)
    has_cup = "ContourCup" in feats
    has_v = "ContourV" in feats
    if has_cup and has_v and target_rule:
        # Prefer the contour mentioned closest to `target_rule` when both exist in the file
        for line in source.splitlines():
            if target_rule in line:
                if "ContourCup" in line:
                    return "ContourCup"
                if "ContourV" in line:
                    return "ContourV"
    if has_cup:
        return "ContourCup"
    if has_v:
        return "ContourV"
    return None


def _passes_multi_seed_distinct(
    worker: CliWorker,
    *,
    assertions_raw: Sequence[Mapping[str, Any]],
    after_source: str,
    after_stats: Mapping[str, Any],
    starter_source: str,
    starter_stats: Mapping[str, Any],
    base_dir: Path,
    seed: int,
    budget: ExecutionBudget,
) -> bool:
    """Verify any `multi_seed_distinct` assertion in `assertions_raw` passes via live CLI."""
    ms_specs = [a for a in assertions_raw if a.get("kind") == "multi_seed_distinct"]
    if not ms_specs:
        return True
    parsed_ms = _ASSERTIONS_ADAPTER.validate_python(ms_specs)
    ms_outcomes = evaluate_assertions(
        _GrpoEvalTask(assertions=parsed_ms, seed=seed),  # type: ignore[arg-type]
        candidate_source=after_source,
        candidate_stats=after_stats,
        base_dir=base_dir,
        cli=worker,
        viewer=None,
        budget=budget,
        starter_source=starter_source,
        starter_stats=starter_stats,
    )
    return bool(ms_outcomes) and all(o.passed for o in ms_outcomes)


def _index_sources_by_struct_op(
    sources: Sequence[PreparedSource],
) -> dict[str, list[PreparedSource]]:
    """Pre-bucket prepared sources by structural op eligibility for fast, balanced yield."""
    buckets: dict[str, list[PreparedSource]] = {op: [] for op in STRUCT_OPS}
    for src in sources:
        for op in _eligible_struct_ops(src, STRUCT_OPS):
            buckets[op].append(src)
    return buckets


def _apply_alpha_rename_pair(
    worker: CliWorker,
    before_src: str,
    after_src: str,
    metadata: dict[str, Any],
    rename_seed: int,
) -> tuple[str, str, dict[str, Any], bool]:
    """Apply identical `AlphaRename` bijection to `(before_src, after_src)` & remap metadata."""
    rb = worker.mutate(before_src, "alpha_rename", seed=rename_seed)
    ra = worker.mutate(after_src, "alpha_rename", seed=rename_seed)
    if not (rb.ok and ra.ok and rb.after and ra.after):
        return before_src, after_src, metadata, False
    map_b = rb.metadata.get("rename_map")
    map_a = ra.metadata.get("rename_map")
    if not isinstance(map_b, dict) or map_b != map_a:
        return before_src, after_src, metadata, False

    remapped = copy.deepcopy(metadata)
    if isinstance(remapped.get("changes"), list):
        for ch in remapped["changes"]:
            if isinstance(ch, dict) and isinstance(ch.get("name"), str):
                ch["name"] = map_b.get(ch["name"], ch["name"])
    if isinstance(remapped.get("fn"), str):
        remapped["fn"] = map_b.get(remapped["fn"], remapped["fn"])
    return rb.after, ra.after, remapped, True


def _verify_grpo_assertions_and_nontrivial(
    worker: CliWorker,
    *,
    category: str,
    assertions_raw: list[dict[str, Any]],
    after_source: str,
    after_stats: dict[str, Any],
    starter_source: str | None,
    starter_stats: dict[str, Any] | None,
    base_dir: Path,
    seed: int,
    budget: ExecutionBudget,
) -> list[dict[str, Any]] | None:
    """Verify `after_source` passes all assertions and `starter_source` fails >=1 target."""
    am = extract_geom_metrics(after_stats)
    # Match GRPO Gate 3 requirements strictly (`total_primitives >= 20`, `width_max > 0`)
    if am["total_primitives"] < 20 or am["width_max"] <= 0.0:
        return None

    try:
        parsed = _ASSERTIONS_ADAPTER.validate_python(assertions_raw)
    except Exception:
        return None

    if not parsed or not any(a.role == "target" for a in parsed):
        return None
    if any(a.kind.startswith("silhouette_") for a in parsed):
        return None

    # On param_edit, verify ground-truth satisfies GRPO's anti-cheat rule-similarity floor (>= 0.90)
    if (
        category == "param_edit"
        and starter_source is not None
        and normalize_rules_tokens(starter_source) != normalize_rules_tokens(after_source)
    ):
        return None

    task_view = _GrpoEvalTask(assertions=parsed, seed=seed)
    outcomes = evaluate_assertions(
        task_view,  # type: ignore[arg-type]
        candidate_source=after_source,
        candidate_stats=after_stats,
        base_dir=base_dir,
        cli=worker,
        viewer=None,
        budget=budget,
        starter_source=starter_source,
        starter_stats=starter_stats,
    )
    if not outcomes or not all(o.passed for o in outcomes):
        return None

    # For edits, verify unchanged starter fails at least one `role="target"` assertion
    if (
        category in ("param_edit", "struct_edit")
        and starter_source is not None
        and starter_stats is not None
    ):
        starter_outcomes = evaluate_assertions(
            task_view,  # type: ignore[arg-type]
            candidate_source=starter_source,
            candidate_stats=starter_stats,
            base_dir=base_dir,
            cli=worker,
            viewer=None,
            budget=budget,
            starter_source=starter_source,
            starter_stats=starter_stats,
        )
        target_starter = [o for o in starter_outcomes if o.role == "target"]
        if not target_starter or all(o.passed for o in target_starter):
            return None

    return [a.model_dump(mode="json", exclude_none=True) for a in parsed]


def _check_sft_record_valid(
    messages: list[dict[str, Any]],
    *,
    num_pending_images: int = 0,
    thinking: bool = False,
) -> tuple[bool, dict[str, int], str]:
    """Verify extractor compliance, thinking contract, and token budgets before accepting."""
    max_asst_toks = (
        MAX_ASSISTANT_TRAINED_TOKENS_THINKING if thinking else MAX_ASSISTANT_TRAINED_TOKENS
    )
    max_total_toks = MAX_SFT_TOTAL_TOKENS_THINKING if thinking else MAX_SFT_TOTAL_TOKENS
    last_asst_idx = max(
        (idx for idx, m in enumerate(messages) if m["role"] == "assistant"),
        default=-1,
    )
    if thinking and (last_asst_idx != len(messages) - 1 or not messages[last_asst_idx]["train"]):
        return False, {}, "thinking_final_turn_not_trained_assistant"

    last_user_text = ""
    for m_idx, msg in enumerate(messages):
        role = msg["role"]
        text = "\n".join(p["text"] for p in msg["parts"] if p["type"] == "text")
        if role == "user":
            last_user_text = text
        elif role == "assistant":
            if not thinking:
                if THINK_OPEN_TAG in text or THINK_CLOSE_TAG in text:
                    return False, {}, "unexpected_thinking_tag_in_non_thinking_mode"
            elif m_idx != last_asst_idx:
                if msg["train"]:
                    return False, {}, "thinking_non_final_trained"
                if THINK_OPEN_TAG in text or THINK_CLOSE_TAG in text:
                    return False, {}, "thinking_tag_in_non_final"
            if msg["train"]:
                s = last_user_text.lstrip()
                if s.startswith(("Critique:", "First Visual Critique:")):
                    tkind: TurnKind = "critique"
                elif s.startswith(("Repair required", "Final Repair required")):
                    tkind = "repair"
                else:
                    tkind = "draft"
                extract_body = text
                if thinking:
                    _tb, ans_body, think_err = parse_sft_thinking_message(text)
                    if think_err is not None:
                        return False, {}, f"thinking_error:{think_err}"
                    extract_body = ans_body
                ext = extract_response(extract_body, turn_kind=tkind)
                if ext.kind == "extract_error":
                    return False, {}, f"extractor_error:{ext.error}"

    toks = estimate_sft_record_tokens(messages)
    # Include planned images that will be attached right before serialization
    est_total = toks["total"] + num_pending_images * VISION_TOKENS_PER_IMAGE
    est_vision = toks["vision"] + num_pending_images * VISION_TOKENS_PER_IMAGE
    if toks["max_assistant_turn"] > max_asst_toks:
        return False, {}, "assistant_turn_token_overflow"
    if est_total > max_total_toks:
        return False, {}, "total_token_overflow"

    return (
        True,
        {
            "total": est_total,
            "vision": est_vision,
            "assistant_trained": toks["assistant_trained"],
        },
        "",
    )


def _build_param_edit_candidate(
    worker: CliWorker,
    *,
    prep: PreparedSource,
    op: str,
    job_seed: int,
    pack: PromptPack,
    repo_root: Path,
    budget: ExecutionBudget,
    render: bool,
    for_grpo: bool,
    captions: Mapping[str, CaptionOverride],
    thinking: bool = False,
) -> tuple[_DraftRecord | None, str]:
    rng = random.Random(job_seed)
    arch = prep.archetype
    base_dir = (repo_root / arch.base_dir).resolve()
    bounds = arch.bounds_list if arch.bounds_list else None

    res = worker.mutate(prep.formatted_source, op, seed=job_seed, bounds=bounds)
    if not res.ok or not res.before or not res.after:
        return None, "mutator_not_applicable"

    before_src = res.before
    before_canonical = res.before  # AlphaRename is bit-identical in 3D geometry
    after_src = res.after
    meta = dict(res.metadata)
    ops_used = [_OP_PROVENANCE_NAME[op]]

    # Composition order (§3.3): ParamMutate FIRST, then optional identical AlphaRename
    if rng.random() < 0.40:
        ren_seed = rng.randint(1, 2_000_000_000)
        b_ren, a_ren, m_ren, renamed_ok = _apply_alpha_rename_pair(
            worker, before_src, after_src, meta, ren_seed
        )
        if renamed_ok:
            before_src, after_src, meta = b_ren, a_ren, m_ren
            ops_used.append("AlphaRename")

    before_stats = _eval_clean_stats(
        worker, before_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
    )
    after_stats = _eval_clean_stats(
        worker, after_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
    )
    if before_stats is None or after_stats is None:
        return None, "stats_failed"

    delta = analyze_param_deltas(before_stats, after_stats, min_rel_delta=0.10)
    if not delta.meaningful:
        return None, "param_delta_too_small"

    cap_key = f"param_edit:{arch.family_id}:{op}:{job_seed}"
    override = captions.get(cap_key)
    instruction, assertions_raw = build_param_edit_instruction(
        arch, op, meta, before_stats, after_stats, rng, override=override
    )

    if for_grpo:
        verified_assertions = _verify_grpo_assertions_and_nontrivial(
            worker,
            category="param_edit",
            assertions_raw=assertions_raw,
            after_source=after_src,
            after_stats=after_stats,
            starter_source=before_src,
            starter_stats=before_stats,
            base_dir=base_dir,
            seed=arch.default_seed,
            budget=budget,
        )
        if verified_assertions is None:
            return None, "grpo_assertion_failed"

        user_text = build_edit_user_prompt(
            before_src,
            instruction,
            starter_stats_summary=format_stats_summary(before_stats),
            has_starter_image=False,
        )
        prompt_msgs = [
            {"role": "system", "parts": [{"type": "text", "text": pack.system_prompt}]},
            {"role": "user", "parts": [{"type": "text", "text": user_text}]},
        ]
        ptoks = estimate_grpo_prompt_tokens(prompt_msgs)
        if ptoks["total"] > MAX_GRPO_PROMPT_TOKENS:
            return None, "grpo_prompt_token_overflow"

        payload = {
            "id": "",
            "schema_version": 1,
            "category": "param_edit",
            "prompt_pack_version": "v2",
            "prompt_pack_sha256": pack.sha256,
            "base_dir": arch.base_dir,
            "prompt_messages": prompt_msgs,
            "starter_source": before_src,
            "starter_stats": before_stats,
            "seed": arch.default_seed,
            "assertions": verified_assertions,
            "provenance": {
                "origin": arch.origin,
                "source_family_ids": [arch.family_id],
                "mutation_ops": ops_used,
                "seed": job_seed,
            },
            "estimated_tokens": ptoks,
        }
        return _DraftRecord(kind="param_edit", payload=payload), ""

    # SFT `param_edit`: attach starter.png on ~75% when rendering enabled
    attach_img = render and (rng.random() < 0.75)
    user_text = build_edit_user_prompt(
        before_src,
        instruction,
        starter_stats_summary=format_stats_summary(before_stats),
        has_starter_image=attach_img,
    )
    asst_text = build_param_edit_assistant_turn(
        op,
        meta,
        before_stats,
        after_stats,
        after_src,
        override=override,
        thinking=thinking,
        rng=rng,
        instruction=instruction,
    )
    messages = [
        {"role": "system", "train": False, "parts": [{"type": "text", "text": pack.system_prompt}]},
        {"role": "user", "train": False, "parts": [{"type": "text", "text": user_text}]},
        {"role": "assistant", "train": True, "parts": [{"type": "text", "text": asst_text}]},
    ]
    ok, est, reason = _check_sft_record_valid(
        messages, num_pending_images=1 if attach_img else 0, thinking=thinking
    )
    if not ok and attach_img and reason == "total_token_overflow":
        # Retry text-only if image pushed over token budget
        attach_img = False
        user_text = build_edit_user_prompt(
            before_src,
            instruction,
            starter_stats_summary=format_stats_summary(before_stats),
            has_starter_image=False,
        )
        messages[1]["parts"][0]["text"] = user_text
        ok, est, reason = _check_sft_record_valid(
            messages, num_pending_images=0, thinking=thinking
        )
    if not ok:
        return None, reason

    payload = {
        "id": "",
        "schema_version": 1,
        "task_kind": "param_edit",
        "prompt_pack_version": "v2",
        "prompt_pack_sha256": pack.sha256,
        "messages": messages,
        "provenance": {
            "origin": arch.origin,
            "source_family_ids": [arch.family_id],
            "mutation_ops": ops_used,
            "seed": job_seed,
        },
        "estimated_tokens": est,
    }
    pending = (
        {"starter": (before_src, base_dir, arch.default_seed, before_canonical)}
        if attach_img
        else {}
    )
    slots = {1: "starter"} if attach_img else {}
    return (
        _DraftRecord(
            kind="param_edit", payload=payload, pending_images=pending, image_slots_by_msg=slots
        ),
        "",
    )


def _build_struct_edit_candidate(
    worker: CliWorker,
    *,
    prep: PreparedSource,
    op: str,
    job_seed: int,
    pack: PromptPack,
    repo_root: Path,
    budget: ExecutionBudget,
    render: bool,
    for_grpo: bool,
    captions: Mapping[str, CaptionOverride],
    thinking: bool = False,
) -> tuple[_DraftRecord | None, str]:
    rng = random.Random(job_seed)
    arch = prep.archetype
    base_dir = (repo_root / arch.base_dir).resolve()

    working_src = prep.formatted_source
    ops_used: list[str] = []

    # For Struct*, apply optional AlphaRename FIRST so Before, After & MetadataJson align
    if rng.random() < 0.40:
        ren_seed = rng.randint(1, 2_000_000_000)
        ren_res = worker.mutate(working_src, "alpha_rename", seed=ren_seed)
        if ren_res.ok and ren_res.after:
            working_src = ren_res.after
            ops_used.append("AlphaRename")

    res = worker.mutate(working_src, op, seed=job_seed)
    if not res.ok or not res.before or not res.after:
        return None, "mutator_not_applicable"
    ops_used.append(_OP_PROVENANCE_NAME[op])

    before_src = res.before
    # For forward `struct_add_weight`, `before` is the unmodified starter (geometry matches pre-ren)
    before_canonical = prep.formatted_source if op == "struct_add_weight" else before_src
    after_src = res.after
    meta = dict(res.metadata)

    before_stats = _eval_clean_stats(
        worker, before_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
    )
    after_stats = _eval_clean_stats(
        worker, after_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
    )
    if before_stats is None or after_stats is None:
        return None, "stats_failed"

    cap_key = f"struct_edit:{arch.family_id}:{op}:{job_seed}"
    override = captions.get(cap_key)
    instruction, assertions_raw = build_struct_edit_instruction_and_assertions(
        arch, op, meta, before_stats, after_stats, rng, override=override
    )

    # For stochastic `weight` edits, verify genuine multi-seed variation in BOTH SFT and GRPO
    if (
        op in ("struct_add_weight", "struct_strip_weight")
        and not for_grpo
        and not _passes_multi_seed_distinct(
            worker,
            assertions_raw=assertions_raw,
            after_source=after_src,
            after_stats=after_stats,
            starter_source=before_src,
            starter_stats=before_stats,
            base_dir=base_dir,
            seed=arch.default_seed,
            budget=budget,
        )
    ):
        return None, "multi_seed_not_distinct"

    if for_grpo:
        verified_assertions = _verify_grpo_assertions_and_nontrivial(
            worker,
            category="struct_edit",
            assertions_raw=assertions_raw,
            after_source=after_src,
            after_stats=after_stats,
            starter_source=before_src,
            starter_stats=before_stats,
            base_dir=base_dir,
            seed=arch.default_seed,
            budget=budget,
        )
        # Fallback for y-dependent `?P` rules where `crown_prune` doesn't fire laterally
        if (
            verified_assertions is None
            and op == "struct_strip_query_p"
            and any(
                a.get("kind") == "query_boundary_response" and a.get("mode") == "crown_prune"
                for a in assertions_raw
            )
        ):
            fb_instr, fb_assertions = build_struct_edit_instruction_and_assertions(
                arch,
                op,
                meta,
                before_stats,
                after_stats,
                rng,
                override=override,
                query_mode_override="ground_prune",
            )
            verified_assertions = _verify_grpo_assertions_and_nontrivial(
                worker,
                category="struct_edit",
                assertions_raw=fb_assertions,
                after_source=after_src,
                after_stats=after_stats,
                starter_source=before_src,
                starter_stats=before_stats,
                base_dir=base_dir,
                seed=arch.default_seed,
                budget=budget,
            )
            if verified_assertions is not None:
                instruction = fb_instr
        if verified_assertions is None:
            return None, "grpo_assertion_failed"

        user_text = build_edit_user_prompt(
            before_src,
            instruction,
            starter_stats_summary=format_stats_summary(before_stats),
            has_starter_image=False,
        )
        prompt_msgs = [
            {"role": "system", "parts": [{"type": "text", "text": pack.system_prompt}]},
            {"role": "user", "parts": [{"type": "text", "text": user_text}]},
        ]
        ptoks = estimate_grpo_prompt_tokens(prompt_msgs)
        if ptoks["total"] > MAX_GRPO_PROMPT_TOKENS:
            return None, "grpo_prompt_token_overflow"

        payload = {
            "id": "",
            "schema_version": 1,
            "category": "struct_edit",
            "prompt_pack_version": "v2",
            "prompt_pack_sha256": pack.sha256,
            "base_dir": arch.base_dir,
            "prompt_messages": prompt_msgs,
            "starter_source": before_src,
            "starter_stats": before_stats,
            "seed": arch.default_seed,
            "assertions": verified_assertions,
            "provenance": {
                "origin": arch.origin,
                "source_family_ids": [arch.family_id],
                "mutation_ops": ops_used,
                "seed": job_seed,
            },
            "estimated_tokens": ptoks,
        }
        return _DraftRecord(kind="struct_edit", payload=payload), ""

    attach_img = render and (rng.random() < 0.75)
    user_text = build_edit_user_prompt(
        before_src,
        instruction,
        starter_stats_summary=format_stats_summary(before_stats),
        has_starter_image=attach_img,
    )
    asst_text = build_struct_edit_assistant_turn(
        op,
        meta,
        before_stats,
        after_stats,
        after_src,
        override=override,
        thinking=thinking,
        rng=rng,
    )
    messages = [
        {"role": "system", "train": False, "parts": [{"type": "text", "text": pack.system_prompt}]},
        {"role": "user", "train": False, "parts": [{"type": "text", "text": user_text}]},
        {"role": "assistant", "train": True, "parts": [{"type": "text", "text": asst_text}]},
    ]
    ok, est, reason = _check_sft_record_valid(
        messages, num_pending_images=1 if attach_img else 0, thinking=thinking
    )
    if not ok and attach_img and reason == "total_token_overflow":
        attach_img = False
        user_text = build_edit_user_prompt(
            before_src,
            instruction,
            starter_stats_summary=format_stats_summary(before_stats),
            has_starter_image=False,
        )
        messages[1]["parts"][0]["text"] = user_text
        ok, est, reason = _check_sft_record_valid(
            messages, num_pending_images=0, thinking=thinking
        )
    if not ok:
        return None, reason

    payload = {
        "id": "",
        "schema_version": 1,
        "task_kind": "struct_edit",
        "prompt_pack_version": "v2",
        "prompt_pack_sha256": pack.sha256,
        "messages": messages,
        "provenance": {
            "origin": arch.origin,
            "source_family_ids": [arch.family_id],
            "mutation_ops": ops_used,
            "seed": job_seed,
        },
        "estimated_tokens": est,
    }
    pending = (
        {"starter": (before_src, base_dir, arch.default_seed, before_canonical)}
        if attach_img
        else {}
    )
    slots = {1: "starter"} if attach_img else {}
    return (
        _DraftRecord(
            kind="struct_edit", payload=payload, pending_images=pending, image_slots_by_msg=slots
        ),
        "",
    )


def _build_generation_candidate(
    worker: CliWorker,
    *,
    prep: PreparedSource,
    variant_idx: int,
    job_seed: int,
    pack: PromptPack,
    repo_root: Path,
    budget: ExecutionBudget,
    for_grpo: bool,
    banned_tokens: frozenset[str],
    captions: Mapping[str, CaptionOverride],
    thinking: bool = False,
) -> tuple[_DraftRecord | None, str]:
    rng = random.Random(job_seed)
    arch = prep.archetype
    base_dir = (repo_root / arch.base_dir).resolve()

    target_src = prep.formatted_source
    ops_used: list[str] = []

    # Manifest-bounded parameter variation on variants >= 1 for geometric diversity.
    # Deliberately NO AlphaRename on from-scratch generation targets: preserving clean
    # semantic botanical identifiers (`trunk_h`, `petal_w`, `LeafBlade`) strongly improves
    # 4B spatial planning and avoids opaque `_y_6` symbol leakage.
    if variant_idx >= 1 and arch.bounds_list and rng.random() < 0.60:
        p_res = worker.mutate(
            target_src, "param_let_single", seed=job_seed, bounds=arch.bounds_list
        )
        if p_res.ok and p_res.after:
            target_src = p_res.after
            ops_used.append("ParamLetSingle")

    target_stats = _eval_clean_stats(
        worker, target_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
    )
    if target_stats is None:
        return None, "stats_failed"

    cap_key = f"generation:{arch.family_id}:{variant_idx}:{job_seed}"
    override = captions.get(cap_key)
    instruction, assertions_raw = build_generation_instruction_and_assertions(
        arch,
        target_stats,
        target_src,
        rng,
        banned_tokens=banned_tokens,
        override=override,
    )
    user_text = build_generate_user_prompt(instruction)

    if for_grpo:
        verified_assertions = _verify_grpo_assertions_and_nontrivial(
            worker,
            category="generation",
            assertions_raw=assertions_raw,
            after_source=target_src,
            after_stats=target_stats,
            starter_source=None,
            starter_stats=None,
            base_dir=base_dir,
            seed=arch.default_seed,
            budget=budget,
        )
        if verified_assertions is None:
            return None, "grpo_assertion_failed"

        prompt_msgs = [
            {"role": "system", "parts": [{"type": "text", "text": pack.system_prompt}]},
            {"role": "user", "parts": [{"type": "text", "text": user_text}]},
        ]
        ptoks = estimate_grpo_prompt_tokens(prompt_msgs)
        if ptoks["total"] > MAX_GRPO_PROMPT_TOKENS:
            return None, "grpo_prompt_token_overflow"

        payload = {
            "id": "",
            "schema_version": 1,
            "category": "generation",
            "prompt_pack_version": "v2",
            "prompt_pack_sha256": pack.sha256,
            "base_dir": arch.base_dir,
            "prompt_messages": prompt_msgs,
            "starter_source": None,
            "starter_stats": None,
            "seed": arch.default_seed,
            "assertions": verified_assertions,
            "provenance": {
                "origin": arch.origin,
                "source_family_ids": [arch.family_id],
                "mutation_ops": ops_used,
                "seed": job_seed,
            },
            "estimated_tokens": ptoks,
        }
        return _DraftRecord(kind="generation", payload=payload), ""

    asst_text = build_generation_assistant_turn(
        arch,
        target_stats,
        target_src,
        override=override,
        thinking=thinking,
        rng=rng,
        instruction=instruction,
        banned_tokens=banned_tokens,
    )
    messages = [
        {"role": "system", "train": False, "parts": [{"type": "text", "text": pack.system_prompt}]},
        {"role": "user", "train": False, "parts": [{"type": "text", "text": user_text}]},
        {"role": "assistant", "train": True, "parts": [{"type": "text", "text": asst_text}]},
    ]
    ok, est, reason = _check_sft_record_valid(messages, num_pending_images=0, thinking=thinking)
    if not ok:
        return None, reason

    payload = {
        "id": "",
        "schema_version": 1,
        "task_kind": "generation",
        "prompt_pack_version": "v2",
        "prompt_pack_sha256": pack.sha256,
        "messages": messages,
        "provenance": {
            "origin": arch.origin,
            "source_family_ids": [arch.family_id],
            "mutation_ops": ops_used,
            "seed": job_seed,
        },
        "estimated_tokens": est,
    }
    return _DraftRecord(kind="generation", payload=payload), ""


def _build_repair_candidate(
    worker: CliWorker,
    *,
    prep: PreparedSource,
    fault_op: str,
    job_seed: int,
    pack: PromptPack,
    repo_root: Path,
    budget: ExecutionBudget,
    render: bool,
    banned_tokens: frozenset[str],
    captions: Mapping[str, CaptionOverride],
    thinking: bool = False,
    allowed_refine_strategies: Sequence[str] | None = None,
) -> tuple[_DraftRecord | None, str]:
    rng = random.Random(job_seed)
    arch = prep.archetype
    base_dir = (repo_root / arch.base_dir).resolve()

    clean_src = prep.formatted_source
    ops_used: list[str] = []

    # 50% edit-mode repair (only edit-mode repair applies optional AlphaRename; generation-mode
    # repair keeps clean semantic botanical names).
    use_edit = bool(arch.bounds_list) and (rng.random() < 0.50)
    if use_edit and rng.random() < 0.35:
        ren = worker.mutate(clean_src, "alpha_rename", seed=job_seed + 31)
        if ren.ok and ren.after:
            clean_src = ren.after
            ops_used.append("AlphaRename")

    f_res = worker.mutate(clean_src, fault_op, seed=job_seed)
    if not f_res.ok or not f_res.before or not f_res.after:
        return None, "fault_not_applicable"
    ops_used.append(_OP_PROVENANCE_NAME[fault_op])

    broken_src = f_res.before
    fixed_src = f_res.after
    meta = dict(f_res.metadata)

    # Capture REAL `rubberplant check` / `stats` diagnostics on `broken_src`
    diag_res = _diagnose_broken_source(
        worker, broken_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
    )
    if diag_res is None:
        return None, "broken_source_unexpectedly_clean"
    status, diagnostics = diag_res

    clean_stats = _eval_clean_stats(
        worker, fixed_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
    )
    if clean_stats is None:
        return None, "clean_stats_failed"

    cap_key = f"repair:{arch.family_id}:{fault_op}:{job_seed}"
    override = captions.get(cap_key)

    starter_src: str | None = None
    starter_stats: dict[str, Any] | None = None
    turn1_user_text = ""
    attach_starter_img = False

    if use_edit and arch.bounds_list:
        p_res = worker.mutate(fixed_src, "param_let_single", seed=job_seed + 71)
        if p_res.ok and p_res.after:
            cand_starter = p_res.after
            cand_stats = _eval_clean_stats(
                worker, cand_starter, base_dir=base_dir, seed=arch.default_seed, budget=budget
            )
            if cand_stats is not None:
                delta = analyze_param_deltas(cand_stats, clean_stats, min_rel_delta=0.08)
                if delta.meaningful:
                    starter_src = cand_starter
                    starter_stats = cand_stats
                    instr, _ = build_param_edit_instruction(
                        arch, "param_let_single", {}, cand_stats, clean_stats, rng
                    )
                    attach_starter_img = render and (rng.random() < 0.65)
                    turn1_user_text = build_edit_user_prompt(
                        starter_src,
                        instr,
                        starter_stats_summary=format_stats_summary(starter_stats),
                        has_starter_image=attach_starter_img,
                    )

    if not turn1_user_text:
        if "AlphaRename" in ops_used:
            # Never leak AlphaRename symbols into generation-mode repair on starter fallback
            return None, "edit_repair_starter_unavailable"
        instr, _ = build_generation_instruction_and_assertions(
            arch, clean_stats, fixed_src, rng, banned_tokens=banned_tokens
        )
        turn1_user_text = build_generate_user_prompt(instr)
        attach_starter_img = False

    turn1_asst = build_repair_draft_turn(broken_src, rng)
    turn2_user = build_repair_user_prompt(
        attempt_source=broken_src,
        status=status,
        diagnostics=diagnostics,
        is_final_repair=False,
    )
    turn2_asst = build_repair_fix_turn(
        fault_op,
        meta,
        status,
        diagnostics,
        clean_stats,
        fixed_src,
        override=override,
        thinking=thinking,
        rng=rng,
        banned_tokens=banned_tokens if starter_src is None else None,
    )

    messages = [
        {"role": "system", "train": False, "parts": [{"type": "text", "text": pack.system_prompt}]},
        {"role": "user", "train": False, "parts": [{"type": "text", "text": turn1_user_text}]},
        {"role": "assistant", "train": False, "parts": [{"type": "text", "text": turn1_asst}]},
        {"role": "user", "train": False, "parts": [{"type": "text", "text": turn2_user}]},
        {"role": "assistant", "train": True, "parts": [{"type": "text", "text": turn2_asst}]},
    ]
    ok, est, reason = _check_sft_record_valid(
        messages, num_pending_images=1 if attach_starter_img else 0, thinking=thinking
    )
    if (
        not ok
        and starter_src is not None
        and reason == "total_token_overflow"
        and "AlphaRename" not in ops_used
    ):
        # Fall back to generation-style Turn 1 so 2-turn Repair fits under token budget
        instr, _ = build_generation_instruction_and_assertions(
            arch, clean_stats, fixed_src, rng, banned_tokens=banned_tokens
        )
        messages[1]["parts"][0]["text"] = build_generate_user_prompt(instr)
        if thinking:
            # Re-build Turn 2 with generation-mode banned_tokens scrubbing
            messages[4]["parts"][0]["text"] = build_repair_fix_turn(
                fault_op,
                meta,
                status,
                diagnostics,
                clean_stats,
                fixed_src,
                override=override,
                thinking=True,
                rng=rng,
                banned_tokens=banned_tokens,
            )
        attach_starter_img = False
        starter_src = None
        ok, est, reason = _check_sft_record_valid(
            messages, num_pending_images=0, thinking=thinking
        )
    if not ok:
        return None, reason

    payload = {
        "id": "",
        "schema_version": 1,
        "task_kind": "repair",
        "prompt_pack_version": "v2",
        "prompt_pack_sha256": pack.sha256,
        "messages": messages,
        "provenance": {
            "origin": arch.origin,
            "source_family_ids": [arch.family_id],
            "mutation_ops": ops_used,
            "seed": job_seed,
        },
        "estimated_tokens": est,
    }
    pending = (
        {"starter": (starter_src, base_dir, arch.default_seed, starter_src)}
        if (attach_starter_img and starter_src is not None)
        else {}
    )
    slots = {1: "starter"} if pending else {}
    return (
        _DraftRecord(
            kind="repair", payload=payload, pending_images=pending, image_slots_by_msg=slots
        ),
        "",
    )


def _build_critique_candidate(
    worker: CliWorker,
    *,
    prep: PreparedSource,
    want_accept: bool,
    job_seed: int,
    pack: PromptPack,
    repo_root: Path,
    budget: ExecutionBudget,
    render: bool,
    banned_tokens: frozenset[str],
    captions: Mapping[str, CaptionOverride],
    thinking: bool = False,
    allowed_refine_strategies: Sequence[str] | None = None,
) -> tuple[_DraftRecord | None, str]:
    rng = random.Random(job_seed)
    arch = prep.archetype
    base_dir = (repo_root / arch.base_dir).resolve()
    cap_key = f"critique:{'accept' if want_accept else 'refine'}:{arch.family_id}:{job_seed}"
    override = captions.get(cap_key)

    if want_accept:
        # ~25% of critique: valid Turn 1 (train=True) -> Critique telemetry + turn1.png -> <ACCEPT/>
        # Cover all 3 modes (param_edit, struct_edit, generation) without AlphaRename on generation.
        accept_roll = rng.random()
        accept_mode = (
            "param_edit"
            if (arch.bounds_list and accept_roll < 0.35)
            else ("struct_edit" if accept_roll < 0.70 else "generation")
        )
        ops_used: list[str] = []
        starter_src: str | None = None
        starter_canonical: str | None = None
        starter_stats: dict[str, Any] | None = None
        target_src: str = ""
        target_canonical: str = ""
        target_stats: dict[str, Any] = {}
        instruction: str = ""
        turn1_asst: str = ""
        built_accept = False

        if accept_mode == "param_edit":
            op_acc = "param_let_multi" if rng.random() < 0.40 else "param_let_single"
            p_res = worker.mutate(
                prep.formatted_source, op_acc, seed=job_seed, bounds=arch.bounds_list
            )
            if p_res.ok and p_res.before and p_res.after:
                b_src, a_src, meta = p_res.before, p_res.after, dict(p_res.metadata)
                b_canon, a_canon = p_res.before, p_res.after
                ops_used = [_OP_PROVENANCE_NAME[op_acc]]
                if rng.random() < 0.35:
                    b_r, a_r, m_r, ok_r = _apply_alpha_rename_pair(
                        worker, b_src, a_src, meta, job_seed + 41
                    )
                    if ok_r:
                        b_src, a_src, meta = b_r, a_r, m_r
                        ops_used.append("AlphaRename")
                bs = _eval_clean_stats(
                    worker, b_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
                )
                as_ = _eval_clean_stats(
                    worker, a_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
                )
                if (
                    bs is not None
                    and as_ is not None
                    and analyze_param_deltas(bs, as_, min_rel_delta=0.10).meaningful
                ):
                    starter_src = b_src
                    starter_canonical = b_canon
                    starter_stats = bs
                    target_src = a_src
                    target_canonical = a_canon
                    target_stats = as_
                    instruction, _ = build_param_edit_instruction(
                        arch, op_acc, meta, bs, as_, rng, override=override
                    )
                    turn1_asst = build_param_edit_assistant_turn(
                        op_acc, meta, bs, as_, a_src, override=override
                    )
                    built_accept = True

        elif accept_mode == "struct_edit":
            s_ops = _eligible_struct_ops(prep, STRUCT_OPS)
            rng.shuffle(s_ops)
            if s_ops:
                work_s = prep.formatted_source
                base_ops_acc: list[str] = []
                if rng.random() < 0.35:
                    rn = worker.mutate(work_s, "alpha_rename", seed=job_seed + 42)
                    if rn.ok and rn.after:
                        work_s = rn.after
                        base_ops_acc.append("AlphaRename")
                for s_op in s_ops:
                    s_res = worker.mutate(work_s, s_op, seed=job_seed)
                    if not (s_res.ok and s_res.before and s_res.after):
                        continue
                    b_src, a_src, meta = s_res.before, s_res.after, dict(s_res.metadata)
                    if b_src == a_src:
                        continue
                    bs = _eval_clean_stats(
                        worker, b_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
                    )
                    as_ = _eval_clean_stats(
                        worker, a_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
                    )
                    if bs is None or as_ is None:
                        continue
                    instr_s, assertions_s = build_struct_edit_instruction_and_assertions(
                        arch, s_op, meta, bs, as_, rng, override=override
                    )
                    if s_op in ("struct_add_weight", "struct_strip_weight") and not (
                        _passes_multi_seed_distinct(
                            worker,
                            assertions_raw=assertions_s,
                            after_source=a_src,
                            after_stats=as_,
                            starter_source=b_src,
                            starter_stats=bs,
                            base_dir=base_dir,
                            seed=arch.default_seed,
                            budget=budget,
                        )
                    ):
                        continue
                    ops_used = [*base_ops_acc, _OP_PROVENANCE_NAME[s_op]]
                    starter_src = b_src
                    starter_canonical = b_src
                    starter_stats = bs
                    target_src = a_src
                    target_canonical = a_src
                    target_stats = as_
                    instruction = instr_s
                    turn1_asst = build_struct_edit_assistant_turn(
                        s_op, meta, bs, as_, a_src, override=override
                    )
                    built_accept = True
                    break

        if not built_accept:
            # Generation-mode accept: NEVER apply AlphaRename!
            target_src = prep.formatted_source
            target_canonical = prep.formatted_source
            ops_used = []
            if arch.bounds_list and rng.random() < 0.45:
                p_gen = worker.mutate(
                    target_src, "param_let_single", seed=job_seed + 43, bounds=arch.bounds_list
                )
                if p_gen.ok and p_gen.after:
                    target_src = p_gen.after
                    target_canonical = p_gen.after
                    ops_used.append("ParamLetSingle")
            ts = _eval_clean_stats(
                worker, target_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
            )
            if ts is None:
                return None, "stats_failed"
            target_stats = ts
            instruction, _ = build_generation_instruction_and_assertions(
                arch, target_stats, target_src, rng, banned_tokens=banned_tokens, override=override
            )
            turn1_asst = build_generation_assistant_turn(
                arch,
                target_stats,
                target_src,
                override=override,
                banned_tokens=banned_tokens,
            )

        attach_starter = render and (starter_src is not None) and (rng.random() < 0.50)
        attach_turn1 = render

        def _assemble_accept(with_starter_img: bool, with_turn1_img: bool) -> list[dict[str, Any]]:
            if starter_src is not None and starter_stats is not None:
                t1_user = build_edit_user_prompt(
                    starter_src,
                    instruction,
                    starter_stats_summary=format_stats_summary(starter_stats),
                    has_starter_image=with_starter_img,
                )
            else:
                t1_user = build_generate_user_prompt(instruction)
            crit_summary = format_stats_summary(target_stats, starter_stats=starter_stats)
            t2_user = build_critique_user_prompt(
                instruction=instruction,
                current_source=target_src,
                stats_summary=crit_summary,
                has_image=with_turn1_img,
            )
            t2_asst = build_critique_accept_turn(
                target_stats,
                starter_stats=starter_stats,
                has_image=with_turn1_img,
                rng=rng,
                override=override,
                thinking=thinking,
                instruction=instruction,
                banned_tokens=banned_tokens,
            )
            return [
                {
                    "role": "system",
                    "train": False,
                    "parts": [{"type": "text", "text": pack.system_prompt}],
                },
                {"role": "user", "train": False, "parts": [{"type": "text", "text": t1_user}]},
                {
                    "role": "assistant",
                    # BP.6 §3.1: non-final assistant turns have train=False & zero <think>
                    "train": not thinking,
                    "parts": [{"type": "text", "text": turn1_asst}],
                },
                {"role": "user", "train": False, "parts": [{"type": "text", "text": t2_user}]},
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": t2_asst}]},
            ]

        messages = _assemble_accept(attach_starter, attach_turn1)
        n_imgs = (1 if attach_starter else 0) + (1 if attach_turn1 else 0)
        ok, est, reason = _check_sft_record_valid(
            messages, num_pending_images=n_imgs, thinking=thinking
        )
        if not ok and attach_starter and reason == "total_token_overflow":
            attach_starter = False
            messages = _assemble_accept(False, attach_turn1)
            ok, est, reason = _check_sft_record_valid(
                messages, num_pending_images=1 if attach_turn1 else 0, thinking=thinking
            )
        if not ok:
            return None, reason

        pending: dict[str, tuple[str, Path, int, str]] = {}
        slots: dict[int, str] = {}
        if attach_starter and starter_src is not None:
            pending["starter"] = (
                starter_src,
                base_dir,
                arch.default_seed,
                starter_canonical or starter_src,
            )
            slots[1] = "starter"
        if attach_turn1:
            pending["turn1"] = (target_src, base_dir, arch.default_seed, target_canonical)
            slots[3] = "turn1"

        payload = {
            "id": "",
            "schema_version": 1,
            "task_kind": "critique",
            "prompt_pack_version": "v2",
            "prompt_pack_sha256": pack.sha256,
            "messages": messages,
            "provenance": {
                "origin": arch.origin,
                "source_family_ids": [arch.family_id],
                "mutation_ops": ops_used,
                "seed": job_seed,
            },
            "estimated_tokens": est,
        }
        return (
            _DraftRecord(
                kind="critique", payload=payload, pending_images=pending, image_slots_by_msg=slots
            ),
            "",
        )

    # ~75% Refine: missed/incomplete Turn 1 (`train=False`) -> Critique -> fixed Turn 2
    # Stratified across 4 failure modes observed on smoke/dev:
    #   A1 (~25%): `param_undershoot` / `param_noop` (35% interp, 1-of-2 axis, or no-op)
    #   A2 (~30%): `struct_incomplete` (Turn 1 omits requested weight/fn/as/?P/GC/twig edit)
    #   B1 (~20%): `gen_scale_miss` (Turn 1 compiles cleanly but misses requested stats_range)
    #   B2 (~25%): `gen_underdeveloped` / `gen_query_p_overshoot` (reverse-ablated gen refine)
    refine_mode: str = ""
    ops_used = []
    starter_src = None
    starter_stats = None
    turn1_src: str | None = None
    turn1_canonical: str | None = None
    turn1_stats: dict[str, Any] | None = None
    target_src_ref: str | None = None
    target_stats_ref: dict[str, Any] | None = None
    instruction_ref = ""
    detail_hint = ""
    failed_metrics_ref: list[str] = []
    geometry_invariant_ref = False
    let_changes_hint_ref: list[tuple[str, float, float, float]] = []

    strategy_roll = rng.random()
    if allowed_refine_strategies is not None:
        allowed_set = set(allowed_refine_strategies)
        if allowed_set == {"param"}:
            strategy_order: tuple[str, ...] = ("param",)
        elif allowed_set == {"struct", "gen_scale", "gen_ablate"}:
            # Remaining ~50% after param quota: ~46% struct / 27% gen_scale / 27% gen_ablate
            if strategy_roll < 0.46:
                strategy_order = ("struct", "gen_ablate", "gen_scale")
            elif strategy_roll < 0.73:
                strategy_order = ("gen_scale", "gen_ablate", "struct")
            else:
                strategy_order = ("gen_ablate", "struct", "gen_scale")
        else:
            strategy_order = tuple(allowed_refine_strategies)
    elif thinking:
        # Fallback when caller calls _build_critique_candidate directly without sub-quotas
        if strategy_roll < 0.52:
            strategy_order = ("param", "struct", "gen_scale", "gen_ablate")
        elif strategy_roll < 0.74:
            strategy_order = ("struct", "param", "gen_ablate", "gen_scale")
        elif strategy_roll < 0.87:
            strategy_order = ("gen_scale", "gen_ablate", "param", "struct")
        else:
            strategy_order = ("gen_ablate", "struct", "param", "gen_scale")
    elif strategy_roll < 0.25:
        strategy_order = ("param", "struct", "gen_scale", "gen_ablate")
    elif strategy_roll < 0.55:
        strategy_order = ("struct", "param", "gen_ablate", "gen_scale")
    elif strategy_roll < 0.75:
        strategy_order = ("gen_scale", "gen_ablate", "param", "struct")
    else:
        strategy_order = ("gen_ablate", "struct", "param", "gen_scale")

    struct_detail_hints = {
        "struct_strip_weight": "stochastic `weight` branching alternatives",
        "struct_add_weight": "stochastic `weight` branching alternatives",
        "struct_inline_fn": "reusable prelude `fn` helper function",
        "struct_inline_as": "dedicated `as` homomorphism interpretation rule",
        "struct_strip_query_p": "environmental `?P` boundary pruning queries",
        "struct_truncate_order": "higher-order secondary twig branching tier",
        "struct_strip_gc_organs": "pinched `StartGC` + `ContourCircle` organs",
        "struct_poly_gc_swap": "sculpted `StartGC` generalized-cylinder foliage blades",
    }

    for strat in strategy_order:
        if refine_mode:
            break

        # Strategy A1: under-shot, partial-axis, or no-op parameter edit
        if strat == "param" and arch.bounds_list:
            op_p = "param_let_multi" if rng.random() < 0.55 else "param_let_single"
            p_res = worker.mutate(
                prep.formatted_source, op_p, seed=job_seed, bounds=arch.bounds_list
            )
            if p_res.ok and p_res.before and p_res.after:
                b_src, a_src, meta = p_res.before, p_res.after, dict(p_res.metadata)
                changes = [
                    ch
                    for ch in (meta.get("changes") or [])
                    if isinstance(ch, Mapping) and "name" in ch and "old" in ch and "new" in ch
                ]
                t1_cand: str | None = None
                is_noop = False
                changed_names = [str(ch["name"]) for ch in changes]
                let_hint_cand: list[tuple[str, float, float, float]] = []
                if changes:
                    miss_roll = rng.random()
                    noop_cutoff = 0.25 if thinking else 0.20
                    if miss_roll < noop_cutoff:
                        # No-op Turn 1: verbatim starter (catches rubber-stamp <ACCEPT/>!)
                        t1_cand = b_src
                        is_noop = True
                        let_hint_cand = [
                            (
                                str(ch["name"]),
                                float(ch["old"]),
                                float(ch["old"]),
                                float(ch["new"]),
                            )
                            for ch in changes
                        ]
                    elif len(changes) >= 2 and miss_roll < 0.65:
                        # Partial-axis miss: apply only 1 of >=2 changes on Turn 1
                        partial_overrides = {
                            str(changes[0]["name"]): round(float(changes[0]["new"]), 4)
                        }
                        try:
                            t1_cand = rewrite_let_values(b_src, partial_overrides)
                            changed_names = [str(ch["name"]) for ch in changes[1:]]
                            let_hint_cand = [
                                (
                                    str(ch["name"]),
                                    float(ch["old"]),
                                    float(partial_overrides.get(str(ch["name"]), float(ch["old"]))),
                                    float(ch["new"]),
                                )
                                for ch in changes[1:]
                            ]
                        except (KeyError, ValueError, RpSyntaxScanError):
                            t1_cand = None
                    if t1_cand is None:
                        # 35% interpolation under-shot toward target
                        overrides_35: dict[str, float] = {}
                        for ch in changes:
                            old_v = float(ch["old"])
                            new_v = float(ch["new"])
                            mid_v = old_v + 0.35 * (new_v - old_v)
                            if abs(mid_v - old_v) > 1e-6 and abs(mid_v - new_v) > 1e-6:
                                overrides_35[str(ch["name"])] = round(mid_v, 4)
                        if overrides_35:
                            try:
                                t1_cand = rewrite_let_values(b_src, overrides_35)
                                changed_names = list(overrides_35.keys())
                                let_hint_cand = [
                                    (
                                        str(ch["name"]),
                                        float(ch["old"]),
                                        float(overrides_35[str(ch["name"])]),
                                        float(ch["new"]),
                                    )
                                    for ch in changes
                                    if str(ch["name"]) in overrides_35
                                ]
                            except (KeyError, ValueError, RpSyntaxScanError):
                                t1_cand = None
                if t1_cand is not None:
                    t1_canon_cand = t1_cand
                    ops_used = [_OP_PROVENANCE_NAME[op_p]]
                    if rng.random() < 0.35:
                        r_seed = job_seed + 53
                        rb = worker.mutate(b_src, "alpha_rename", seed=r_seed)
                        rt = worker.mutate(t1_cand, "alpha_rename", seed=r_seed)
                        ra = worker.mutate(a_src, "alpha_rename", seed=r_seed)
                        rmap = rb.metadata.get("rename_map")
                        if (
                            rb.ok
                            and rt.ok
                            and ra.ok
                            and rb.after
                            and rt.after
                            and ra.after
                            and isinstance(rmap, dict)
                            and rmap == ra.metadata.get("rename_map")
                            and rmap == rt.metadata.get("rename_map")
                        ):
                            b_src, t1_cand, a_src = rb.after, rt.after, ra.after
                            changed_names = [rmap.get(n, n) for n in changed_names]
                            let_hint_cand = [
                                (rmap.get(n, n), ov, tv, nv) for n, ov, tv, nv in let_hint_cand
                            ]
                            ops_used.append("AlphaRename")
                    bs = _eval_clean_stats(
                        worker, b_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
                    )
                    t1s = (
                        bs
                        if is_noop
                        else _eval_clean_stats(
                            worker,
                            t1_cand,
                            base_dir=base_dir,
                            seed=arch.default_seed,
                            budget=budget,
                        )
                    )
                    as_ = _eval_clean_stats(
                        worker, a_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
                    )
                    if (
                        bs is not None
                        and t1s is not None
                        and as_ is not None
                        and analyze_param_deltas(bs, as_, min_rel_delta=0.12).meaningful
                        and analyze_param_deltas(t1s, as_, min_rel_delta=0.06).meaningful
                    ):
                        instr_cand, assertions_cand = build_param_edit_instruction(
                            arch, op_p, meta, bs, as_, rng, override=override
                        )
                        try:
                            parsed_a = _ASSERTIONS_ADAPTER.validate_python(assertions_cand)
                        except Exception:
                            parsed_a = []
                        if parsed_a:
                            tview = _GrpoEvalTask(assertions=parsed_a, seed=arch.default_seed)
                            t1_outcomes = evaluate_assertions(
                                tview,  # type: ignore[arg-type]
                                candidate_source=t1_cand,
                                candidate_stats=t1s,
                                base_dir=base_dir,
                                cli=worker,
                                viewer=None,
                                budget=budget,
                                starter_source=b_src,
                                starter_stats=bs,
                            )
                            a_outcomes = evaluate_assertions(
                                tview,  # type: ignore[arg-type]
                                candidate_source=a_src,
                                candidate_stats=as_,
                                base_dir=base_dir,
                                cli=worker,
                                viewer=None,
                                budget=budget,
                                starter_source=b_src,
                                starter_stats=bs,
                            )
                            t1_target_failed = any(
                                (not o.passed) for o in t1_outcomes if o.role == "target"
                            )
                            a_all_passed = bool(a_outcomes) and all(o.passed for o in a_outcomes)
                            if t1_target_failed and a_all_passed:
                                refine_mode = "param_noop" if is_noop else "param_undershoot"
                                starter_src, starter_stats = b_src, bs
                                turn1_src, turn1_stats = t1_cand, t1s
                                turn1_canonical = t1_canon_cand
                                target_src_ref, target_stats_ref = a_src, as_
                                instruction_ref = instr_cand
                                detail_hint = ", ".join(f"`{n}`" for n in changed_names[:3])
                                let_changes_hint_ref = let_hint_cand

        # Strategy A2: incomplete structural edit (Turn 1 omits weight/fn/as/?P/GC/twig)
        elif strat == "struct":
            s_ops = _eligible_struct_ops(prep, STRUCT_OPS)
            rng.shuffle(s_ops)
            if s_ops:
                work_s = prep.formatted_source
                base_ops: list[str] = []
                if rng.random() < 0.35:
                    rn = worker.mutate(work_s, "alpha_rename", seed=job_seed + 57)
                    if rn.ok and rn.after:
                        work_s = rn.after
                        base_ops.append("AlphaRename")
                for s_op in s_ops:
                    s_res = worker.mutate(work_s, s_op, seed=job_seed)
                    if not (s_res.ok and s_res.before and s_res.after):
                        continue
                    b_src = s_res.before
                    a_src = s_res.after
                    meta = dict(s_res.metadata)
                    # Keep poly -> GC upgrade direction consistent (never invert gc_to_poly)
                    if s_op == "struct_poly_gc_swap" and meta.get("swap_direction") == "gc_to_poly":
                        b_src, a_src = a_src, b_src
                        meta["swap_direction"] = "poly_to_gc"
                        blade_contour = _detect_blade_contour(
                            a_src, str(meta.get("target_rule", ""))
                        )
                        if blade_contour is None:
                            continue
                        meta["contour"] = blade_contour
                    if b_src == a_src:
                        continue
                    bs = _eval_clean_stats(
                        worker, b_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
                    )
                    as_ = _eval_clean_stats(
                        worker, a_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
                    )
                    if bs is None or as_ is None:
                        continue
                    if (
                        s_op == "struct_poly_gc_swap"
                        and extract_geom_metrics(as_)["gc_count"]
                        <= extract_geom_metrics(bs)["gc_count"]
                    ):
                        continue
                    instr_s, assertions_s = build_struct_edit_instruction_and_assertions(
                        arch, s_op, meta, bs, as_, rng, override=override
                    )
                    if s_op in ("struct_add_weight", "struct_strip_weight") and not (
                        _passes_multi_seed_distinct(
                            worker,
                            assertions_raw=assertions_s,
                            after_source=a_src,
                            after_stats=as_,
                            starter_source=b_src,
                            starter_stats=bs,
                            base_dir=base_dir,
                            seed=arch.default_seed,
                            budget=budget,
                        )
                    ):
                        continue
                    refine_mode = "struct_incomplete"
                    ops_used = [*base_ops, _OP_PROVENANCE_NAME[s_op]]
                    starter_src, starter_stats = b_src, bs
                    turn1_src, turn1_stats = b_src, bs
                    turn1_canonical = b_src
                    target_src_ref, target_stats_ref = a_src, as_
                    instruction_ref = instr_s
                    detail_hint = struct_detail_hints.get(s_op, "the requested structural edit")
                    geometry_invariant_ref = s_op in ("struct_inline_fn", "struct_inline_as")
                    break

        # Strategy B1: gen scale miss (Turn 1 compiles cleanly, fails height/crown_width/aspect)
        elif strat == "gen_scale" and arch.bounds_list:
            a_src = prep.formatted_source
            as_ = _eval_clean_stats(
                worker, a_src, base_dir=base_dir, seed=arch.default_seed, budget=budget
            )
            if as_ is not None:
                instr_g, assertions_g = build_generation_instruction_and_assertions(
                    arch, as_, a_src, rng, banned_tokens=banned_tokens, override=override
                )
                try:
                    parsed_g = _ASSERTIONS_ADAPTER.validate_python(assertions_g)
                except Exception:
                    parsed_g = []
                scale_metric_labels = {
                    "geometry.height": "height",
                    "geometry.crown_width": "crown_width",
                    "geometry.aspect_ratio": "aspect_ratio",
                }
                scale_specs = [
                    spec
                    for spec in parsed_g
                    if spec.kind == "stats_range" and spec.metric in scale_metric_labels
                ]
                if parsed_g and scale_specs:
                    lets_map = parse_top_level_lets(a_src)
                    float_bounds = [
                        b
                        for b in arch.bounds_list
                        if str(b.get("scale", "linear")) != "int"
                        and str(b.get("name", "")) in lets_map
                        and lets_map[str(b["name"])].is_numeric_literal
                        and (lets_map[str(b["name"])].value or 0.0) > 1e-4
                    ]
                    scale_kw = (
                        "len",
                        "height",
                        "trunk",
                        "stem",
                        "scale",
                        "size",
                        "span",
                        "frond",
                        "blade",
                        "stalk",
                        "cane",
                        "culm",
                        "rad",
                        "spread",
                        "ang",
                        "width",
                        "reach",
                        "arch",
                        "crown",
                    )
                    scale_bounds = [
                        b
                        for b in float_bounds
                        if any(
                            kw in f"{b.get('name', '')} {b.get('description', '')}".lower()
                            for kw in scale_kw
                        )
                    ]
                    pool_b = scale_bounds if scale_bounds else float_bounds
                    rng.shuffle(pool_b)

                    factors = [0.40, 0.48, 1.95, 2.25]
                    rng.shuffle(factors)
                    scale_view = _GrpoEvalTask(assertions=scale_specs, seed=arch.default_seed)
                    gview = _GrpoEvalTask(assertions=parsed_g, seed=arch.default_seed)
                    a_all_ok: bool | None = None

                    for attempt_idx in range(min(4, len(pool_b) * 2)):
                        if not pool_b:
                            break
                        k = 2 if (len(pool_b) >= 2 and attempt_idx % 2 == 0) else 1
                        chosen = [pool_b[(attempt_idx + j) % len(pool_b)] for j in range(k)]
                        fac = factors[attempt_idx % len(factors)]
                        overrides_scale: dict[str, float] = {}
                        for b in chosen:
                            bname = str(b["name"])
                            bdesc = str(b.get("description", ""))
                            cur_v = float(lets_map[bname].value or 0.0)
                            bmin = float(b.get("min", 0.0))
                            bmax = float(b.get("max", cur_v * 3.0))
                            label_lc = f"{bname} {bdesc}".lower()
                            is_angle = any(
                                kw in label_lc for kw in ("ang", "pitch", "droop", "lean", "tilt")
                            )
                            is_ratio = (not is_angle) and (0.0 < bmax <= 1.0)
                            if is_ratio and fac > 1.0:
                                # Keep contraction ratios safely below 1.0 so Turn 1 cannot diverge
                                new_v = min(0.96, max(cur_v * 1.15, bmax * 1.08))
                            elif is_angle:
                                new_v = max(4.0, min(85.0, cur_v * fac))
                            else:
                                new_v = max(
                                    max(0.01, bmin * 0.35),
                                    min(max(bmax * 1.85, cur_v * 2.5), cur_v * fac),
                                )
                            if abs(new_v - cur_v) > 1e-4:
                                overrides_scale[bname] = round(new_v, 4)
                        if not overrides_scale:
                            continue
                        try:
                            t1_cand = rewrite_let_values(a_src, overrides_scale)
                        except (KeyError, ValueError, RpSyntaxScanError):
                            continue
                        if t1_cand == a_src:
                            continue
                        t1s = _eval_clean_stats(
                            worker,
                            t1_cand,
                            base_dir=base_dir,
                            seed=arch.default_seed,
                            budget=budget,
                        )
                        if t1s is None:
                            continue
                        m1_cand = extract_geom_metrics(t1s)
                        if (
                            m1_cand["total_primitives"] < 20
                            or m1_cand["height"] <= 0.05
                            or m1_cand["crown_width"] <= 0.02
                        ):
                            continue
                        t1_scale_out = evaluate_assertions(
                            scale_view,  # type: ignore[arg-type]
                            candidate_source=t1_cand,
                            candidate_stats=t1s,
                            base_dir=base_dir,
                            cli=worker,
                            viewer=None,
                            budget=budget,
                        )
                        failed_scale: list[str] = []
                        for spec, out in zip(scale_specs, t1_scale_out, strict=True):
                            if not out.passed:
                                lbl = scale_metric_labels[spec.metric]
                                if lbl not in failed_scale:
                                    failed_scale.append(lbl)
                        if not failed_scale:
                            continue
                        if a_all_ok is None:
                            a_out = evaluate_assertions(
                                gview,  # type: ignore[arg-type]
                                candidate_source=a_src,
                                candidate_stats=as_,
                                base_dir=base_dir,
                                cli=worker,
                                viewer=None,
                                budget=budget,
                            )
                            a_all_ok = bool(a_out) and all(o.passed for o in a_out)
                        if not a_all_ok:
                            break
                        refine_mode = "gen_scale_miss"
                        ops_used = ["GenScaleMiss"]
                        turn1_src, turn1_stats = t1_cand, t1s
                        turn1_canonical = t1_cand
                        target_src_ref, target_stats_ref = a_src, as_
                        instruction_ref = instr_g
                        detail_hint = ", ".join(f"`{n}`" for n in list(overrides_scale.keys())[:3])
                        failed_metrics_ref = failed_scale
                        break

        # Strategy B2: generation Critique refine from reverse-ablated starter -> full hero target
        # Deliberately NO AlphaRename on generation targets!
        elif strat == "gen_ablate":
            ablation_ops = _eligible_struct_ops(
                prep,
                (
                    "struct_strip_gc_organs",
                    "struct_truncate_order",
                    "struct_strip_weight",
                    "struct_strip_query_p",
                    "struct_poly_gc_swap",
                ),
            )
            rng.shuffle(ablation_ops)
            working = prep.formatted_source
            ops_used = []
            req_hint_map = {
                "struct_strip_gc_organs": "StartGC_organs",
                "struct_truncate_order": "multi_order",
                "struct_strip_weight": "weight",
                "struct_strip_query_p": "?P",
                "struct_poly_gc_swap": "sculpted_gc",
            }
            for s_op in ablation_ops:
                s_res = worker.mutate(working, s_op, seed=job_seed)
                if not (s_res.ok and s_res.before and s_res.after):
                    continue
                t1_cand = s_res.before
                a_cand = s_res.after
                # Never invert foliage upgrade: for `gc_to_poly`, flip so Turn 1 has flat polygons
                # and Turn 2 upgrades to sculpted generalized-cylinder blades!
                if s_op == "struct_poly_gc_swap" and s_res.metadata.get("swap_direction") == (
                    "gc_to_poly"
                ):
                    t1_cand, a_cand = s_res.after, s_res.before
                t1s = _eval_clean_stats(
                    worker, t1_cand, base_dir=base_dir, seed=arch.default_seed, budget=budget
                )
                as_ = _eval_clean_stats(
                    worker, a_cand, base_dir=base_dir, seed=arch.default_seed, budget=budget
                )
                if t1s is None or as_ is None:
                    continue
                if (
                    s_op == "struct_poly_gc_swap"
                    and extract_geom_metrics(as_)["gc_count"]
                    <= extract_geom_metrics(t1s)["gc_count"]
                ):
                    continue
                refine_mode = (
                    "gen_query_p_overshoot"
                    if s_op == "struct_strip_query_p"
                    else "gen_underdeveloped"
                )
                ops_used.append(_OP_PROVENANCE_NAME[s_op])
                turn1_src, turn1_stats = t1_cand, t1s
                turn1_canonical = t1_cand
                target_src_ref, target_stats_ref = a_cand, as_
                instruction_ref, _ = build_generation_instruction_and_assertions(
                    arch,
                    as_,
                    a_cand,
                    rng,
                    banned_tokens=banned_tokens,
                    override=override,
                    required_feature_hint=req_hint_map.get(s_op),
                )
                detail_hint = {
                    "struct_strip_gc_organs": "pinched `StartGC` + `ContourCircle` organs",
                    "struct_truncate_order": "higher-order secondary twig branching",
                    "struct_strip_weight": "stochastic `weight` branching variation",
                    "struct_strip_query_p": "environmental `?P` boundary pruning",
                    "struct_poly_gc_swap": "sculpted 3D generalized-cylinder foliage blades",
                }.get(s_op, "botanical detail")
                break

    if (
        not refine_mode
        or turn1_src is None
        or turn1_stats is None
        or target_src_ref is None
        or target_stats_ref is None
    ):
        return None, "critique_refine_not_applicable"

    turn1_asst = (
        f"Here is my initial `.rp` attempt for the {arch.title}.\n\n"
        f"```rp\n{turn1_src.rstrip()}\n```"
    )
    attach_turn1 = render

    def _assemble_refine(with_turn1_img: bool) -> list[dict[str, Any]]:
        if starter_src is not None and starter_stats is not None:
            t1_user = build_edit_user_prompt(
                starter_src,
                instruction_ref,
                starter_stats_summary=format_stats_summary(starter_stats),
                has_starter_image=False,
            )
        else:
            t1_user = build_generate_user_prompt(instruction_ref)
        crit_summary = format_stats_summary(turn1_stats, starter_stats=starter_stats)
        t2_user = build_critique_user_prompt(
            instruction=instruction_ref,
            current_source=turn1_src,
            stats_summary=crit_summary,
            has_image=with_turn1_img,
        )
        t2_asst = build_critique_refine_turn(
            refine_mode,
            turn1_stats,
            target_stats_ref,
            target_src_ref,
            starter_stats=starter_stats,
            detail_hint=detail_hint,
            failed_metrics=failed_metrics_ref,
            geometry_invariant=geometry_invariant_ref,
            has_image=with_turn1_img,
            override=override,
            thinking=thinking,
            rng=rng,
            instruction=instruction_ref,
            let_changes_hint=let_changes_hint_ref,
            banned_tokens=banned_tokens,
        )
        return [
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {"role": "user", "train": False, "parts": [{"type": "text", "text": t1_user}]},
            {"role": "assistant", "train": False, "parts": [{"type": "text", "text": turn1_asst}]},
            {"role": "user", "train": False, "parts": [{"type": "text", "text": t2_user}]},
            {"role": "assistant", "train": True, "parts": [{"type": "text", "text": t2_asst}]},
        ]

    messages = _assemble_refine(attach_turn1)
    ok, est, reason = _check_sft_record_valid(
        messages, num_pending_images=1 if attach_turn1 else 0, thinking=thinking
    )
    if not ok:
        # Never convert an edit `param_undershoot` into a generation Turn 1 on token overflow!
        return None, reason

    pending = (
        {"turn1": (turn1_src, base_dir, arch.default_seed, turn1_canonical or turn1_src)}
        if attach_turn1
        else {}
    )
    slots = {3: "turn1"} if attach_turn1 else {}
    payload = {
        "id": "",
        "schema_version": 1,
        "task_kind": "critique",
        "prompt_pack_version": "v2",
        "prompt_pack_sha256": pack.sha256,
        "messages": messages,
        "provenance": {
            "origin": arch.origin,
            "source_family_ids": [arch.family_id],
            "mutation_ops": ops_used,
            "seed": job_seed,
        },
        "estimated_tokens": est,
    }
    return (
        _DraftRecord(
            kind="critique", payload=payload, pending_images=pending, image_slots_by_msg=slots
        ),
        "",
    )


def _load_extra_repair_traces(
    path: Path | None,
    *,
    pack: PromptPack,
    allowed_train_family_origins: Mapping[str, str],
    banned_tokens: frozenset[str],
    gate_ctx: HeldoutGateContext,
    cli_pool: CliWorkerPool | None = None,
    repo_root: Path | None = None,
    budget: ExecutionBudget = DEFAULT_BUDGET,
    skipped: Counter[str] | None = None,
    thinking: bool = False,
) -> list[_DraftRecord]:
    """Optionally ingest real `train`-only failed->fixed repair traces from a JSONL file."""
    if path is None:
        return []
    candidates: list[tuple[str, str, _DraftRecord]] = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            s = raw_line.strip()
            if not s:
                continue
            item = json.loads(s)
            if not isinstance(item, dict):
                raise ValueError(f"{path}:{line_no}: trace record must be a JSON object")
            origin = str(item.get("origin", "")).strip()
            fids = item.get("source_family_ids")
            if origin not in ALLOWED_SOURCE_ORIGINS or not isinstance(fids, list) or not fids:
                continue
            if not all(
                isinstance(f, str) and allowed_train_family_origins.get(f) == origin for f in fids
            ):
                continue
            instruction = str(item.get("instruction", "")).strip()
            broken_src = str(item.get("broken_source", "")).strip()
            fixed_src = str(item.get("fixed_source", "")).strip()
            status = str(item.get("status", "compile_error")).strip()
            diags = item.get("diagnostics") or []
            if not (instruction and broken_src and fixed_src and isinstance(diags, list)):
                continue
            starter_src = item.get("starter_source")
            # Level-2 anti-leakage guard on external traces
            sources_to_check = [broken_src, fixed_src]
            if starter_src is not None:
                sources_to_check.append(str(starter_src))
            leaked = False
            for src_blk in sources_to_check:
                sha_hit, sim_hit = gate_ctx.similarity_index.check_source(src_blk)
                if sha_hit is not None or sim_hit is not None:
                    leaked = True
                    break
            if leaked:
                continue
            norm_instr = " ".join(instruction.lower().split())
            if any(
                norm_instr == bn or (len(bn) >= 24 and bn in norm_instr)
                for _, bn in gate_ctx.benchmark_instructions
            ):
                continue
            if starter_src is None:
                from ..corpus.similarity import find_banned_token_hits

                if find_banned_token_hits(instruction, banned_tokens):
                    continue
                t1_user = build_generate_user_prompt(instruction)
            else:
                st_stats = item.get("starter_stats")
                st_summary = (
                    format_stats_summary(st_stats) if isinstance(st_stats, dict) else None
                )
                t1_user = build_edit_user_prompt(
                    str(starter_src),
                    instruction,
                    starter_stats_summary=st_summary,
                    has_starter_image=False,
                )
            t1_asst = f"Initial `.rp` attempt.\n\n```rp\n{broken_src}\n```"
            t2_user = build_repair_user_prompt(
                attempt_source=broken_src,
                status=status,
                diagnostics=[str(d) for d in diags],
                is_final_repair=False,
            )
            t2_asst = (
                f"I resolved the `{status}` diagnostics from the previous attempt so the `.rp` "
                f"compiles cleanly with 0 warnings.\n\n```rp\n{fixed_src}\n```"
            )
            if thinking:
                from ..corpus.similarity import find_banned_token_hits

                first_d = str(diags[0])[:140] if diags else status
                if starter_src is None and find_banned_token_hits(first_d, banned_tokens):
                    first_d = status
                t2_asst = format_thinking_response(
                    (
                        f"Diagnostic ({status}): {first_d}\n"
                        "Fix: resolve the reported error cleanly while keeping the plant scaffold "
                        "intact, bounded, and warning-free."
                    ),
                    t2_asst,
                )
            messages = [
                {
                    "role": "system",
                    "train": False,
                    "parts": [{"type": "text", "text": pack.system_prompt}],
                },
                {"role": "user", "train": False, "parts": [{"type": "text", "text": t1_user}]},
                {"role": "assistant", "train": False, "parts": [{"type": "text", "text": t1_asst}]},
                {"role": "user", "train": False, "parts": [{"type": "text", "text": t2_user}]},
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": t2_asst}]},
            ]
            ok, est, _ = _check_sft_record_valid(
                messages, num_pending_images=0, thinking=thinking
            )
            if not ok:
                continue
            payload = {
                "id": "",
                "schema_version": 1,
                "task_kind": "repair",
                "prompt_pack_version": "v2",
                "prompt_pack_sha256": pack.sha256,
                "messages": messages,
                "provenance": {
                    "origin": origin,
                    "source_family_ids": [str(f) for f in fids],
                    "mutation_ops": ["RealRepairTrace"],
                    "seed": int(item.get("seed", line_no)),
                },
                "estimated_tokens": est,
            }
            candidates.append(
                (origin, fixed_src, _DraftRecord(kind="repair", payload=payload))
            )

    if cli_pool is None or not candidates:
        return [draft for _, _, draft in candidates]

    root = (repo_root or Path.cwd()).resolve()

    def _verify_one(
        worker: CliWorker,
        item: tuple[str, str, _DraftRecord],
    ) -> _DraftRecord | None:
        origin, fixed_src, draft = item
        base_dir = (root / "examples").resolve() if origin == "abop_example" else root
        try:
            stats = _eval_clean_stats(
                worker, fixed_src, base_dir=base_dir, seed=0, budget=budget
            )
        except BridgeError:
            return None
        return draft if stats is not None else None

    verified = cli_pool.map(_verify_one, candidates)
    out: list[_DraftRecord] = []
    for res in verified:
        if res is None:
            if skipped is not None:
                skipped["extra_repair:invalid_fixed_source"] += 1
        else:
            out.append(res)
    return out


def _build_sft_split(
    cli_pool: CliWorkerPool,
    *,
    sources: Sequence[PreparedSource],
    target_total: int,
    seed: int,
    pack: PromptPack,
    repo_root: Path,
    budget: ExecutionBudget,
    render: bool,
    banned_tokens: frozenset[str],
    captions: Mapping[str, CaptionOverride],
    corpus_gen_counts: Counter[str],
    extra_repairs: Sequence[_DraftRecord],
    skipped: Counter[str],
    thinking: bool = False,
) -> list[_DraftRecord]:
    """Generate a balanced multi-slice SFT split (`train` or `sft_dev`) deterministically."""
    if not sources or target_total <= 0:
        return []

    rng = random.Random(seed)
    slice_weights = SFT_SLICE_WEIGHTS_THINKING if thinking else SFT_SLICE_WEIGHTS
    slice_targets = _allocate_targets(target_total, slice_weights)
    struct_buckets = _index_sources_by_struct_op(sources)
    active_struct_ops = [op for op in STRUCT_OPS if struct_buckets[op]]

    corpus_sources = [s for s in sources if s.archetype.origin == "corpus_train"]
    synth_sources = [s for s in sources if s.archetype.origin == "synth_corpus"]
    example_sources = [s for s in sources if s.archetype.origin == "abop_example"]

    # Enforce corpus_train generation anti-memorization cap cleanly when ablation_45_only=True
    if not synth_sources and not example_sources:
        max_gen = sum(
            max(0, CORPUS_TRAIN_GEN_CAP - corpus_gen_counts[s.archetype.family_id])
            for s in corpus_sources
        )
        if slice_targets["generation"] > max_gen:
            overflow = slice_targets["generation"] - max_gen
            slice_targets["generation"] = max_gen
            slice_targets["param_edit"] += overflow // 2
            slice_targets["struct_edit"] += overflow - (overflow // 2)

    all_records: list[_DraftRecord] = []

    def _run_slice_batches(
        slice_name: str,
        target_n: int,
        make_job: Callable[[int], tuple[Any, ...]],
        exec_job: Callable[[CliWorker, tuple[Any, ...]], tuple[_DraftRecord | None, str]],
        *,
        initial: Sequence[_DraftRecord] = (),
    ) -> list[_DraftRecord]:
        collected = list(initial[:target_n])
        if len(collected) >= target_n:
            return collected

        attempt_cursor = 0
        accepted_new = 0
        max_rounds = 14

        def _safe_exec(w: CliWorker, job: tuple[Any, ...]) -> tuple[_DraftRecord | None, str]:
            try:
                return exec_job(w, job)
            except BridgeError:
                return None, "bridge_error"

        for round_idx in range(max_rounds):
            remaining = target_n - len(collected)
            if remaining <= 0:
                break
            oversample = _adaptive_batch_size(remaining, round_idx, accepted_new, attempt_cursor)
            jobs = [make_job(attempt_cursor + k) for k in range(oversample)]
            attempt_cursor += oversample
            results = cli_pool.map(_safe_exec, jobs)
            for rec, reason in results:
                if rec is None:
                    skipped[f"{slice_name}:{reason}"] += 1
                    continue
                collected.append(rec)
                accepted_new += 1
                if len(collected) >= target_n:
                    break
        return collected

    # 1. `param_edit`
    param_sources = [s for s in sources if s.archetype.bounds_list] or list(sources)
    param_records = _run_slice_batches(
        "param_edit",
        slice_targets["param_edit"],
        lambda idx: (
            param_sources[(idx + rng.randrange(len(param_sources))) % len(param_sources)],
            rng.choices(PARAM_OPS, weights=PARAM_OP_WEIGHTS, k=1)[0],
            rng.randint(1, 2_000_000_000),
        ),
        lambda w, job: _build_param_edit_candidate(
            w,
            prep=job[0],
            op=job[1],
            job_seed=job[2],
            pack=pack,
            repo_root=repo_root,
            budget=budget,
            render=render,
            for_grpo=False,
            captions=captions,
            thinking=thinking,
        ),
    )
    all_records.extend(param_records)

    # 2. `struct_edit`
    if active_struct_ops:
        struct_records = _run_slice_batches(
            "struct_edit",
            slice_targets["struct_edit"],
            lambda idx: (
                (op_pick := active_struct_ops[idx % len(active_struct_ops)]),
                rng.choice(struct_buckets[op_pick]),
                rng.randint(1, 2_000_000_000),
            ),
            lambda w, job: _build_struct_edit_candidate(
                w,
                prep=job[1],
                op=job[0],
                job_seed=job[2],
                pack=pack,
                repo_root=repo_root,
                budget=budget,
                render=render,
                for_grpo=False,
                captions=captions,
                thinking=thinking,
            ),
        )
        all_records.extend(struct_records)

    # 3. `generation` (strict <=12 cap on every corpus_train family!)
    gen_target = slice_targets["generation"]
    gen_collected: list[_DraftRecord] = []
    variant_counter: Counter[str] = Counter()

    # Build a stratified source schedule matching §5.2 mix
    gen_rounds = 0
    gen_attempted = 0
    while len(gen_collected) < gen_target and gen_rounds < 16:
        need = gen_target - len(gen_collected)
        batch_n = _adaptive_batch_size(need, gen_rounds, len(gen_collected), gen_attempted)
        gen_rounds += 1
        jobs: list[tuple[PreparedSource, int, int]] = []
        avail_corpus = [
            s
            for s in corpus_sources
            if corpus_gen_counts[s.archetype.family_id] < CORPUS_TRAIN_GEN_CAP
        ]
        # Reserve quota greedily in deterministic order so batch never exceeds 12/family
        pending_corpus_add: Counter[str] = Counter()
        for _k in range(batch_n):
            # Dedicate 100% of from-scratch generation to rich 3D species (`corpus_train` +
            # `synth_corpus`) whenever available, avoiding bare 1990s ABOP stick figures and
            # external `.s` includes in generation targets.
            eligible_pools: list[tuple[list[PreparedSource], float]] = []
            c_ok = [
                s
                for s in avail_corpus
                if (
                    corpus_gen_counts[s.archetype.family_id]
                    + pending_corpus_add[s.archetype.family_id]
                    < CORPUS_TRAIN_GEN_CAP
                )
            ]
            if c_ok:
                eligible_pools.append((c_ok, 0.38))
            if synth_sources:
                eligible_pools.append((synth_sources, 0.62))
            if not eligible_pools and example_sources:
                eligible_pools.append((example_sources, 1.0))
            if not eligible_pools:
                break
            pool_idx = rng.choices(
                range(len(eligible_pools)), weights=[w for _, w in eligible_pools], k=1
            )[0]
            pool_list = eligible_pools[pool_idx][0]
            # Pick least-used source in this pool for balanced coverage
            min_used = min(variant_counter[s.archetype.family_id] for s in pool_list)
            least_used = [
                s for s in pool_list if variant_counter[s.archetype.family_id] == min_used
            ]
            chosen = rng.choice(least_used)
            fid = chosen.archetype.family_id
            v_idx = variant_counter[fid]
            variant_counter[fid] += 1
            if chosen.archetype.origin == "corpus_train":
                pending_corpus_add[fid] += 1
            jobs.append((chosen, v_idx, rng.randint(1, 2_000_000_000)))

        if not jobs:
            break
        gen_attempted += len(jobs)

        def _safe_gen(
            w: CliWorker, job: tuple[PreparedSource, int, int]
        ) -> tuple[_DraftRecord | None, str]:
            try:
                return _build_generation_candidate(
                    w,
                    prep=job[0],
                    variant_idx=job[1],
                    job_seed=job[2],
                    pack=pack,
                    repo_root=repo_root,
                    budget=budget,
                    for_grpo=False,
                    banned_tokens=banned_tokens,
                    captions=captions,
                    thinking=thinking,
                )
            except BridgeError:
                return None, "bridge_error"

        results = cli_pool.map(_safe_gen, jobs)
        for rec, reason in results:
            if rec is None:
                skipped[f"generation:{reason}"] += 1
                continue
            origin = rec.payload["provenance"]["origin"]
            fid = rec.payload["provenance"]["source_family_ids"][0]
            if origin == "corpus_train":
                if corpus_gen_counts[fid] >= CORPUS_TRAIN_GEN_CAP:
                    skipped["generation:corpus_train_cap"] += 1
                    continue
                corpus_gen_counts[fid] += 1
            gen_collected.append(rec)
            if len(gen_collected) >= gen_target:
                break
    all_records.extend(gen_collected)

    # 4. `repair` (real check/stats diagnostics + optional extra repair traces)
    repair_records = _run_slice_batches(
        "repair",
        slice_targets["repair"],
        lambda idx: (
            sources[(idx + rng.randrange(len(sources))) % len(sources)],
            (
                rng.choices(FAULT_OPS, weights=FAULT_OP_WEIGHTS_THINKING, k=1)[0]
                if thinking
                else FAULT_OPS[idx % len(FAULT_OPS)]
            ),
            rng.randint(1, 2_000_000_000),
        ),
        lambda w, job: _build_repair_candidate(
            w,
            prep=job[0],
            fault_op=job[1],
            job_seed=job[2],
            pack=pack,
            repo_root=repo_root,
            budget=budget,
            render=render,
            banned_tokens=banned_tokens,
            captions=captions,
            thinking=thinking,
        ),
        initial=extra_repairs,
    )
    all_records.extend(repair_records)

    # 5. `critique` (~25% <ACCEPT/>, ~75% refine across param/struct/gen modes)
    # Prefer rich 3D botanical species (`corpus_train` + `synth_corpus`) over ABOP stick figures.
    crit_sources = (corpus_sources + synth_sources) or list(sources)
    crit_target = slice_targets["critique"]
    accept_target = max(1, crit_target // 4) if crit_target >= 2 else 0
    refine_target = crit_target - accept_target

    crit_accept = _run_slice_batches(
        "critique_accept",
        accept_target,
        lambda idx: (
            crit_sources[(idx + rng.randrange(len(crit_sources))) % len(crit_sources)],
            True,
            rng.randint(1, 2_000_000_000),
        ),
        lambda w, job: _build_critique_candidate(
            w,
            prep=job[0],
            want_accept=job[1],
            job_seed=job[2],
            pack=pack,
            repo_root=repo_root,
            budget=budget,
            render=render,
            banned_tokens=banned_tokens,
            captions=captions,
            thinking=thinking,
        ),
    )
    if thinking:
        # BP.6 §4.1: guarantee >= 45% of Refine episodes are param_undershoot / param_noop via
        # explicit sub-quota so failed single-shot param rolls never leak slots into `struct`.
        param_crit_sources = [s for s in crit_sources if s.archetype.bounds_list]
        param_refine_target = math.ceil(refine_target * 0.50) if param_crit_sources else 0
        crit_refine_param = _run_slice_batches(
            "critique_refine_param",
            param_refine_target,
            lambda idx: (
                param_crit_sources[
                    (idx + rng.randrange(len(param_crit_sources))) % len(param_crit_sources)
                ],
                False,
                rng.randint(1, 2_000_000_000),
            ),
            lambda w, job: _build_critique_candidate(
                w,
                prep=job[0],
                want_accept=job[1],
                job_seed=job[2],
                pack=pack,
                repo_root=repo_root,
                budget=budget,
                render=render,
                banned_tokens=banned_tokens,
                captions=captions,
                thinking=thinking,
                allowed_refine_strategies=("param",),
            ),
        )
        other_refine_target = _cap_other_refine_target(
            refine_target,
            len(crit_refine_param),
            has_param_sources=bool(param_crit_sources),
        )
        crit_refine_other = _run_slice_batches(
            "critique_refine",
            other_refine_target,
            lambda idx: (
                crit_sources[(idx + rng.randrange(len(crit_sources))) % len(crit_sources)],
                False,
                rng.randint(1, 2_000_000_000),
            ),
            lambda w, job: _build_critique_candidate(
                w,
                prep=job[0],
                want_accept=job[1],
                job_seed=job[2],
                pack=pack,
                repo_root=repo_root,
                budget=budget,
                render=render,
                banned_tokens=banned_tokens,
                captions=captions,
                thinking=thinking,
                allowed_refine_strategies=("struct", "gen_scale", "gen_ablate"),
            ),
        )
        crit_refine = crit_refine_param + crit_refine_other
    else:
        crit_refine = _run_slice_batches(
            "critique_refine",
            refine_target,
            lambda idx: (
                crit_sources[(idx + rng.randrange(len(crit_sources))) % len(crit_sources)],
                False,
                rng.randint(1, 2_000_000_000),
            ),
            lambda w, job: _build_critique_candidate(
                w,
                prep=job[0],
                want_accept=job[1],
                job_seed=job[2],
                pack=pack,
                repo_root=repo_root,
                budget=budget,
                render=render,
                banned_tokens=banned_tokens,
                captions=captions,
                thinking=thinking,
            ),
        )
    all_records.extend(crit_accept)
    all_records.extend(crit_refine)

    # Shuffle deterministically so slices are interleaved in JSONL
    rng.shuffle(all_records)
    return all_records


def _build_grpo_split(
    cli_pool: CliWorkerPool,
    *,
    sources: Sequence[PreparedSource],
    target_total: int,
    seed: int,
    pack: PromptPack,
    repo_root: Path,
    budget: ExecutionBudget,
    banned_tokens: frozenset[str],
    captions: Mapping[str, CaptionOverride],
    skipped: Counter[str],
) -> list[_DraftRecord]:
    """Generate single-turn text-only CLI-verifiable GRPO records (`grpo_train.jsonl`)."""
    # Filter to sources that can satisfy GRPO Gate 3 (`total_primitives >= 20`, `width_max > 0`)
    eligible = [s for s in sources if s.total_primitives >= 20 and s.width_max > 0.0]
    if not eligible or target_total <= 0:
        return []

    rng = random.Random(seed ^ 0x6A901234)
    cat_targets = _allocate_targets(target_total, GRPO_SLICE_WEIGHTS)
    struct_buckets = _index_sources_by_struct_op(eligible)
    active_struct_ops = [op for op in STRUCT_OPS if struct_buckets[op]]
    param_sources = [s for s in eligible if s.archetype.bounds_list] or eligible

    all_records: list[_DraftRecord] = []

    def _run_cat(
        cat_name: str,
        target_n: int,
        make_job: Callable[[int], tuple[Any, ...]],
        exec_job: Callable[[CliWorker, tuple[Any, ...]], tuple[_DraftRecord | None, str]],
    ) -> list[_DraftRecord]:
        collected: list[_DraftRecord] = []
        cursor = 0

        def _safe_cat(w: CliWorker, job: tuple[Any, ...]) -> tuple[_DraftRecord | None, str]:
            try:
                return exec_job(w, job)
            except BridgeError:
                return None, "bridge_error"

        for round_idx in range(14):
            rem = target_n - len(collected)
            if rem <= 0:
                break
            batch_n = _adaptive_batch_size(rem, round_idx, len(collected), cursor)
            jobs = [make_job(cursor + k) for k in range(batch_n)]
            cursor += batch_n
            for rec, reason in cli_pool.map(_safe_cat, jobs):
                if rec is None:
                    skipped[f"grpo_{cat_name}:{reason}"] += 1
                    continue
                collected.append(rec)
                if len(collected) >= target_n:
                    break
        return collected

    # 1. GRPO `param_edit`
    all_records.extend(
        _run_cat(
            "param_edit",
            cat_targets["param_edit"],
            lambda idx: (
                param_sources[(idx + rng.randrange(len(param_sources))) % len(param_sources)],
                rng.choices(PARAM_OPS, weights=PARAM_OP_WEIGHTS, k=1)[0],
                rng.randint(1, 2_000_000_000),
            ),
            lambda w, job: _build_param_edit_candidate(
                w,
                prep=job[0],
                op=job[1],
                job_seed=job[2],
                pack=pack,
                repo_root=repo_root,
                budget=budget,
                render=False,
                for_grpo=True,
                captions=captions,
            ),
        )
    )

    # 2. GRPO `struct_edit`
    if active_struct_ops:
        all_records.extend(
            _run_cat(
                "struct_edit",
                cat_targets["struct_edit"],
                lambda idx: (
                    (op_pick := active_struct_ops[idx % len(active_struct_ops)]),
                    rng.choice(struct_buckets[op_pick]),
                    rng.randint(1, 2_000_000_000),
                ),
                lambda w, job: _build_struct_edit_candidate(
                    w,
                    prep=job[1],
                    op=job[0],
                    job_seed=job[2],
                    pack=pack,
                    repo_root=repo_root,
                    budget=budget,
                    render=False,
                    for_grpo=True,
                    captions=captions,
                ),
            )
        )

    # 3. GRPO `generation` (prefer rich 3D species over bare ABOP stick figures)
    grpo_gen_sources = [s for s in eligible if s.archetype.origin != "abop_example"] or eligible
    all_records.extend(
        _run_cat(
            "generation",
            cat_targets["generation"],
            lambda idx: (
                grpo_gen_sources[
                    (idx + rng.randrange(len(grpo_gen_sources))) % len(grpo_gen_sources)
                ],
                idx % 4,
                rng.randint(1, 2_000_000_000),
            ),
            lambda w, job: _build_generation_candidate(
                w,
                prep=job[0],
                variant_idx=job[1],
                job_seed=job[2],
                pack=pack,
                repo_root=repo_root,
                budget=budget,
                for_grpo=True,
                banned_tokens=banned_tokens,
                captions=captions,
            ),
        )
    )

    rng.shuffle(all_records)
    return all_records


def _assign_ids_and_render_images(
    records: Sequence[_DraftRecord],
    *,
    id_prefix: str,
    out_dir: Path,
    render: bool,
    contact_sheet_size: int,
    viewer_pool: ViewerWorkerPool | None,
    render_fn: RenderContactSheetFn | None,
    budget: ExecutionBudget,
    skipped: Counter[str] | None = None,
    thinking: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Assign sequential IDs, stream deduplicated PNGs to disk (zero RAM buffer, zero orphans)."""
    images_dir = out_dir / "images"
    kind_counters: Counter[str] = Counter()
    max_total_toks = MAX_SFT_TOTAL_TOKENS_THINKING if thinking else MAX_SFT_TOTAL_TOKENS

    def _slot_key(bdir: Path, rseed: int, canonical_src: str) -> tuple[str, str, int]:
        return (compute_text_sha256(canonical_src), str(bdir), int(rseed))

    # Step 1: Pre-check SFT token budget BEFORE rendering or writing ANY PNG (zero orphan files!)
    eligible_records: list[_DraftRecord] = []
    for rec in records:
        payload = rec.payload
        if render and rec.pending_images and "messages" in payload:
            base_toks = estimate_sft_record_tokens(payload["messages"])
            est_total = base_toks["total"] + len(rec.image_slots_by_msg) * VISION_TOKENS_PER_IMAGE
            if est_total > max_total_toks:
                if skipped is not None:
                    skipped[f"{rec.kind}:total_token_overflow"] += 1
                continue
        eligible_records.append(rec)

    # Step 2: Deduplicate unique canonical geometry renders and stream PNGs directly to disk
    rendered_rel_paths: dict[tuple[str, str, int], str | None] = {}
    unique_jobs: list[tuple[tuple[str, str, int], str, Path, int, str]] = []
    if render:
        for rec in eligible_records:
            for src, bdir, rseed, canon_src in rec.pending_images.values():
                key = _slot_key(bdir, rseed, canon_src)
                if key not in rendered_rel_paths:
                    rendered_rel_paths[key] = None
                    key_digest = compute_text_sha256(f"{key[0]}|{key[1]}|{key[2]}")[:16]
                    rel_path = f"images/sheet_{id_prefix}_{key_digest}.png"
                    unique_jobs.append((key, src, bdir, int(rseed), rel_path))

        if unique_jobs:
            images_dir.mkdir(parents=True, exist_ok=True)
            if render_fn is not None:
                for key, src, bdir, rseed, rel_path in unique_jobs:
                    try:
                        png_bytes = render_fn(src, bdir, rseed, contact_sheet_size)
                    except BridgeError:
                        png_bytes = None
                    if png_bytes:
                        (out_dir / rel_path).write_bytes(png_bytes)
                        rendered_rel_paths[key] = rel_path
            elif viewer_pool is not None:
                def _render_one(
                    vw: ViewerWorker,
                    job: tuple[tuple[str, str, int], str, Path, int, str],
                ) -> tuple[tuple[str, str, int], str | None]:
                    key, src, bdir, rseed, rel_path = job
                    try:
                        load_resp, sheet_resp = vw.load_and_contact_sheet(
                            source=src,
                            base_dir=bdir,
                            load_args=["--seed", str(rseed)],
                            budget=budget,
                            inline_png=True,
                            size=contact_sheet_size,
                            stats=False,
                        )
                    except BridgeError:
                        return key, None
                    if (
                        load_resp.ok
                        and sheet_resp is not None
                        and sheet_resp.ok
                        and sheet_resp.png_bytes
                    ):
                        (out_dir / rel_path).write_bytes(sheet_resp.png_bytes)
                        return key, rel_path
                    return key, None

                for key, ok_rel in viewer_pool.map(_render_one, unique_jobs):
                    rendered_rel_paths[key] = ok_rel

    # Step 3: Assign sequential IDs and attach deduplicated ImagePartSpec atomically
    used_rel_paths: set[str] = set()
    final_payloads: list[dict[str, Any]] = []
    short_kind_map = {
        "param_edit": "param",
        "struct_edit": "struct",
        "generation": "gen",
        "repair": "repair",
        "critique": "critique",
    }
    for rec in eligible_records:
        payload = rec.payload
        if render and rec.pending_images and "messages" in payload:
            slot_rels: list[tuple[int, str]] = []
            render_ok = True
            for msg_idx, slot_name in sorted(rec.image_slots_by_msg.items()):
                _src, bdir, rseed, canon_src = rec.pending_images[slot_name]
                key = _slot_key(bdir, rseed, canon_src)
                rel_path = rendered_rel_paths.get(key)
                if not rel_path:
                    render_ok = False
                    break
                slot_rels.append((msg_idx, rel_path))
            if not render_ok:
                if skipped is not None:
                    skipped[f"{rec.kind}:render_failed"] += 1
                continue

            kind_counters[rec.kind] += 1
            short_kind = short_kind_map.get(rec.kind, rec.kind)
            payload["id"] = f"{id_prefix}_{short_kind}_{kind_counters[rec.kind]:06d}"

            for msg_idx, rel_path in slot_rels:
                payload["messages"][msg_idx]["parts"].append({"type": "image", "path": rel_path})
                used_rel_paths.add(rel_path)

            toks = estimate_sft_record_tokens(payload["messages"])
            payload["estimated_tokens"] = {
                "total": toks["total"],
                "vision": toks["vision"],
                "assistant_trained": toks["assistant_trained"],
            }
        else:
            kind_counters[rec.kind] += 1
            short_kind = short_kind_map.get(rec.kind, rec.kind)
            payload["id"] = f"{id_prefix}_{short_kind}_{kind_counters[rec.kind]:06d}"

        final_payloads.append(payload)

    # Step 4: Prune any rendered PNG that ended up unreferenced (e.g., partial 2-image failure)
    for rel_path in rendered_rel_paths.values():
        if rel_path and rel_path not in used_rel_paths:
            orphan = out_dir / rel_path
            if orphan.is_file():
                orphan.unlink()

    return final_payloads, len(used_rel_paths)


def _write_jsonl_lf(path: Path, records: Sequence[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(rec, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        for rec in records
    ]
    content = ("\n".join(lines) + "\n") if lines else ""
    path.write_text(content, encoding="utf-8", newline="\n")


def _summarize_tokens(
    train_recs: Sequence[dict[str, Any]],
    dev_recs: Sequence[dict[str, Any]],
    grpo_recs: Sequence[dict[str, Any]],
    *,
    thinking: bool = False,
) -> dict[str, Any]:
    def _stats(vals: list[int]) -> dict[str, int]:
        if not vals:
            return {"min": 0, "median": 0, "max": 0}
        s = sorted(vals)
        return {"min": s[0], "median": s[len(s) // 2], "max": s[-1]}

    sft_all = list(train_recs) + list(dev_recs)
    summary: dict[str, Any] = {
        "sft_total": _stats(
            [int(r["estimated_tokens"]["total"]) for r in sft_all if r.get("estimated_tokens")]
        ),
        "sft_assistant_trained": _stats(
            [
                int(r["estimated_tokens"]["assistant_trained"])
                for r in sft_all
                if r.get("estimated_tokens")
            ]
        ),
        "grpo_prompt": _stats(
            [int(r["estimated_tokens"]["total"]) for r in grpo_recs if r.get("estimated_tokens")]
        ),
    }
    if thinking:
        think_lens: list[int] = []
        for rec in sft_all:
            for msg in rec.get("messages") or ():
                if msg.get("role") == "assistant" and msg.get("train") is True:
                    text = "\n".join(
                        p["text"]
                        for p in (msg.get("parts") or ())
                        if p.get("type") == "text" and isinstance(p.get("text"), str)
                    )
                    tb, _ab, err = parse_sft_thinking_message(text)
                    if err is None and tb is not None:
                        think_lens.append(estimate_text_tokens(tb))
        summary["sft_think_tokens"] = _stats(think_lens)
    return summary


def build_synth_dataset(
    config: SynthBuildConfig,
    *,
    cli_pool: CliWorkerPool | None = None,
    viewer_pool: ViewerWorkerPool | None = None,
    render_fn: RenderContactSheetFn | None = None,
) -> SynthBuildReport:
    """Build the BP.5 multi-turn SFT + GRPO synthetic dataset cleanly and deterministically."""
    t0 = time.monotonic()
    root = find_repo_root() if config.repo_root is None else Path(config.repo_root).resolve()
    out_dir = Path(config.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    pack = load_prompt_pack(root, version="v2")
    captions = load_caption_overrides(config.captions_json)

    # Load repo banned tokens from gen_unseen_subjects.json + held-out unseen subjects
    gate_ctx = load_heldout_gate_context(root)
    banned_tokens = gate_ctx.gen_banned_tokens | UNSEEN_BENCH_BANNED_TOKENS

    inventory: SourceInventory = load_training_sources(
        repo_root=root,
        ablation_45_only=config.ablation_45_only,
        seed=config.seed,
    )
    if not inventory.train_sources:
        raise ValueError("no train sources found in repository")

    eff_workers = (
        min(4, default_cli_workers())
        if config.workers is None
        else max(1, min(8, int(config.workers)))
    )

    owns_cli = cli_pool is None
    owns_viewer = config.render and viewer_pool is None and render_fn is None
    eff_cli = (
        CliWorkerPool(
            max_workers=eff_workers,
            binary=config.cli_binary,
            timeout_s=config.cli_timeout_s,
            default_budget=config.budget,
            repo_root=root,
        )
        if owns_cli
        else cli_pool
    )
    assert eff_cli is not None
    eff_viewer: ViewerWorkerPool | None = (
        ViewerWorkerPool(
            max_workers=min(4, eff_workers),
            binary=config.viewer_binary,
            default_budget=config.budget,
            repo_root=root,
        )
        if owns_viewer
        else viewer_pool
    )

    skipped: Counter[str] = Counter()
    try:
        # Prepare all train and sft_dev sources once in parallel
        raw_train_prep = eff_cli.map(
            lambda w, arch: _prepare_single_source(
                w, arch, repo_root=root, budget=config.budget
            ),
            inventory.train_sources,
        )
        train_prepped = [p for p in raw_train_prep if p is not None]
        raw_dev_prep = eff_cli.map(
            lambda w, arch: _prepare_single_source(
                w, arch, repo_root=root, budget=config.budget
            ),
            inventory.dev_sources,
        )
        dev_prepped = [p for p in raw_dev_prep if p is not None]

        if not train_prepped:
            raise RuntimeError("all train sources failed baseline verification")

        train_fam_origins = {
            p.archetype.family_id: p.archetype.origin for p in train_prepped
        }
        extra_repairs = _load_extra_repair_traces(
            config.extra_repair_traces,
            pack=pack,
            allowed_train_family_origins=train_fam_origins,
            banned_tokens=banned_tokens,
            gate_ctx=gate_ctx,
            cli_pool=eff_cli,
            repo_root=root,
            budget=config.budget,
            skipped=skipped,
            thinking=config.thinking,
        )

        # Shared counter ensures global corpus_train generation cap <= 12 across train + sft_dev
        corpus_gen_counts: Counter[str] = Counter()

        train_drafts = _build_sft_split(
            eff_cli,
            sources=train_prepped,
            target_total=config.target_sft,
            seed=config.seed,
            pack=pack,
            repo_root=root,
            budget=config.budget,
            render=config.render,
            banned_tokens=banned_tokens,
            captions=captions,
            corpus_gen_counts=corpus_gen_counts,
            extra_repairs=extra_repairs,
            skipped=skipped,
            thinking=config.thinking,
        )

        if config.target_sft_dev is not None:
            dev_target = config.target_sft_dev
        elif config.target_sft >= 10:
            dev_target = max(5, round(config.target_sft * 0.06))
        else:
            dev_target = max(1, config.target_sft // 3)
        dev_drafts = (
            _build_sft_split(
                eff_cli,
                sources=dev_prepped,
                target_total=dev_target,
                seed=config.seed ^ 0xDE700001,
                pack=pack,
                repo_root=root,
                budget=config.budget,
                render=config.render,
                banned_tokens=banned_tokens,
                captions=captions,
                corpus_gen_counts=corpus_gen_counts,
                extra_repairs=(),
                skipped=skipped,
                thinking=config.thinking,
            )
            if dev_prepped and dev_target > 0
            else []
        )

        grpo_drafts = (
            _build_grpo_split(
                eff_cli,
                sources=train_prepped,
                target_total=config.target_grpo,
                seed=config.seed ^ 0x6A900001,
                pack=pack,
                repo_root=root,
                budget=config.budget,
                banned_tokens=banned_tokens,
                captions=captions,
                skipped=skipped,
            )
            if config.target_grpo > 0
            else []
        )

        train_records, imgs_train = _assign_ids_and_render_images(
            train_drafts,
            id_prefix="synth",
            out_dir=out_dir,
            render=config.render,
            contact_sheet_size=config.contact_sheet_size,
            viewer_pool=eff_viewer,
            render_fn=render_fn,
            budget=config.budget,
            skipped=skipped,
            thinking=config.thinking,
        )
        dev_records, imgs_dev = _assign_ids_and_render_images(
            dev_drafts,
            id_prefix="sftdev",
            out_dir=out_dir,
            render=config.render,
            contact_sheet_size=config.contact_sheet_size,
            viewer_pool=eff_viewer,
            render_fn=render_fn,
            budget=config.budget,
            skipped=skipped,
            thinking=config.thinking,
        )
        grpo_records, _ = _assign_ids_and_render_images(
            grpo_drafts,
            id_prefix="grpo",
            out_dir=out_dir,
            render=False,
            contact_sheet_size=config.contact_sheet_size,
            viewer_pool=None,
            render_fn=None,
            budget=config.budget,
            skipped=skipped,
        )
    finally:
        if owns_cli:
            eff_cli.close()
        if owns_viewer and eff_viewer is not None:
            eff_viewer.close()

    # Write LF UTF-8 JSONL files and build_manifest.json (removing stale split files on rebuild)
    _write_jsonl_lf(out_dir / "train.jsonl", train_records)
    for split_name, split_recs in (
        ("sft_dev.jsonl", dev_records),
        ("grpo_train.jsonl", grpo_records),
    ):
        split_path = out_dir / split_name
        if split_recs:
            _write_jsonl_lf(split_path, split_recs)
        elif split_path.exists():
            split_path.unlink()

    train_slices = Counter(str(r["task_kind"]) for r in train_records)
    dev_slices = Counter(str(r["task_kind"]) for r in dev_records)
    grpo_cats = Counter(str(r["category"]) for r in grpo_records)
    origin_counts = Counter(
        str(r["provenance"]["origin"]) for r in (*train_records, *dev_records, *grpo_records)
    )

    train_used_fids = tuple(
        sorted(
            {
                fid
                for r in (*train_records, *grpo_records)
                for fid in r["provenance"]["source_family_ids"]
            }
        )
    )
    dev_used_fids = tuple(
        sorted({fid for r in dev_records for fid in r["provenance"]["source_family_ids"]})
    )

    report = SynthBuildReport(
        out_dir=str(out_dir),
        seed=config.seed,
        ablation_45_only=config.ablation_45_only,
        render_enabled=config.render,
        prompt_pack_version="v2",
        prompt_pack_sha256=pack.sha256,
        train_count=len(train_records),
        sft_dev_count=len(dev_records),
        grpo_count=len(grpo_records),
        images_written=imgs_train + imgs_dev,
        train_slice_counts=dict(sorted(train_slices.items())),
        sft_dev_slice_counts=dict(sorted(dev_slices.items())),
        grpo_category_counts=dict(sorted(grpo_cats.items())),
        origin_counts=dict(sorted(origin_counts.items())),
        skipped_counts=dict(sorted(skipped.items())),
        train_family_ids=train_used_fids,
        sft_dev_family_ids=dev_used_fids,
        token_summary=_summarize_tokens(
            train_records, dev_records, grpo_records, thinking=config.thinking
        ),
        elapsed_s=time.monotonic() - t0,
        thinking_mode=config.thinking,
    )

    (out_dir / "build_manifest.json").write_text(
        json.dumps(report.to_dict(), indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return report


__all__ = [
    "FAULT_OPS",
    "FAULT_OP_WEIGHTS_THINKING",
    "GRPO_SLICE_WEIGHTS",
    "PARAM_OPS",
    "SFT_SLICE_WEIGHTS",
    "SFT_SLICE_WEIGHTS_THINKING",
    "STRUCT_OPS",
    "PreparedSource",
    "RenderContactSheetFn",
    "SynthBuildConfig",
    "SynthBuildReport",
    "build_synth_dataset",
]
