"""Generation memorization audit, seen/unseen split accounting, and banned-token matching."""

from __future__ import annotations

import difflib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ..corpus.let_params import RpSyntaxScanError
from ..corpus.schema import load_manifest
from ..corpus.similarity import find_banned_token_hits, normalize_rules_tokens
from ..corpus.synth_corpus import load_synth_manifest
from .schema import compute_text_sha256

MEMORIZATION_SIMILARITY_THRESHOLD = 0.72

# The 12 tasks.json generation tasks whose botanical subject overlaps a locked `corpus/` train
# family (BP.5 §2.3). Keeping tasks.json frozen while reporting this 12/3 split + memorization
# audit preserves apples-to-apples comparability with BP.4 baselines.
SEEN_SUBJECT_V2_GEN_IDS: frozenset[str] = frozenset(
    {
        "gen_flattop_acacia",
        "gen_sword_fern_gc",
        "gen_cascade_bonsai",
        "gen_fan_palm_crown",
        "gen_bamboo_grove",
        "gen_saguaro_cactus",
        "gen_tulip_bouquet",
        "gen_taproot_system",
        "gen_clipped_dome_topiary",
        "gen_orchid_raceme",
        "gen_windswept_coastal_pine",
        "gen_stochastic_winter_birch",
    }
)

# The 3 tasks.json generation tasks whose botanical subject is absent from `corpus/` train:
# azalea (test split), baobab (val split), and grapevine trellis (not in corpus/ train).
UNSEEN_SUBJECT_V2_GEN_IDS: frozenset[str] = frozenset(
    {
        "gen_flowering_azalea_bush",
        "gen_baobab_tree",
        "gen_fruiting_vine_trellis",
    }
)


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


def _load_train_references(
    repo_root: Path,
) -> list[tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]]]:
    """Load all `corpus/` train families and landed `synth_corpus/` species for similarity audit."""
    refs: list[tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]]] = []

    corpus_manifest_path = repo_root / "corpus" / "manifest.json"
    if corpus_manifest_path.is_file():
        manifest = load_manifest(corpus_manifest_path)
        for fam in manifest.families:
            if fam.split != "train":
                continue
            rp_path = (repo_root / "corpus" / fam.path).resolve()
            if not rp_path.is_file():
                continue
            src = rp_path.read_text(encoding="utf-8")
            toks = normalize_rules_tokens(src)
            refs.append(
                (
                    f"corpus_train:{fam.family_id}",
                    compute_text_sha256(src),
                    toks,
                    _trigram_set(toks),
                )
            )

    synth_root = (repo_root / "synth_corpus").resolve()
    synth_manifest_path = synth_root / "manifest.json"
    if synth_manifest_path.is_file():
        if synth_manifest_path.is_symlink():
            raise ValueError(f"synth_corpus manifest must not be a symlink: {synth_manifest_path}")
        arch_dir = synth_root / "archetypes"
        if arch_dir.is_symlink():
            raise ValueError(f"synth_corpus archetypes dir must not be a symlink: {arch_dir}")
        synth_manifest = load_synth_manifest(synth_manifest_path)
        for entry in synth_manifest.species:
            raw_rp = synth_root / entry.path
            if raw_rp.is_symlink():
                raise ValueError(f"synth_corpus archetype must not be a symlink: {raw_rp}")
            rp_path = raw_rp.resolve()
            if not rp_path.is_relative_to(synth_root):
                raise ValueError(f"synth_corpus archetype path escaped synth_corpus/: {entry.path}")
            if not rp_path.is_file():
                continue
            src = rp_path.read_text(encoding="utf-8")
            toks = normalize_rules_tokens(src)
            refs.append(
                (
                    f"synth_corpus:{entry.species_id}",
                    compute_text_sha256(src),
                    toks,
                    _trigram_set(toks),
                )
            )

    return refs


