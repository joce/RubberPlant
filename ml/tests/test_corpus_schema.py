"""Unit tests for `rubberplant_ai.corpus.schema`."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from rubberplant_ai.bridge import find_repo_root
from rubberplant_ai.corpus import (
    CATEGORIES,
    CorpusManifest,
    FamilyEntry,
    SplitLock,
    TunableParamSpec,
    load_manifest,
    load_split_lock,
    split_lock_filename,
)


def _sample_params(count: int = 5) -> dict[str, dict[str, object]]:
    return {
        f"p_{i}": {
            "min": 0.5,
            "max": 2.0,
            "default": 1.0,
            "scale": "linear",
            "description": f"Param {i}",
        }
        for i in range(count)
    }


def _sample_family(
    family_id: str = "conifer_test_spruce",
    category: str = "conifers",
    split: str = "train",
    *,
    param_count: int = 5,
) -> dict[str, object]:
    return {
        "family_id": family_id,
        "category": category,
        "split": split,
        "path": f"archetypes/{family_id}.rp",
        "description": "Test conifer archetype.",
        "tags": ["conifer", "3d"],
        "default_seed": 0,
        "stochastic": False,
        "features": ["fn", "tropism"],
        "tunable_params": _sample_params(param_count),
    }


def test_tunable_param_spec_validation_and_unit_mapping() -> None:
    lin = TunableParamSpec(min=-2.0, max=4.0, default=1.0, scale="linear", description="Linear")
    assert lin.from_unit(0.0) == -2.0
    assert lin.from_unit(1.0) == 4.0
    assert lin.from_unit(0.5) == pytest.approx(1.0)
    assert lin.to_unit(1.0) == pytest.approx(0.5)
    # 1-ULP clamp protection
    assert lin.from_unit(-0.5) == -2.0
    assert lin.from_unit(1.5) == 4.0

    logp = TunableParamSpec(min=0.1, max=10.0, default=1.0, scale="log", description="Log")
    assert logp.from_unit(0.0) == pytest.approx(0.1)
    assert logp.from_unit(0.5) == pytest.approx(1.0)
    assert logp.from_unit(1.0) == pytest.approx(10.0)
    assert logp.to_unit(1.0) == pytest.approx(0.5)

    # Overflow-safe extreme bounds (Codex P2 fix)
    huge_lin = TunableParamSpec(
        min=-1e308, max=1e308, default=0.0, scale="linear", description="Huge linear"
    )
    assert huge_lin.from_unit(0.0) == -1e308
    assert huge_lin.from_unit(1.0) == 1e308
    assert huge_lin.from_unit(0.5) == 0.0
    assert huge_lin.to_unit(0.0) == pytest.approx(0.5)
    assert huge_lin.to_unit(-1e308) == 0.0
    assert huge_lin.to_unit(1e308) == 1.0

    huge_log = TunableParamSpec(
        min=1e-300, max=1e300, default=1.0, scale="log", description="Huge log"
    )
    assert huge_log.from_unit(0.0) == 1e-300
    assert huge_log.from_unit(1.0) == 1e300
    assert huge_log.from_unit(0.5) == pytest.approx(1.0)
    assert huge_log.to_unit(1.0) == pytest.approx(0.5)
    assert huge_log.to_unit(1e-300) == 0.0
    assert huge_log.to_unit(1e300) == 1.0

    # Extreme IEEE-754 bounds (`subnormal` / `DBL_MAX`) never raise OverflowError
    dbl_lin = TunableParamSpec(
        min=-sys.float_info.max,
        max=sys.float_info.max,
        default=0.0,
        scale="linear",
        description="Full float64 linear",
    )
    for u in (0.0, 1e-16, 0.5, 1.0 - 1e-16, 1.0):
        v = dbl_lin.from_unit(u)
        assert dbl_lin.min <= v <= dbl_lin.max
        assert 0.0 <= dbl_lin.to_unit(v) <= 1.0
    assert dbl_lin.from_unit(0.5) == 0.0

    sub_log = TunableParamSpec(
        min=math.nextafter(0.0, 1.0),
        max=sys.float_info.max,
        default=1.0,
        scale="log",
        description="Full float64 positive log",
    )
    for u in (0.0, 1e-16, 0.5, 1.0 - 1e-16, 1.0):
        v = sub_log.from_unit(u)
        assert sub_log.min <= v <= sub_log.max
        assert 0.0 <= sub_log.to_unit(v) <= 1.0

    # Reject min >= max, default out of range, log min <= 0, bool, non-finite
    with pytest.raises(ValidationError):
        TunableParamSpec(min=2.0, max=2.0, default=2.0, description="Equal")
    with pytest.raises(ValidationError):
        TunableParamSpec(min=1.0, max=2.0, default=2.5, description="OOB")
    with pytest.raises(ValidationError):
        TunableParamSpec(min=0.0, max=2.0, default=1.0, scale="log", description="Zero log min")
    with pytest.raises(ValidationError):
        TunableParamSpec(min=False, max=2.0, default=1.0, description="Bool")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TunableParamSpec(min=0.0, max=float("inf"), default=1.0, description="Inf")


def test_family_entry_constraints() -> None:
    entry = FamilyEntry.model_validate(_sample_family())
    assert entry.path == "archetypes/conifer_test_spruce.rp"

    # Param count boundaries: <5 or >10 rejected
    with pytest.raises(ValidationError):
        FamilyEntry.model_validate(_sample_family(param_count=4))
    with pytest.raises(ValidationError):
        FamilyEntry.model_validate(_sample_family(param_count=11))

    # Reserved `.rp` identifier rejected
    bad_reserved = _sample_family()
    params = dict(bad_reserved["tunable_params"])  # type: ignore[arg-type]
    del params["p_0"]
    params["angle"] = {
        "min": 10.0,
        "max": 45.0,
        "default": 25.0,
        "scale": "linear",
        "description": "Reserved setting name",
    }
    bad_reserved["tunable_params"] = params
    with pytest.raises(ValidationError):
        FamilyEntry.model_validate(bad_reserved)

    # Canonical path mismatch rejected
    bad_path = _sample_family()
    bad_path["path"] = "archetypes/wrong_name.rp"
    with pytest.raises(ValidationError):
        FamilyEntry.model_validate(bad_path)

    # Bool seed and non-bool stochastic coercion rejected
    bad_seed = _sample_family()
    bad_seed["default_seed"] = True
    with pytest.raises(ValidationError):
        FamilyEntry.model_validate(bad_seed)

    bad_stoch = _sample_family()
    bad_stoch["stochastic"] = "false"
    with pytest.raises(ValidationError):
        FamilyEntry.model_validate(bad_stoch)

    # Missing split_version and duplicate family_id rejected
    with pytest.raises(ValidationError):
        CorpusManifest.model_validate({"families": [_sample_family()]})
    with pytest.raises(ValidationError):
        CorpusManifest.model_validate(
            {"split_version": 1, "families": [_sample_family(), _sample_family()]}
        )


def test_manifest_stratification_full_and_fragment(tmp_path: Path) -> None:
    assert len(CATEGORIES) == 11
    all_families: list[dict[str, object]] = []
    for cat in CATEGORIES:
        for i in range(4):
            all_families.append(_sample_family(f"{cat}_tr_{i}", category=cat, split="train"))
        all_families.append(_sample_family(f"{cat}_va", category=cat, split="val"))
        all_families.append(_sample_family(f"{cat}_te", category=cat, split="test"))

    manifest = CorpusManifest.model_validate({"split_version": 1, "families": all_families})
    assert manifest.check_stratification(fragment=False) == []

    # Fragment with 1 complete category passes fragment=True, fails fragment=False
    frag_entries = [f for f in all_families if f["category"] == "conifers"]
    frag = CorpusManifest.model_validate({"split_version": 1, "families": frag_entries})
    assert frag.check_stratification(fragment=True) == []
    assert frag.check_stratification(fragment=False)

    # Partial fragment check
    partial = CorpusManifest.model_validate({"split_version": 1, "families": frag_entries[:2]})
    assert partial.check_stratification(fragment=True, allow_partial=True) == []
    assert partial.check_stratification(fragment=True, allow_partial=False)

    # Non-finite JSON constants (NaN, Infinity) rejected by load_manifest
    bad_json = tmp_path / "bad.json"
    bad_json.write_text(
        json.dumps({"split_version": 1, "families": frag_entries}).replace("1.0", "NaN"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-finite"):
        load_manifest(bad_json)

    inf_json = tmp_path / "inf.json"
    inf_json.write_text(
        json.dumps({"split_version": 1, "families": frag_entries}).replace("1.0", "Infinity"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-finite"):
        load_manifest(inf_json)


def _full_synthetic_manifest(split_version: int = 1) -> CorpusManifest:
    families: list[dict[str, object]] = []
    for cat in CATEGORIES:
        for i in range(4):
            families.append(_sample_family(f"{cat}_tr_{i}", category=cat, split="train"))
        families.append(_sample_family(f"{cat}_va", category=cat, split="val"))
        families.append(_sample_family(f"{cat}_te", category=cat, split="test"))
    return CorpusManifest.model_validate({"split_version": split_version, "families": families})


def test_committed_split_lock_matches_corpus_manifest() -> None:
    repo_root = find_repo_root()
    manifest_path = repo_root / "corpus" / "manifest.json"
    lock_v1_path = repo_root / "corpus" / split_lock_filename(1)
    lock_path = repo_root / "corpus" / split_lock_filename(2)
    assert manifest_path.is_file()
    assert lock_v1_path.is_file()
    assert lock_path.is_file()
    assert b"\r" not in lock_path.read_bytes()

    manifest = load_manifest(manifest_path)
    lock = load_split_lock(lock_path)
    lock_v1 = load_split_lock(lock_v1_path)
    assert manifest.split_version == 2
    assert lock.split_version == 2
    assert len(lock.splits) == 67
    assert sum(1 for s in lock.splits.values() if s == "train") == 45
    assert sum(1 for s in lock.splits.values() if s == "val") == 11
    assert sum(1 for s in lock.splits.values() if s == "test") == 11
    assert manifest.check_split_lock(lock) == []
    assert lock.to_json_text() == lock_path.read_text(encoding="utf-8")
    # Every val/test assignment from splits.v1.lock.json must stay immutable in v2.
    for fid, old_split in lock_v1.splits.items():
        if old_split in ("val", "test"):
            assert lock.splits.get(fid) == old_split


def test_split_lock_immutability_and_train_only_additions(tmp_path: Path) -> None:
    base = _full_synthetic_manifest(split_version=1)
    lock = SplitLock.from_manifest(base)

    # 1. Swapping a train and test family in the same category keeps 4/1/1 stratification
    #    intact, yet MUST fail split lock immutability.
    swapped_families = [fam.model_copy() for fam in base.families]
    for idx, fam in enumerate(swapped_families):
        if fam.family_id == "conifers_tr_0":
            swapped_families[idx] = fam.model_copy(update={"split": "test"})
        elif fam.family_id == "conifers_te":
            swapped_families[idx] = fam.model_copy(update={"split": "train"})
    swapped = CorpusManifest(split_version=1, families=swapped_families)
    assert swapped.check_stratification(fragment=False) == []
    swap_errs = swapped.check_split_lock(lock)
    assert len(swap_errs) == 2
    assert any("conifers_tr_0" in e and "immutability" in e for e in swap_errs)
    assert any("conifers_te" in e and "immutability" in e for e in swap_errs)

    # 2. Swapping val <-> train fails
    val_swapped = CorpusManifest(
        split_version=1,
        families=[
            fam.model_copy(update={"split": "val"})
            if fam.family_id == "conifers_tr_0"
            else (
                fam.model_copy(update={"split": "train"})
                if fam.family_id == "conifers_va"
                else fam
            )
            for fam in base.families
        ],
    )
    assert len(val_swapped.check_split_lock(lock)) == 2

    # 3. Removing/renaming a locked family fails
    missing_fam = CorpusManifest(
        split_version=1,
        families=[fam for fam in base.families if fam.family_id != "conifers_va"],
    )
    assert any("missing from manifest" in e for e in missing_fam.check_split_lock(lock))

    # 4. Adding a hypothetical new train family passes stratification & split lock
    added_train = CorpusManifest(
        split_version=1,
        families=[
            *base.families,
            FamilyEntry.model_validate(_sample_family("conifers_tr_extra", "conifers", "train")),
        ],
    )
    assert added_train.check_stratification(fragment=False) == []
    assert added_train.check_split_lock(lock) == []

    # 5. Adding a new val or test family under split_version=1 fails
    for bad_split in ("val", "test"):
        added_bad = CorpusManifest(
            split_version=1,
            families=[
                *base.families,
                FamilyEntry.model_validate(
                    _sample_family(f"conifers_{bad_split}_extra", "conifers", bad_split)
                ),
            ],
        )
        assert added_bad.check_stratification(fragment=False)
        assert any("only 'train' additions" in e for e in added_bad.check_split_lock(lock))

    # 6. Tamper cases: version mismatch, duplicate JSON keys, invalid split_version
    bumped_manifest = CorpusManifest(split_version=2, families=base.families)
    assert any("does not match lockfile" in e for e in bumped_manifest.check_split_lock(lock))
    lock_v2 = SplitLock.from_manifest(bumped_manifest)
    assert bumped_manifest.check_split_lock(lock_v2) == []

    bad_name_lock = tmp_path / "splits.v1.lock.json"
    bad_name_lock.write_text(lock_v2.to_json_text(), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="declares split_version=2"):
        load_split_lock(bad_name_lock)

    dup_lock = tmp_path / "splits.v1.lock.json"
    dup_lock.write_text(
        '{"split_version": 1, "splits": {"conifers_tr_0": "train", "conifers_tr_0": "test"}}\n',
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_split_lock(dup_lock)

    for bad_ver in (0, -1, True, False, "1"):
        with pytest.raises(ValidationError):
            CorpusManifest.model_validate({"split_version": bad_ver, "families": []})
        with pytest.raises(ValidationError):
            SplitLock.model_validate({"split_version": bad_ver, "splits": {"fam_a": "train"}})
