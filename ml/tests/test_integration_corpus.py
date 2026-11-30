"""Live engine integration tests for `corpus-validate` and `corpus/manifest.json`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rubberplant_ai.bridge import find_repo_root
from rubberplant_ai.corpus import validate_corpus

pytestmark = pytest.mark.integration


def _base_family_meta(
    family_id: str,
    *,
    stochastic: bool = False,
    param_overrides: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    params: dict[str, dict[str, object]] = {
        "trunk_len": {
            "min": 0.6,
            "max": 1.6,
            "default": 1.0,
            "scale": "linear",
            "description": "Main stem step",
        },
        "branch_len": {
            "min": 0.4,
            "max": 1.2,
            "default": 0.8,
            "scale": "linear",
            "description": "Branch step",
        },
        "branch_ang": {
            "min": 20.0,
            "max": 60.0,
            "default": 35.0,
            "scale": "linear",
            "description": "Branching angle",
        },
        "stem_w": {
            "min": 0.05,
            "max": 0.25,
            "default": 0.12,
            "scale": "linear",
            "description": "Stem width",
        },
        "droop": {
            "min": 0.01,
            "max": 0.20,
            "default": 0.05,
            "scale": "linear",
            "description": "Tropism elasticity",
        },
    }
    if param_overrides:
        params.update(param_overrides)
    return {
        "family_id": family_id,
        "category": "conifers",
        "split": "train",
        "path": f"archetypes/{family_id}.rp",
        "description": "Integration test plant.",
        "tags": ["conifer", "test"],
        "default_seed": 0,
        "stochastic": stochastic,
        "features": ["tropism"],
        "tunable_params": params,
    }


def _write_temp_fragment(
    tmp_path: Path,
    family_id: str,
    rp_source: str,
    *,
    stochastic: bool = False,
    param_overrides: dict[str, dict[str, object]] | None = None,
    newline: str = "\n",
) -> Path:
    arch = tmp_path / "archetypes"
    arch.mkdir(parents=True, exist_ok=True)
    rp_path = arch / f"{family_id}.rp"
    with rp_path.open("w", encoding="utf-8", newline=newline) as f:
        f.write(rp_source)
    frag_path = tmp_path / "frag.json"
    frag_path.write_text(
        json.dumps(
            {
                "split_version": 1,
                "families": [
                    _base_family_meta(
                        family_id,
                        stochastic=stochastic,
                        param_overrides=param_overrides,
                    )
                ],
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    return frag_path


_VALID_PLANT = """let trunk_len = 1.0;
let branch_len = 0.8;
let branch_ang = 35.0;
let stem_w = 0.12;
let droop = 0.05;

settings {
  derivations = 6;
  tropism = (0, -1, 0);
  elasticity = droop;
}

axiom: !(stem_w) A(5);

A(k) :
  when k > 0 ->
    !(stem_w * (0.6 + 0.1 * k)) F(trunk_len)
    [ +(branch_ang) /(60 * k) B(k - 1) ]
    [ -(branch_ang) /(60 * k + 180) B(k - 1) ]
    /(137.5) A(k - 1)
  else -> F(trunk_len * 0.5);

B(k) :
  when k > 0 ->
    !(stem_w * 0.6) F(branch_len)
    [ +(branch_ang * 0.8) F(branch_len * 0.6) ]
    [ -(branch_ang * 0.8) F(branch_len * 0.6) ]
    B(k - 1)
  else -> F(branch_len * 0.4);
"""


def test_live_corpus_validate_detects_failures_and_passes_valid(tmp_path: Path) -> None:
    repo_root = find_repo_root()

    # 1. Valid fragment passes
    good_frag = _write_temp_fragment(tmp_path / "good", "test_good_plant", _VALID_PLANT)
    good_report = validate_corpus(
        good_frag,
        corpus_dir=tmp_path / "good",
        fragment=True,
        allow_partial=True,
        latin_samples=2,
        max_workers=1,
        repo_root=repo_root,
    )
    assert good_report.ok, good_report.to_dict()
    assert good_report.families[0].probes_run == 5
    assert good_report.families[0].probes_passed == 5

    # 2. Dead rule rejected
    dead_rule_rp = _VALID_PLANT + "\nDeadRule(x) -> F(x);\n"
    dead_frag = _write_temp_fragment(tmp_path / "dead", "test_dead_plant", dead_rule_rp)
    dead_report = validate_corpus(
        dead_frag,
        corpus_dir=tmp_path / "dead",
        fragment=True,
        allow_partial=True,
        latin_samples=1,
        max_workers=1,
        repo_root=repo_root,
    )
    assert not dead_report.ok
    assert any("dead production rule" in e for e in dead_report.families[0].errors)

    # 3. < 50 primitives rejected
    tiny_rp = _VALID_PLANT.replace("derivations = 6;", "derivations = 1;")
    tiny_frag = _write_temp_fragment(tmp_path / "tiny", "test_tiny_plant", tiny_rp)
    tiny_report = validate_corpus(
        tiny_frag,
        corpus_dir=tmp_path / "tiny",
        fragment=True,
        allow_partial=True,
        latin_samples=1,
        max_workers=1,
        repo_root=repo_root,
    )
    assert not tiny_report.ok
    assert any("outside [50, 80000]" in e for e in tiny_report.families[0].errors)

    # 4. Probe RP0209 domain error at box corner caught
    domain_rp = _VALID_PLANT.replace(
        "F(trunk_len * 0.5)",
        "F(trunk_len * smoothstep(droop, 0.15, 0.1))",
    )
    domain_frag = _write_temp_fragment(tmp_path / "dom", "test_dom_plant", domain_rp)
    dom_report = validate_corpus(
        domain_frag,
        corpus_dir=tmp_path / "dom",
        fragment=True,
        allow_partial=True,
        latin_samples=1,
        max_workers=1,
        repo_root=repo_root,
    )
    assert not dom_report.ok
    assert any(
        "probe `all_max` failed" in e and "RP0209" in e
        for e in dom_report.families[0].errors
    )

    # 5. CRLF + @range + forbidden include (.s surface) + stochastic mismatch all caught
    bad_meta_rp = (
        "(* @range 0..1 *)\n"
        'include L = "../../examples/surfaces/leaf.s";\n'
        + _VALID_PLANT
    )
    bad_frag = _write_temp_fragment(
        tmp_path / "bad",
        "test_bad_plant",
        bad_meta_rp,
        stochastic=True,
        newline="\r\n",
    )
    bad_report = validate_corpus(
        bad_frag,
        corpus_dir=tmp_path / "bad",
        fragment=True,
        allow_partial=True,
        latin_samples=0,
        max_workers=1,
        repo_root=repo_root,
    )
    assert not bad_report.ok
    errs = "\n".join(bad_report.families[0].errors)
    assert "CRLF" in errs
    assert "@range" in errs
    assert "forbidden in corpus archetypes" in errs
    assert "stochastic" in errs


def test_live_full_corpus_manifest_validates() -> None:
    repo_root = find_repo_root()
    manifest_path = repo_root / "corpus" / "manifest.json"
    assert manifest_path.is_file(), f"missing {manifest_path}"
    report = validate_corpus(manifest_path, repo_root=repo_root)
    assert report.ok, report.to_dict()
    assert len(report.families) == 66