def audit_generation_memorization(
    results: Sequence[Any],
    repo_root: Path,
    *,
    threshold: float = MEMORIZATION_SIMILARITY_THRESHOLD,
) -> dict[str, Any]:
    """Compare generated `.rp` programs against all `corpus/` train & `synth_corpus/` sources."""
    refs = _load_train_references(repo_root)
    per_task: dict[str, dict[str, Any]] = {}
    flagged_tasks: list[str] = []
    global_max = 0.0
    checked = 0

    for res in results:
        if getattr(res, "category", None) != "generation":
            continue
        final_rp = getattr(res, "final_rp", None)
        if not isinstance(final_rp, str) or not final_rp.strip():
            continue

        checked += 1
        cand_sha = compute_text_sha256(final_rp)
        scan_error: str | None = None
        cand_toks: tuple[str, ...] = ()
        cand_grams: set[tuple[str, str, str]] = set()
        try:
            cand_toks = normalize_rules_tokens(final_rp)
            cand_grams = _trigram_set(cand_toks)
        except RpSyntaxScanError as exc:
            scan_error = str(exc)

        best_score = -1.0
        best_jac = 0.0
        best_seq = 0.0
        best_label: str | None = None
        exact_match = False

        for label, ref_sha, ref_toks, ref_grams in refs:
            if cand_sha == ref_sha:
                exact_match = True
                best_score = 1.0
                best_jac = 1.0
                best_seq = 1.0
                best_label = label
                break

            if scan_error is not None:
                continue

            jac = _jaccard(cand_grams, ref_grams)
            sm = difflib.SequenceMatcher(None, cand_toks, ref_toks, autojunk=False)
            q_ratio = sm.quick_ratio()
            if (
                jac <= best_score
                and q_ratio <= best_score
                and jac < threshold
                and q_ratio < threshold
            ):
                continue
            seq = sm.ratio()
            score = max(jac, seq)
            if score > best_score:
                best_score = score
                best_jac = jac
                best_seq = seq
                best_label = label

        eff_score = 0.0 if best_score < 0.0 else best_score
        flagged = exact_match or eff_score >= threshold
        if eff_score > global_max:
            global_max = eff_score
        task_id = str(res.task_id)
        if flagged:
            flagged_tasks.append(task_id)

        entry_info: dict[str, Any] = {
            "closest_train_id": best_label,
            "max_similarity": round(eff_score, 4),
            "jaccard_3gram": round(best_jac, 4),
            "sequence_ratio": round(best_seq, 4),
            "exact_sha256_match": exact_match,
            "flagged": flagged,
        }
        if scan_error is not None:
            entry_info["scan_error"] = scan_error
        per_task[task_id] = entry_info

    return {
        "threshold": threshold,
        "train_reference_count": len(refs),
        "checked_count": checked,
        "flagged_count": len(flagged_tasks),
        "max_similarity": round(global_max, 4),
        "flagged_tasks": flagged_tasks,
        "per_task": per_task,
    }


def summarize_generation_subject_split(
    results: Sequence[Any],
    aggregate_fn: Callable[[Sequence[Any]], dict[str, Any]],
) -> dict[str, Any] | None:
    """Split `tasks.json` generation metrics into `seen_subject` (12) vs `unseen_subject` (3)."""
    gen_items = [r for r in results if getattr(r, "category", None) == "generation"]
    seen = [r for r in gen_items if str(r.task_id) in SEEN_SUBJECT_V2_GEN_IDS]
    unseen = [r for r in gen_items if str(r.task_id) in UNSEEN_SUBJECT_V2_GEN_IDS]
    if not seen and not unseen:
        return None
    return {
        "seen_subject": aggregate_fn(seen),
        "unseen_subject": aggregate_fn(unseen),
    }


__all__ = [
    "MEMORIZATION_SIMILARITY_THRESHOLD",
    "SEEN_SUBJECT_V2_GEN_IDS",
    "UNSEEN_SUBJECT_V2_GEN_IDS",
    "audit_generation_memorization",
    "find_banned_token_hits",
    "summarize_generation_subject_split",
]
