"""Merge per-category manifest fragments into the locked `corpus/manifest.json`."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from .schema import CATEGORIES, SPLITS, CorpusManifest, FamilyEntry, load_manifest

_CATEGORY_ORDER = {cat: idx for idx, cat in enumerate(CATEGORIES)}
_SPLIT_ORDER = {split: idx for idx, split in enumerate(SPLITS)}


def merge_fragments(fragment_paths: Sequence[Path], output_path: Path) -> CorpusManifest:
    """Combine category manifest fragments into one canonical, stratified `CorpusManifest`."""
    if not fragment_paths:
        raise ValueError("at least one fragment manifest path is required")

    all_families: list[FamilyEntry] = []
    seen_ids: dict[str, Path] = {}
    split_versions: set[int] = set()

    for raw_path in fragment_paths:
        frag_path = Path(raw_path).resolve()
        frag = load_manifest(frag_path)
        split_versions.add(frag.split_version)
        for fam in frag.families:
            if fam.family_id in seen_ids:
                raise ValueError(
                    f"duplicate family_id {fam.family_id!r} in {frag_path} "
                    f"(already defined in {seen_ids[fam.family_id]})"
                )
            seen_ids[fam.family_id] = frag_path
            all_families.append(fam)

    if len(split_versions) != 1:
        raise ValueError(
            f"inconsistent split_version across fragments: {sorted(split_versions)}"
        )

    all_families.sort(
        key=lambda f: (_CATEGORY_ORDER[f.category], _SPLIT_ORDER[f.split], f.family_id)
    )
    merged = CorpusManifest(split_version=next(iter(split_versions)), families=all_families)
    strat_errors = merged.check_stratification(fragment=False)
    if strat_errors:
        raise ValueError(
            "merged manifest failed 66-family (44/11/11) stratification:\n- "
            + "\n- ".join(strat_errors)
        )

    out_resolved = Path(output_path).resolve()
    out_resolved.parent.mkdir(parents=True, exist_ok=True)
    payload = merged.model_dump(mode="json")
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    out_resolved.write_text(text, encoding="utf-8", newline="\n")
    return merged


__all__ = ["merge_fragments"]
