"""Strict two-level automated leakage & integrity gate (`rp-ai synth-validate`, BP.5 §5.1/§5.3).

Hard-fails (`ok=False`, CLI exit `1`) on ANY violation:
1. Level 1 (Provenance & Allowlist): missing/invalid provenance, disallowed origin, any reference
   to `val`/`test` families in `corpus/splits.v2.lock.json`, any path under `benchmarks/v2/`, any
   starter hash in `benchmarks/v2/starters.lock.json` or `cmaes/targets.{val,test}.v2.json`,
   or any topology overlap between `train.jsonl` (+ `grpo_train.jsonl`) and `sft_dev.jsonl`.
2. Level 2 (Content SHA-256 & Structural Similarity): extracts EVERY `.rp` block from EVERY user
   and assistant message (plus GRPO `starter_source`) and rejects any SHA-256 match or normalized
   structural similarity (`normalize_rules_tokens`) `>= 0.72` against any held-out `val`, `test`,
   `full`-fixture, or `smoke`-fixture file.
3. Subject / Prompt Leakage: rejects any `generation` prompt matching `banned_tokens` from
   `benchmarks/v2/gen_unseen_subjects.json` (plus held-out unseen benchmark subjects) or any
   verbatim instruction from `benchmarks/v2/{tasks,smoke,gen_unseen}.json`.
4. Schema, Loss-Masking, Extractor, Image, Token-Budget, GRPO & Anti-Memorization Integrity:
   - `schema_version == 1`, `prompt_pack_version == "v2"`, exact `prompt_pack_sha256` match,
   - SFT: `train=false` on all system/user/broken-repair Turn 1 turns, >= 1 `train=true` assistant
     turn, `extract_response` clean on every `train=true` turn, `assistant_trained <= 3,500`,
     `total <= 11,500` (with 1,000 vision tokens/image), every referenced image file exists on disk,
   - GRPO: zero images in `prompt_messages`, zero `silhouette_*` assertions, valid `AssertionSpec`
     with >= 1 `role="target"`, prompt estimated tokens `<= 7,800`,
   - `corpus_train` generation anti-memorization cap: `<= 12` records per `corpus_train` family.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from ..agent.extractor import TurnKind, extract_response
from ..agent.prompts import load_prompt_pack
from ..bench.schema import (
    AssertionSpec,
    SilhouetteBandRatioAssertion,
    SilhouetteWidthRatioAssertion,
    load_benchmark_suite,
    load_gen_unseen_subjects,
    load_starters_lock,
)
from ..bridge import find_repo_root
from ..corpus.schema import load_manifest, load_split_lock, split_lock_filename
from ..corpus.similarity import find_banned_token_hits
from .captions import UNSEEN_BENCH_BANNED_TOKENS
from .sources import ALLOWED_SOURCE_ORIGINS
from .tokens import (
    CORPUS_TRAIN_GEN_CAP,
    HELDOUT_SIMILARITY_THRESHOLD,
    MAX_ASSISTANT_TRAINED_TOKENS,
    MAX_ASSISTANT_TRAINED_TOKENS_THINKING,
    MAX_GRPO_PROMPT_TOKENS,
    MAX_SFT_TOTAL_TOKENS,
    MAX_SFT_TOTAL_TOKENS_THINKING,
    THINK_CLOSE_TAG,
    THINK_OPEN_TAG,
    HeldoutSimilarityIndex,
    estimate_grpo_prompt_tokens,
    estimate_sft_record_tokens,
    estimate_text_tokens,
    extract_rp_blocks_and_residual,
    looks_like_rp_source,
    parse_sft_thinking_message,
)

_SFT_TASK_KINDS = frozenset({"param_edit", "struct_edit", "generation", "repair", "critique"})
_GRPO_CATEGORIES = frozenset({"param_edit", "struct_edit", "generation"})
_SFT_ALLOWED_KEYS = frozenset(
    {
        "id",
        "schema_version",
        "task_kind",
        "prompt_pack_version",
        "prompt_pack_sha256",
        "messages",
        "provenance",
        "estimated_tokens",
    }
)
_GRPO_ALLOWED_KEYS = frozenset(
    {
        "id",
        "schema_version",
        "category",
        "prompt_pack_version",
        "prompt_pack_sha256",
        "base_dir",
        "prompt_messages",
        "starter_source",
        "starter_stats",
        "seed",
        "assertions",
        "provenance",
        "estimated_tokens",
    }
)
_MESSAGE_ROLES = frozenset({"system", "user", "assistant"})
_BENCH_V2_PATH_RE = re.compile(r"benchmarks[\\/]v2", re.IGNORECASE)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EMBEDDED_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_IDENT_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_ASSERTIONS_ADAPTER: TypeAdapter[list[AssertionSpec]] = TypeAdapter(list[AssertionSpec])

_PROMPT_SECTION_STOPS: tuple[str, ...] = (
    "\n\nStarter `.rp`:",
    '\n\nIf you use predefined `.s` surfaces',
    "\n\nReturn brief reasoning",
    "\n\nCurrent `.rp`:",
    "\n\nCurrent morphology",
    "\n\nAttached image:",
)


def _reject_nonfinite(constant: str) -> Any:
    raise ValueError(f"JSON non-finite numeric constant is forbidden: {constant!r}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate JSON key {k!r}")
        out[k] = v
    return out


def _strict_json_loads(line: str) -> Any:
    return json.loads(
        line,
        parse_constant=_reject_nonfinite,
        object_pairs_hook=_reject_duplicate_keys,
    )


def _norm_instruction(text: str) -> str:
    return " ".join(text.lower().split())


def _strip_known_prompt_suffixes(text: str) -> str:
    """Strip known Prompt Pack v2 trailing boilerplate while preserving all paragraphs before it."""
    cut = len(text)
    for stop in _PROMPT_SECTION_STOPS:
        pos = text.find(stop)
        if pos >= 0 and pos < cut:
            cut = pos
    return text[:cut].strip()


def _extract_instruction_from_user_prompt(text: str) -> str:
    """Extract the full (potentially multi-paragraph) instruction from a Prompt Pack v2 turn."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for marker in ("Original instruction:\n", "Instruction:\n"):
        idx = normalized.find(marker)
        if idx >= 0:
            rest = normalized[idx + len(marker) :]
            return _strip_known_prompt_suffixes(rest)
    return _strip_known_prompt_suffixes(normalized)


