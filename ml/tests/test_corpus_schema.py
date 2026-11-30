"""Unit tests for `rubberplant_ai.corpus.schema`."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from rubberplant_ai.corpus import (
    CATEGORIES,
    CorpusManifest,
    FamilyEntry,
    TunableParamSpec,
    load_manifest,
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