def _extract_generation_scan_text(user_text: str) -> str:
    """Return full text to scan for banned subjects in a generation or gen-Critique user turn."""
    normalized = user_text.replace("\r\n", "\n").replace("\r", "\n")
    if "Original instruction:\n" in normalized:
        return _extract_instruction_from_user_prompt(normalized)
    # For Turn 1 generation prompts, strip only the known Prompt Pack v2 header & boilerplate
    # suffix — NEVER truncate at the first `\n\n` so multi-paragraph prompts are scanned in full.
    body = normalized
    prefix_marker = "Instruction:\n"
    idx = body.find(prefix_marker)
    if idx >= 0:
        body = body[idx + len(prefix_marker) :]
    return _strip_known_prompt_suffixes(body)


def _iter_strings_recursive(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_iter_strings_recursive(item))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                out.append(k)
            out.extend(_iter_strings_recursive(v))
    return out


def _infer_assistant_turn_kind(prev_user_text: str) -> TurnKind:
    s = prev_user_text.lstrip()
    if s.startswith(("Critique:", "First Visual Critique:")):
        return "critique"
    if s.startswith("Final Repair required"):
        return "final_repair"
    if s.startswith("Repair required"):
        return "repair"
    return "draft"


def _is_generation_user_prompt(user_text: str) -> bool:
    return user_text.lstrip().startswith("Task: Create a complete")


@dataclass(frozen=True, slots=True)
class DatasetValidationReport:
    """Aggregate report from `rp-ai synth-validate`."""

    dataset_dir: str
    repo_root: str
    ok: bool
    train_count: int = 0
    sft_dev_count: int = 0
    grpo_count: int = 0
    rp_blocks_checked: int = 0
    heldout_refs_count: int = 0
    errors: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    corpus_train_gen_counts: dict[str, int] = field(default_factory=dict)
    elapsed_s: float = 0.0
    thinking_mode: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_dir": self.dataset_dir,
            "repo_root": self.repo_root,
            "ok": self.ok,
            "thinking_mode": self.thinking_mode,
            "train_count": self.train_count,
            "sft_dev_count": self.sft_dev_count,
            "grpo_count": self.grpo_count,
            "rp_blocks_checked": self.rp_blocks_checked,
            "heldout_refs_count": self.heldout_refs_count,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "corpus_train_gen_counts": dict(sorted(self.corpus_train_gen_counts.items())),
            "elapsed_s": round(self.elapsed_s, 3),
        }


@dataclass(frozen=True, slots=True)
class HeldoutGateContext:
    """All held-out repo artifacts loaded once for `synth-validate`."""

    expected_prompt_pack_sha256: str
    expected_system_prompt: str
    train_corpus_ids: frozenset[str]
    heldout_corpus_ids: frozenset[str]
    forbidden_starter_hashes: frozenset[str]
    similarity_index: HeldoutSimilarityIndex
    gen_banned_tokens: frozenset[str]
    benchmark_instructions: tuple[tuple[str, str], ...]  # (task_label, normalized_instruction)
    load_errors: tuple[str, ...] = ()


def load_heldout_gate_context(repo_root: Path) -> HeldoutGateContext:
    """Load all frozen held-out corpus/benchmark artifacts for Level-1 & Level-2 checks."""
    root = Path(repo_root).resolve()
    load_errors: list[str] = []

    try:
        pack = load_prompt_pack(root, version="v2")
        expected_sha = pack.sha256
        expected_sys = pack.system_prompt
    except (OSError, ValueError) as exc:
        load_errors.append(f"failed to load Prompt Pack v2: {exc}")
        expected_sha = ""
        expected_sys = ""

    train_corpus_ids: set[str] = set()
    heldout_corpus_ids: set[str] = set()
    ref_sources: list[tuple[str, str]] = []
    extra_hashes: list[tuple[str, str]] = []

    corpus_dir = root / "corpus"
    corpus_manifest_path = corpus_dir / "manifest.json"
    if not corpus_manifest_path.is_file():
        load_errors.append(f"missing corpus manifest: {corpus_manifest_path}")
    else:
        try:
            manifest = load_manifest(corpus_manifest_path)
            lock_path = corpus_dir / split_lock_filename(manifest.split_version)
            if not lock_path.is_file():
                load_errors.append(f"missing corpus split lockfile: {lock_path}")
                split_map = {fam.family_id: fam.split for fam in manifest.families}
            else:
                lock = load_split_lock(lock_path)
                for err in manifest.check_split_lock(lock):
                    load_errors.append(f"corpus split lock error: {err}")
                split_map = dict(lock.splits)

            fam_by_id = {fam.family_id: fam for fam in manifest.families}
            for fid, sp in sorted(split_map.items()):
                if sp == "train":
                    train_corpus_ids.add(fid)
                elif sp in ("val", "test"):
                    heldout_corpus_ids.add(fid)
                    fam = fam_by_id.get(fid)
                    if fam is not None:
                        rp_path = (corpus_dir / fam.path).resolve()
                        if rp_path.is_file():
                            ref_sources.append((f"{sp}:{fid}", rp_path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            load_errors.append(f"invalid corpus metadata: {exc}")

    # Frozen v2 starters lockfile & disk starters
    v2_dir = root / "benchmarks" / "v2"
    starters_lock_path = v2_dir / "starters.lock.json"
    if not starters_lock_path.is_file():
        load_errors.append(f"missing v2 starters.lock.json: {starters_lock_path}")
    else:
        try:
            st_lock = load_starters_lock(starters_lock_path)
            for rel_key, entry in sorted(st_lock.starters.items()):
                extra_hashes.append((f"starters_lock:{rel_key}", entry.sha256))
                if entry.source_family_id:
                    heldout_corpus_ids.add(entry.source_family_id)
        except (OSError, ValueError) as exc:
            load_errors.append(f"invalid starters.lock.json: {exc}")

    starters_root = v2_dir / "starters"
    for split_sub in ("full", "smoke"):
        sub_dir = starters_root / split_sub
        if sub_dir.is_dir():
            for rp_file in sorted(sub_dir.glob("*.rp")):
                ref_sources.append(
                    (f"v2_{split_sub}_starter:{rp_file.name}", rp_file.read_text(encoding="utf-8"))
                )

    # Frozen CMA-ES val/test targets (fail-closed if missing, matching starters.lock.json)
    cmaes_dir = v2_dir / "cmaes"
    for target_fname in ("targets.val.v2.json", "targets.test.v2.json"):
        tp = cmaes_dir / target_fname
        if not tp.is_file():
            load_errors.append(f"missing CMA-ES target file: {tp}")
            continue
        try:
            payload = json.loads(tp.read_text(encoding="utf-8"))
            for item in payload.get("targets", ()):
                if isinstance(item, dict):
                    fid = item.get("family_id")
                    if isinstance(fid, str) and fid.strip():
                        heldout_corpus_ids.add(fid.strip())
                    sha = item.get("starter_sha256")
                    if isinstance(sha, str) and _SHA256_RE.fullmatch(sha.strip()):
                        extra_hashes.append(
                            (f"cmaes_{target_fname}:{item.get('item_id', '?')}", sha.strip())
                        )
        except (OSError, ValueError) as exc:
            load_errors.append(f"invalid {target_fname}: {exc}")

    # Banned subject tokens (`gen_unseen_subjects.json` + held-out unseen benchmark subjects)
    gen_banned: set[str] = set(UNSEEN_BENCH_BANNED_TOKENS)
    subjects_path = v2_dir / "gen_unseen_subjects.json"
    if not subjects_path.is_file():
        load_errors.append(f"missing gen_unseen_subjects.json: {subjects_path}")
    else:
        try:
            lock_subj = load_gen_unseen_subjects(subjects_path)
            for entry in lock_subj.subjects.values():
                gen_banned.update(entry.banned_tokens)
                if entry.source_family_id:
                    heldout_corpus_ids.add(entry.source_family_id)
        except (OSError, ValueError) as exc:
            load_errors.append(f"invalid gen_unseen_subjects.json: {exc}")

    # Benchmark instructions for verbatim leakage checks
    bench_instructions: list[tuple[str, str]] = []
    for suite_fname in ("tasks.json", "smoke.json", "gen_unseen.json"):
        sp = v2_dir / suite_fname
        if not sp.is_file():
            load_errors.append(f"missing benchmark suite: {sp}")
            continue
        try:
            suite = load_benchmark_suite(sp)
            for task in suite.tasks:
                norm = _norm_instruction(task.instruction)
                if norm:
                    bench_instructions.append((f"{suite_fname}:{task.id}", norm))
        except (OSError, ValueError) as exc:
            load_errors.append(f"invalid {suite_fname}: {exc}")

    if not ref_sources:
        load_errors.append("no held-out val/test/starter `.rp` references found for Level-2 gate")

    sim_index = HeldoutSimilarityIndex(
        ref_sources,
        extra_forbidden_hashes=extra_hashes,
        threshold=HELDOUT_SIMILARITY_THRESHOLD,
    )
    forbidden_hashes = frozenset(sim_index.forbidden_hashes.keys())

    return HeldoutGateContext(
        expected_prompt_pack_sha256=expected_sha,
        expected_system_prompt=expected_sys,
        train_corpus_ids=frozenset(train_corpus_ids),
        heldout_corpus_ids=frozenset(heldout_corpus_ids),
        forbidden_starter_hashes=forbidden_hashes,
        similarity_index=sim_index,
        gen_banned_tokens=frozenset(gen_banned),
        benchmark_instructions=tuple(bench_instructions),
        load_errors=tuple(load_errors),
    )


def _validate_provenance(
    prov: Any,
    *,
    ctx: HeldoutGateContext,
    prefix: str,
    errors: list[str],
) -> tuple[str | None, list[str]]:
    if not isinstance(prov, dict):
        errors.append(f"{prefix}: missing or non-object 'provenance'")
        return None, []

    origin = prov.get("origin")
    if not isinstance(origin, str) or origin.strip() not in ALLOWED_SOURCE_ORIGINS:
        allowed_list = sorted(ALLOWED_SOURCE_ORIGINS)
        errors.append(f"{prefix}: provenance.origin={origin!r} not in allowed {allowed_list}")
        origin_clean: str | None = None
    else:
        origin_clean = origin.strip()

    raw_fids = prov.get("source_family_ids")
    fids: list[str] = []
    if not isinstance(raw_fids, list) or not raw_fids:
        errors.append(f"{prefix}: provenance.source_family_ids must be a non-empty list")
    else:
        for item in raw_fids:
            if not isinstance(item, str) or not item.strip():
                errors.append(
                    f"{prefix}: provenance.source_family_ids contains invalid entry {item!r}"
                )
                continue
            fid = item.strip()
            if "/" in fid or "\\" in fid or ".." in fid:
                errors.append(
                    f"{prefix}: provenance.source_family_ids contains path separator/traversal "
                    f"{fid!r}"
                )
            fids.append(fid)
            if fid in ctx.heldout_corpus_ids:
                errors.append(
                    f"{prefix}: Level-1 leak — provenance references held-out family {fid!r}"
                )
            if (
                origin_clean == "corpus_train"
                and ctx.train_corpus_ids
                and fid not in ctx.train_corpus_ids
            ):
                errors.append(
                    f"{prefix}: Level-1 leak — corpus_train family {fid!r} not in locked train"
                )

    seed = prov.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int):
        errors.append(f"{prefix}: provenance.seed must be an integer, got {seed!r}")

    mut_ops = prov.get("mutation_ops", [])
    if not isinstance(mut_ops, list) or any(
        not isinstance(op, str) or not op.strip() for op in mut_ops
    ):
        errors.append(f"{prefix}: provenance.mutation_ops must be a list of non-empty strings")

    # Deep scan every string in provenance for benchmarks/v2 paths, held-out hashes, or held-out IDs
    reported_hashes: set[str] = set()
    reported_ids: set[str] = {fid for fid in fids if fid in ctx.heldout_corpus_ids}
    for s in _iter_strings_recursive(prov):
        s_strip = s.strip()
        if _BENCH_V2_PATH_RE.search(s_strip):
            errors.append(
                f"{prefix}: Level-1 leak — provenance references benchmarks/v2 path ({s_strip!r})"
            )
        for hex_match in _EMBEDDED_SHA256_RE.findall(s_strip):
            hex_lower = hex_match.lower()
            if hex_lower in ctx.forbidden_starter_hashes and hex_lower not in reported_hashes:
                reported_hashes.add(hex_lower)
                errors.append(
                    f"{prefix}: Level-1 leak — provenance has held-out SHA-256 ({hex_lower[:12]})"
                )
        for tok in _IDENT_TOKEN_RE.findall(s_strip):
            if tok in ctx.heldout_corpus_ids and tok not in reported_ids:
                reported_ids.add(tok)
                errors.append(
                    f"{prefix}: Level-1 leak — provenance references held-out ID {tok!r}"
                )

    return origin_clean, fids


def _check_rp_block_leakage(
    block: str,
    *,
    ctx: HeldoutGateContext,
    prefix: str,
    errors: list[str],
) -> None:
    sha_hit, sim_hit = ctx.similarity_index.check_source(block)
    if sha_hit is not None:
        errors.append(f"{prefix}: Level-2 leak — exact SHA-256 match against held-out {sha_hit}")
    elif sim_hit is not None:
        label, jac, seq = sim_hit
        errors.append(
            f"{prefix}: Level-2 leak — structural similarity against held-out {label} "
            f"(jaccard={jac:.3f}, seq={seq:.3f} >= {ctx.similarity_index.threshold})"
        )


def _scan_message_rp_leakage(
    msg_text: str,
    *,
    ctx: HeldoutGateContext,
    prefix: str,
    errors: list[str],
    check_whole_sha_if_no_blocks: bool = False,
) -> int:
    """Scan all `.rp`-like fenced blocks (any tag) AND unfenced residual `.rp` text in a message."""
    checked = 0
    blocks, residual = extract_rp_blocks_and_residual(msg_text)
    for b_idx, block in enumerate(blocks):
        checked += 1
        _check_rp_block_leakage(block, ctx=ctx, prefix=f"{prefix}.rp[{b_idx}]", errors=errors)
    if residual.strip() and looks_like_rp_source(residual):
        checked += 1
        _check_rp_block_leakage(residual, ctx=ctx, prefix=f"{prefix}.raw_rp", errors=errors)
    elif not blocks and check_whole_sha_if_no_blocks and msg_text.strip():
        sha_hit, _ = ctx.similarity_index.check_source(msg_text)
        if sha_hit is not None:
            errors.append(f"{prefix}: Level-2 leak — exact SHA-256 match against {sha_hit}")
    return checked


def _check_prompt_leakage(
    user_text: str,
    *,
    is_generation: bool,
    ctx: HeldoutGateContext,
    prefix: str,
    errors: list[str],
) -> None:
    instr = _extract_instruction_from_user_prompt(user_text)
    norm_instr = _norm_instruction(instr)
    norm_full = _norm_instruction(user_text)

    for task_lbl, bench_norm in ctx.benchmark_instructions:
        if norm_instr == bench_norm or (len(bench_norm) >= 24 and bench_norm in norm_full):
            errors.append(
                f"{prefix}: prompt leak — matches verbatim benchmark instruction from {task_lbl}"
            )
            break

    if is_generation:
        scan_text = _extract_generation_scan_text(user_text)
        hits = find_banned_token_hits(scan_text, ctx.gen_banned_tokens)
        if hits:
            errors.append(
                f"{prefix}: generation prompt hits held-out banned token(s): {', '.join(hits)}"
            )


def _validate_image_part(
    part_path: str,
    *,
    dataset_root: Path,
    prefix: str,
    errors: list[str],
) -> None:
    s = part_path.strip()
    if not s:
        errors.append(f"{prefix}: image part path must be non-empty")
        return
    if _BENCH_V2_PATH_RE.search(s):
        errors.append(f"{prefix}: image path references benchmarks/v2: {s!r}")
    raw = Path(s)
    if raw.is_absolute():
        resolved = raw.resolve()
        if not resolved.is_relative_to(dataset_root):
            errors.append(f"{prefix}: image path escapes dataset_dir: {s!r}")
            return
    else:
        resolved = (dataset_root / raw).resolve()
        if not resolved.is_relative_to(dataset_root):
            errors.append(f"{prefix}: relative image path escapes dataset_dir: {s!r}")
            return
    if not resolved.is_file():
        errors.append(f"{prefix}: missing image file on disk: {s!r}")
        return
    if resolved.stat().st_size == 0:
        errors.append(f"{prefix}: image file is empty (0 bytes): {s!r}")


def _validate_sft_file(
    jsonl_path: Path,
    *,
    split_name: str,
    dataset_root: Path,
    ctx: HeldoutGateContext,
    seen_ids: set[str],
    corpus_train_gen_counts: Counter[str],
    errors: list[str],
    thinking_mode: bool = False,
) -> tuple[int, set[str], int]:
    """Validate one SFT JSONL file (`train.jsonl` or `sft_dev.jsonl`).

    Returns `(record_count, family_ids_used, rp_blocks_checked)`.
    """
    count = 0
    fams_used: set[str] = set()
    rp_blocks_checked = 0
    max_asst_toks = (
        MAX_ASSISTANT_TRAINED_TOKENS_THINKING if thinking_mode else MAX_ASSISTANT_TRAINED_TOKENS
    )
    max_total_toks = MAX_SFT_TOTAL_TOKENS_THINKING if thinking_mode else MAX_SFT_TOTAL_TOKENS

    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            prefix = f"{split_name}:{line_no}"
            try:
                rec = _strict_json_loads(stripped)
            except ValueError as exc:
                errors.append(f"{prefix}: invalid JSON: {exc}")
                continue
            if not isinstance(rec, dict):
                errors.append(f"{prefix}: record must be a JSON object")
                continue

            count += 1
            rec_id = rec.get("id")
            if not isinstance(rec_id, str) or not rec_id.strip():
                errors.append(f"{prefix}: missing or empty 'id'")
                rec_id_lbl = f"<line {line_no}>"
            else:
                rec_id_lbl = rec_id.strip()
                prefix = f"{split_name}:{rec_id_lbl}"
                if rec_id_lbl in seen_ids:
                    errors.append(f"{prefix}: duplicate record id {rec_id_lbl!r}")
                seen_ids.add(rec_id_lbl)

            extra_keys = set(rec.keys()) - _SFT_ALLOWED_KEYS
            if extra_keys:
                errors.append(f"{prefix}: unexpected top-level keys {sorted(extra_keys)}")

            if rec.get("schema_version") != 1 or isinstance(rec.get("schema_version"), bool):
                sv = rec.get("schema_version")
                errors.append(f"{prefix}: schema_version must be 1, got {sv!r}")

            task_kind = rec.get("task_kind")
            if task_kind not in _SFT_TASK_KINDS:
                errors.append(f"{prefix}: invalid task_kind {task_kind!r}")

            if rec.get("prompt_pack_version") != "v2":
                ppv = rec.get("prompt_pack_version")
                errors.append(f"{prefix}: prompt_pack_version must be 'v2', got {ppv!r}")

            sha = rec.get("prompt_pack_sha256")
            if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
                errors.append(f"{prefix}: invalid prompt_pack_sha256 {sha!r}")
            elif ctx.expected_prompt_pack_sha256 and sha != ctx.expected_prompt_pack_sha256:
                exp_sha = ctx.expected_prompt_pack_sha256[:12]
                errors.append(
                    f"{prefix}: prompt_pack_sha256 {sha[:12]} != expected v2 {exp_sha}"
                )

            origin, fids = _validate_provenance(
                rec.get("provenance"), ctx=ctx, prefix=prefix, errors=errors
            )
            fams_used.update(fids)

            if task_kind == "generation" and origin == "corpus_train":
                for fid in fids:
                    corpus_train_gen_counts[fid] += 1

            messages = rec.get("messages")
            if not isinstance(messages, list) or len(messages) < 3:
                errors.append(f"{prefix}: messages must be a list of >= 3 turns")
                continue

            if not isinstance(messages[0], dict) or messages[0].get("role") != "system":
                errors.append(f"{prefix}: messages[0] must have role='system'")

            trained_assistant_count = 0
            last_user_text = ""
            record_is_generation = task_kind == "generation"
            last_asst_idx = max(
                (
                    idx
                    for idx, m in enumerate(messages)
                    if isinstance(m, dict) and m.get("role") == "assistant"
                ),
                default=-1,
            )
            if thinking_mode:
                if last_asst_idx != len(messages) - 1:
                    errors.append(
                        f"{prefix}: thinking mode requires final message to be role='assistant' "
                        "(no trailing user/system turn)"
                    )
                elif (
                    isinstance(messages[last_asst_idx], dict)
                    and messages[last_asst_idx].get("train") is not True
                ):
                    errors.append(
                        f"{prefix}: thinking mode requires final assistant turn to set train=true"
                    )

            for m_idx, msg in enumerate(messages):
                m_pref = f"{prefix}.messages[{m_idx}]"
                if not isinstance(msg, dict):
                    errors.append(f"{m_pref}: message must be a JSON object")
                    continue
                extra_m = set(msg.keys()) - {"role", "train", "parts"}
                if extra_m:
                    errors.append(f"{m_pref}: unexpected keys {sorted(extra_m)}")

                role = msg.get("role")
                train_flag = msg.get("train")
                parts = msg.get("parts")
                if role not in _MESSAGE_ROLES:
                    errors.append(f"{m_pref}: invalid role {role!r}")
                if not isinstance(train_flag, bool):
                    errors.append(f"{m_pref}: 'train' must be a JSON boolean, got {train_flag!r}")
                elif role in ("system", "user") and train_flag:
                    errors.append(f"{m_pref}: {role!r} turn must have train=false, got train=true")

                if not isinstance(parts, list) or not parts:
                    errors.append(f"{m_pref}: parts must be a non-empty list")
                    continue

                msg_text_chunks: list[str] = []
                for p_idx, part in enumerate(parts):
                    p_pref = f"{m_pref}.parts[{p_idx}]"
                    if not isinstance(part, dict):
                        errors.append(f"{p_pref}: part must be a JSON object")
                        continue
                    ptype = part.get("type")
                    if ptype == "text":
                        extra_p = set(part.keys()) - {"type", "text"}
                        if extra_p:
                            errors.append(f"{p_pref}: unexpected keys {sorted(extra_p)}")
                        tval = part.get("text")
                        if not isinstance(tval, str) or not tval:
                            errors.append(f"{p_pref}: text part must be a non-empty string")
                        else:
                            msg_text_chunks.append(tval)
                    elif ptype == "image":
                        extra_p = set(part.keys()) - {"type", "path"}
                        if extra_p:
                            errors.append(f"{p_pref}: unexpected keys {sorted(extra_p)}")
                        if role != "user":
                            errors.append(f"{p_pref}: image part forbidden in role={role!r}")
                        pval = part.get("path")
                        if not isinstance(pval, str):
                            errors.append(f"{p_pref}: image path must be a string")
                        else:
                            _validate_image_part(
                                pval, dataset_root=dataset_root, prefix=p_pref, errors=errors
                            )
                    else:
                        errors.append(f"{p_pref}: invalid part type {ptype!r}")

                msg_text = "\n".join(msg_text_chunks)
                if role == "system":
                    if (
                        m_idx == 0
                        and ctx.expected_system_prompt
                        and msg_text != ctx.expected_system_prompt
                    ):
                        errors.append(
                            f"{m_pref}: system prompt text does not match Prompt Pack v2 exactly"
                        )
                        rp_blocks_checked += _scan_message_rp_leakage(
                            msg_text, ctx=ctx, prefix=m_pref, errors=errors
                        )
                    elif m_idx != 0:
                        errors.append(f"{m_pref}: unexpected 'system' turn at index {m_idx}")
                        rp_blocks_checked += _scan_message_rp_leakage(
                            msg_text, ctx=ctx, prefix=m_pref, errors=errors
                        )
                elif role == "user":
                    last_user_text = msg_text
                    if m_idx == 1 and _is_generation_user_prompt(msg_text):
                        record_is_generation = True
                    is_gen_scan = record_is_generation and (
                        m_idx == 1 or _infer_assistant_turn_kind(msg_text) == "critique"
                    )
                    _check_prompt_leakage(
                        msg_text,
                        is_generation=is_gen_scan,
                        ctx=ctx,
                        prefix=m_pref,
                        errors=errors,
                    )
                    # Level 2 check on every `.rp` block (any fence tag) + unfenced residual
                    rp_blocks_checked += _scan_message_rp_leakage(
                        msg_text, ctx=ctx, prefix=m_pref, errors=errors
                    )
                elif role == "assistant":
                    # Level 2 check on every `.rp` block + unfenced residual (masked or trained)
                    rp_blocks_checked += _scan_message_rp_leakage(
                        msg_text,
                        ctx=ctx,
                        prefix=m_pref,
                        errors=errors,
                        check_whole_sha_if_no_blocks=True,
                    )

                    if not thinking_mode:
                        if THINK_OPEN_TAG in msg_text or THINK_CLOSE_TAG in msg_text:
                            errors.append(
                                f"{m_pref}: non-thinking mode forbids <think>/</think> tags in "
                                "assistant turns"
                            )
                    elif m_idx != last_asst_idx:
                        if train_flag is True:
                            errors.append(
                                f"{m_pref}: thinking mode requires train=false on non-final "
                                "assistant turns"
                            )
                        if THINK_OPEN_TAG in msg_text or THINK_CLOSE_TAG in msg_text:
                            errors.append(
                                f"{m_pref}: thinking mode forbids <think>/</think> in non-final "
                                "assistant turns"
                            )

                    # Enforce `train=false` on ANY assistant turn preceding a Repair prompt
                    # (regardless of `task_kind`) AND on Turn 1 of any Critique Refine record.
                    if (
                        m_idx + 1 < len(messages)
                        and isinstance(messages[m_idx + 1], dict)
                        and messages[m_idx + 1].get("role") == "user"
                    ):
                        nxt_parts = messages[m_idx + 1].get("parts") or ()
                        nxt_text = "\n".join(
                            p.get("text", "")
                            for p in nxt_parts
                            if isinstance(p, dict) and p.get("type") == "text"
                        )
                        nxt_kind = _infer_assistant_turn_kind(nxt_text)
                        if nxt_kind in ("repair", "final_repair") and train_flag is True:
                            errors.append(
                                f"{m_pref}: broken assistant turn before Repair must have "
                                "train=false"
                            )
                        elif (
                            nxt_kind == "critique"
                            and train_flag is True
                            and m_idx + 2 < len(messages)
                            and isinstance(messages[m_idx + 2], dict)
                            and messages[m_idx + 2].get("role") == "assistant"
                        ):
                            crit_asst_parts = messages[m_idx + 2].get("parts") or ()
                            crit_asst_text = "\n".join(
                                p.get("text", "")
                                for p in crit_asst_parts
                                if isinstance(p, dict) and p.get("type") == "text"
                            )
                            crit_for_ext = crit_asst_text
                            if thinking_mode:
                                _ct, crit_ans, crit_err = parse_sft_thinking_message(
                                    crit_asst_text
                                )
                                if crit_err is None:
                                    crit_for_ext = crit_ans
                            crit_ext = extract_response(crit_for_ext, turn_kind="critique")
                            if crit_ext.kind != "accept":
                                errors.append(
                                    f"{m_pref}: flawed Turn 1 before Critique refine must have "
                                    "train=false"
                                )

                    if train_flag is True:
                        trained_assistant_count += 1
                        tkind = _infer_assistant_turn_kind(last_user_text)
                        extract_body = msg_text
                        if thinking_mode:
                            think_body, answer_body, think_err = parse_sft_thinking_message(
                                msg_text
                            )
                            if think_err is not None:
                                errors.append(f"{m_pref}: thinking contract violation: {think_err}")
                            if think_body is not None:
                                extract_body = answer_body
                                if record_is_generation:
                                    th_hits = find_banned_token_hits(
                                        think_body, ctx.gen_banned_tokens
                                    )
                                    if th_hits:
                                        errors.append(
                                            f"{m_pref}: generation <think> hits held-out banned "
                                            f"token(s): {', '.join(th_hits)}"
                                        )
                        ext = extract_response(extract_body, turn_kind=tkind)
                        if ext.kind == "extract_error":
                            errors.append(
                                f"{m_pref}: extractor failed on train=true (turn_kind={tkind}): "
                                f"{ext.error}"
                            )
                        turn_toks = estimate_text_tokens(msg_text)
                        if turn_toks > max_asst_toks:
                            errors.append(
                                f"{m_pref}: train=true assistant turn estimated tokens={turn_toks} "
                                f"> {max_asst_toks}"
                            )

            if trained_assistant_count == 0:
                errors.append(f"{prefix}: must have at least one assistant turn with train=true")

            tok_est = estimate_sft_record_tokens(messages)
            if tok_est["total"] > max_total_toks:
                errors.append(
                    f"{prefix}: total estimated tokens={tok_est['total']} "
                    f"(vision={tok_est['vision']}) > {max_total_toks}"
                )

    if count == 0:
        errors.append(f"{split_name}: JSONL file contains 0 records")
    return count, fams_used, rp_blocks_checked


def _validate_grpo_file(
    jsonl_path: Path,
    *,
    ctx: HeldoutGateContext,
    seen_ids: set[str],
    errors: list[str],
) -> tuple[int, set[str], int]:
    """Validate `grpo_train.jsonl` against §5.1 & §5.3 GRPO contract."""
    count = 0
    fams_used: set[str] = set()
    rp_blocks_checked = 0

    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            prefix = f"grpo_train:{line_no}"
            try:
                rec = _strict_json_loads(stripped)
            except ValueError as exc:
                errors.append(f"{prefix}: invalid JSON: {exc}")
                continue
            if not isinstance(rec, dict):
                errors.append(f"{prefix}: record must be a JSON object")
                continue

            count += 1
            rec_id = rec.get("id")
            if not isinstance(rec_id, str) or not rec_id.strip():
                errors.append(f"{prefix}: missing or empty 'id'")
            else:
                rec_id_lbl = rec_id.strip()
                prefix = f"grpo_train:{rec_id_lbl}"
                if rec_id_lbl in seen_ids:
                    errors.append(f"{prefix}: duplicate record id {rec_id_lbl!r}")
                seen_ids.add(rec_id_lbl)

            extra_keys = set(rec.keys()) - _GRPO_ALLOWED_KEYS
            if extra_keys:
                errors.append(f"{prefix}: unexpected top-level keys {sorted(extra_keys)}")

            if rec.get("schema_version") != 1 or isinstance(rec.get("schema_version"), bool):
                sv = rec.get("schema_version")
                errors.append(f"{prefix}: schema_version must be 1, got {sv!r}")

            cat = rec.get("category")
            if cat not in _GRPO_CATEGORIES:
                errors.append(f"{prefix}: invalid category {cat!r}")

            if rec.get("prompt_pack_version") != "v2":
                ppv = rec.get("prompt_pack_version")
                errors.append(f"{prefix}: prompt_pack_version must be 'v2', got {ppv!r}")

            sha = rec.get("prompt_pack_sha256")
            if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
                errors.append(f"{prefix}: invalid prompt_pack_sha256 {sha!r}")
            elif ctx.expected_prompt_pack_sha256 and sha != ctx.expected_prompt_pack_sha256:
                exp_sha = ctx.expected_prompt_pack_sha256[:12]
                errors.append(
                    f"{prefix}: prompt_pack_sha256 {sha[:12]} != expected v2 {exp_sha}"
                )

            base_dir = rec.get("base_dir")
            if not isinstance(base_dir, str) or not base_dir.strip():
                errors.append(f"{prefix}: base_dir must be a non-empty string")
            elif _BENCH_V2_PATH_RE.search(base_dir):
                errors.append(
                    f"{prefix}: Level-1 leak — base_dir references benchmarks/v2 ({base_dir!r})"
                )

            seed = rec.get("seed", 0)
            if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
                errors.append(f"{prefix}: seed must be a non-negative integer, got {seed!r}")

            starter_stats = rec.get("starter_stats")
            if starter_stats is not None and not isinstance(starter_stats, dict):
                errors.append(f"{prefix}: starter_stats must be a JSON object or null")

            _, fids = _validate_provenance(
                rec.get("provenance"), ctx=ctx, prefix=prefix, errors=errors
            )
            fams_used.update(fids)

            starter_source = rec.get("starter_source")
            if cat in ("param_edit", "struct_edit"):
                if not isinstance(starter_source, str) or not starter_source.strip():
                    errors.append(f"{prefix}: edit GRPO record requires non-empty starter_source")
                else:
                    rp_blocks_checked += 1
                    _check_rp_block_leakage(
                        starter_source, ctx=ctx, prefix=f"{prefix}.starter_source", errors=errors
                    )
            elif cat == "generation" and starter_source is not None:
                errors.append(f"{prefix}: generation GRPO record must set starter_source=null")

            # Prompt messages (MUST be strictly single-turn text-only [system, user] for Stage 2A!)
            prompt_msgs = rec.get("prompt_messages")
            if not isinstance(prompt_msgs, list) or not prompt_msgs:
                errors.append(
                    f"{prefix}: Stage 2A GRPO prompt_messages must be a [system, user] list"
                )
            else:
                if len(prompt_msgs) != 2:
                    errors.append(
                        f"{prefix}: Stage 2A GRPO prompt_messages must have strictly "
                        f"[system, user] (2 turns), got {len(prompt_msgs)}"
                    )
                roles = [m.get("role") if isinstance(m, dict) else None for m in prompt_msgs]
                if roles != ["system", "user"]:
                    errors.append(
                        f"{prefix}: Stage 2A GRPO prompt_messages roles must be "
                        f"['system', 'user'], got {roles!r}"
                    )

                for m_idx, msg in enumerate(prompt_msgs):
                    m_pref = f"{prefix}.prompt_messages[{m_idx}]"
                    if not isinstance(msg, dict):
                        errors.append(f"{m_pref}: message must be a JSON object")
                        continue
                    role = msg.get("role")
                    parts = msg.get("parts")
                    if role == "assistant":
                        errors.append(
                            f"{m_pref}: 'assistant' role forbidden in Stage 2A single-turn GRPO "
                            "prompt_messages"
                        )
                    elif role not in ("system", "user"):
                        errors.append(f"{m_pref}: invalid role {role!r}")
                    if role in ("system", "user") and msg.get("train") is True:
                        errors.append(f"{m_pref}: {role!r} prompt message cannot set train=true")
                    if not isinstance(parts, list) or not parts:
                        errors.append(f"{m_pref}: parts must be non-empty")
                        continue
                    text_chunks: list[str] = []
                    for p_idx, part in enumerate(parts):
                        if not isinstance(part, dict):
                            errors.append(f"{m_pref}.parts[{p_idx}]: part must be a JSON object")
                            continue
                        if part.get("type") == "image":
                            errors.append(
                                f"{m_pref}.parts[{p_idx}]: GRPO prompt_messages must be text-only "
                                "(zero ImagePartSpec for Stage 2A)"
                            )
                        elif part.get("type") == "text":
                            tval = part.get("text")
                            if not isinstance(tval, str) or not tval:
                                errors.append(f"{m_pref}.parts[{p_idx}]: text must be non-empty")
                            else:
                                text_chunks.append(tval)
                        else:
                            errors.append(
                                f"{m_pref}.parts[{p_idx}]: invalid part type {part.get('type')!r}"
                            )

                    joined_text = "\n".join(text_chunks)
                    if role == "system":
                        if ctx.expected_system_prompt and joined_text != ctx.expected_system_prompt:
                            errors.append(
                                f"{m_pref}: system prompt text does not match Prompt Pack v2"
                            )
                            rp_blocks_checked += _scan_message_rp_leakage(
                                joined_text, ctx=ctx, prefix=m_pref, errors=errors
                            )
                    elif role == "user":
                        _check_prompt_leakage(
                            joined_text,
                            is_generation=(cat == "generation"),
                            ctx=ctx,
                            prefix=m_pref,
                            errors=errors,
                        )
                        rp_blocks_checked += _scan_message_rp_leakage(
                            joined_text, ctx=ctx, prefix=m_pref, errors=errors
                        )
                    elif role == "assistant":
                        rp_blocks_checked += _scan_message_rp_leakage(
                            joined_text,
                            ctx=ctx,
                            prefix=m_pref,
                            errors=errors,
                            check_whole_sha_if_no_blocks=True,
                        )

                ptoks = estimate_grpo_prompt_tokens(prompt_msgs)
                if ptoks["total"] > MAX_GRPO_PROMPT_TOKENS:
                    errors.append(
                        f"{prefix}: GRPO prompt estimated tokens={ptoks['total']} "
                        f"> {MAX_GRPO_PROMPT_TOKENS}"
                    )

            # Assertions: valid schema, >=1 role="target", ZERO silhouette_* assertions!
            raw_assertions = rec.get("assertions")
            if not isinstance(raw_assertions, list) or not raw_assertions:
                errors.append(f"{prefix}: assertions must be a non-empty list")
            else:
                try:
                    parsed_assertions = _ASSERTIONS_ADAPTER.validate_python(raw_assertions)
                except ValidationError as exc:
                    errors.append(f"{prefix}: invalid assertions schema: {exc}")
                else:
                    has_target = False
                    for a_idx, assertion in enumerate(parsed_assertions):
                        if isinstance(
                            assertion,
                            (SilhouetteWidthRatioAssertion, SilhouetteBandRatioAssertion),
                        ) or assertion.kind.startswith("silhouette_"):
                            errors.append(
                                f"{prefix}: assertions[{a_idx}] uses viewer-only "
                                f"{assertion.kind!r}, forbidden in CLI-only GRPO (§5.1)"
                            )
                        if assertion.role == "target":
                            has_target = True
                    if not has_target:
                        errors.append(
                            f"{prefix}: assertions must contain at least one role='target'"
                        )

    if count == 0:
        errors.append("grpo_train: JSONL file contains 0 records")
    return count, fams_used, rp_blocks_checked


def validate_synth_dataset(
    dataset_dir: str | Path,
    *,
    repo_root: Path | None = None,
    expect_thinking: bool | None = None,
) -> DatasetValidationReport:
    """Run the strict BP.5/BP.6 two-level leakage and integrity gate on `dataset_dir`."""
    t0 = time.monotonic()
    ds_root = Path(dataset_dir).resolve()
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()

    errors: list[str] = []
    warnings: list[str] = []

    if not ds_root.is_dir():
        return DatasetValidationReport(
            dataset_dir=str(ds_root),
            repo_root=str(root),
            ok=False,
            errors=(f"dataset directory does not exist: {ds_root}",),
            elapsed_s=time.monotonic() - t0,
        )

    manifest_thinking: bool | None = None
    manifest_path = ds_root / "build_manifest.json"
    if manifest_path.is_file():
        try:
            manifest_data = _strict_json_loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"build_manifest.json unreadable or invalid JSON: {exc}")
        else:
            if not isinstance(manifest_data, dict):
                errors.append("build_manifest.json must be a JSON object")
            elif "thinking_mode" in manifest_data:
                raw_tm = manifest_data["thinking_mode"]
                if isinstance(raw_tm, bool):
                    manifest_thinking = raw_tm
                else:
                    errors.append(
                        f"build_manifest.json thinking_mode must be boolean, got {raw_tm!r}"
                    )
            else:
                manifest_thinking = False

    if (
        expect_thinking is not None
        and manifest_thinking is not None
        and expect_thinking != manifest_thinking
    ):
        errors.append(
            f"thinking_mode mismatch: build_manifest.json has thinking_mode={manifest_thinking}, "
            f"but validator expected expect_thinking={expect_thinking}"
        )
    thinking_mode = (
        expect_thinking
        if expect_thinking is not None
        else (manifest_thinking if manifest_thinking is not None else False)
    )

    ctx = load_heldout_gate_context(root)
    errors.extend(ctx.load_errors)

    train_path = ds_root / "train.jsonl"
    dev_path = ds_root / "sft_dev.jsonl"
    grpo_path = ds_root / "grpo_train.jsonl"

    seen_ids: set[str] = set()
    corpus_train_gen_counts: Counter[str] = Counter()
    train_count = 0
    dev_count = 0
    grpo_count = 0
    total_rp_blocks = 0

    train_fams: set[str] = set()
    dev_fams: set[str] = set()
    grpo_fams: set[str] = set()

    if not train_path.is_file():
        errors.append(f"missing required SFT training file: {train_path}")
    else:
        train_count, train_fams, blocks = _validate_sft_file(
            train_path,
            split_name="train",
            dataset_root=ds_root,
            ctx=ctx,
            seen_ids=seen_ids,
            corpus_train_gen_counts=corpus_train_gen_counts,
            errors=errors,
            thinking_mode=thinking_mode,
        )
        total_rp_blocks += blocks

    if dev_path.is_file():
        dev_count, dev_fams, blocks = _validate_sft_file(
            dev_path,
            split_name="sft_dev",
            dataset_root=ds_root,
            ctx=ctx,
            seen_ids=seen_ids,
            corpus_train_gen_counts=corpus_train_gen_counts,
            errors=errors,
            thinking_mode=thinking_mode,
        )
        total_rp_blocks += blocks
    else:
        warnings.append(f"sft_dev.jsonl not present in {ds_root}")

    if grpo_path.is_file():
        grpo_count, grpo_fams, blocks = _validate_grpo_file(
            grpo_path,
            ctx=ctx,
            seen_ids=seen_ids,
            errors=errors,
        )
        total_rp_blocks += blocks
    else:
        warnings.append(f"grpo_train.jsonl not present in {ds_root}")

    # Internal sft_dev split hygiene: ZERO topology overlap with train.jsonl or grpo_train.jsonl
    overlap_sft = sorted(train_fams & dev_fams)
    if overlap_sft:
        errors.append(
            f"sft_dev topology leakage — family IDs overlap between train.jsonl and sft_dev.jsonl: "
            f"{overlap_sft}"
        )
    overlap_grpo = sorted(grpo_fams & dev_fams)
    if overlap_grpo:
        errors.append(
            "sft_dev topology leakage — family IDs overlap between grpo_train.jsonl "
            f"and sft_dev.jsonl: {overlap_grpo}"
        )

    # Anti-memorization cap: <= 12 generation records per corpus_train family
    for fid, cnt in sorted(corpus_train_gen_counts.items()):
        if cnt > CORPUS_TRAIN_GEN_CAP:
            errors.append(
                f"anti-memorization cap exceeded: corpus_train family {fid!r} has {cnt} generation "
                f"records (> {CORPUS_TRAIN_GEN_CAP})"
            )

    return DatasetValidationReport(
        dataset_dir=str(ds_root),
        repo_root=str(root),
        ok=len(errors) == 0,
        train_count=train_count,
        sft_dev_count=dev_count,
        grpo_count=grpo_count,
        rp_blocks_checked=total_rp_blocks,
        heldout_refs_count=ctx.similarity_index.reference_count,
        errors=tuple(errors),
        warnings=tuple(warnings),
        corpus_train_gen_counts=dict(corpus_train_gen_counts),
        elapsed_s=time.monotonic() - t0,
        thinking_mode=thinking_mode,
    )


__all__ = [
    "DatasetValidationReport",
    "HeldoutGateContext",
    "load_heldout_gate_context",
    "validate_synth_dataset",
]
