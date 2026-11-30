"""Unit tests for box probes, fragment merging, similarity checks, and offline validator paths."""

from __future__ import annotations

import json
from pathlib import Path

from rubberplant_ai.cli import main as cli_main
from rubberplant_ai.corpus import (
    CATEGORIES,
    CorpusManifest,
    FamilyEntry,
    check_grammar_similarity,
    generate_box_probes,
    merge_fragments,
    validate_corpus,
)


def _make_family(
    family_id: str,
    category: str = "conifers",
    split: str = "train",
) -> FamilyEntry:
    return FamilyEntry.model_validate(
        {
            "family_id": family_id,
            "category": category,
            "split": split,
            "path": f"archetypes/{family_id}.rp",
            "description": f"Synthetic {family_id}.",
            "tags": [category, "test"],
            "default_seed": 0,
            "stochastic": False,
            "features": ["fn"],
            "tunable_params": {
                "p_lin": {
                    "min": 1.0,
                    "max": 3.0,
                    "default": 2.0,
                    "scale": "linear",
                    "description": "Linear param",
                },
                "p_log": {
                    "min": 0.1,
                    "max": 10.0,
                    "default": 1.0,
                    "scale": "log",
                    "description": "Log param",
                },
                "p_a": {
                    "min": 10.0,
                    "max": 50.0,
                    "default": 30.0,
                    "scale": "linear",
                    "description": "Angle",
                },
                "p_b": {
                    "min": 0.2,
                    "max": 0.8,
                    "default": 0.5,
                    "scale": "linear",
                    "description": "Ratio",
                },
                "p_c": {
                    "min": 0.05,
                    "max": 0.45,
                    "default": 0.2,
                    "scale": "linear",
                    "description": "Width",
                },
            },
        }
    )


def test_generate_box_probes_is_deterministic_and_within_bounds() -> None:
    fam = _make_family("conifer_probe_check")
    p1 = generate_box_probes(fam, latin_samples=5)
    p2 = generate_box_probes(fam, latin_samples=5)
    assert p1 == p2
    assert [p.name for p in p1[:3]] == ["all_min", "all_max", "midpoint"]
    assert len(p1) == 8

    for probe in p1:
        for name, spec in fam.tunable_params.items():
            assert spec.min <= probe.values[name] <= spec.max

    assert p1[0].values["p_log"] == fam.tunable_params["p_log"].min
    assert p1[1].values["p_log"] == fam.tunable_params["p_log"].max
    assert abs(p1[2].values["p_log"] - 1.0) < 1e-9

    p0 = generate_box_probes(fam, latin_samples=0)
    assert [p.name for p in p0] == ["all_min", "all_max", "midpoint"]


def test_merge_fragments_canonical_ordering(tmp_path: Path) -> None:
    frag_paths: list[Path] = []
    for cat in reversed(CATEGORIES):
        entries = [
            _make_family(f"{cat}_test", category=cat, split="test").model_dump(mode="json"),
            _make_family(f"{cat}_val", category=cat, split="val").model_dump(mode="json"),
            *[
                _make_family(f"{cat}_train_{i}", category=cat, split="train").model_dump(
                    mode="json"
                )
                for i in range(4)
            ],
        ]
        fp = tmp_path / f"{cat}.json"
        fp.write_text(json.dumps({"split_version": 1, "families": entries}), encoding="utf-8")
        frag_paths.append(fp)

    out_path = tmp_path / "manifest.json"
    merged = merge_fragments(frag_paths, out_path)
    assert len(merged.families) == 66
    assert merged.families[0].category == "conifers"
    assert merged.families[0].split == "train"
    assert merged.families[4].split == "val"
    assert merged.families[5].split == "test"
    assert "\r" not in out_path.read_text(encoding="utf-8")


def test_similarity_checker_flags_near_duplicate_cross_split(tmp_path: Path) -> None:
    arch = tmp_path / "archetypes"
    arch.mkdir()
    same_rules = (
        "settings { derivations = 4; }\n"
        "let p_lin = 2.0;\nlet p_log = 1.0;\nlet p_a = 30.0;\nlet p_b = 0.5;\nlet p_c = 0.2;\n"
        "axiom: A(4);\n"
        "A(n) : when n > 0 -> !(p_c) F(p_lin) [ +(p_a) A(n - 1) ] [ -(p_a) A(n - 1) ];\n"
    )
    diff_rules = (
        "settings { derivations = 3; }\n"
        "let p_lin = 2.0;\nlet p_log = 1.0;\nlet p_a = 30.0;\nlet p_b = 0.5;\nlet p_c = 0.2;\n"
        "axiom: Root(3);\n"
        "Root(k) : when k > 0 -> ContourCircle !(p_c) StartGC F(p_lin) /(90) Root(k - 1) EndGC;\n"
    )
    (arch / "fam_a.rp").write_text(same_rules, encoding="utf-8", newline="\n")
    (arch / "fam_b.rp").write_text(same_rules.replace("A(", "B("), encoding="utf-8", newline="\n")
    (arch / "fam_c.rp").write_text(diff_rules, encoding="utf-8", newline="\n")

    manifest = CorpusManifest(
        split_version=1,
        families=[
            _make_family("fam_a", split="train"),
            _make_family("fam_b", split="test"),
            _make_family("fam_c", split="val"),
        ],
    )
    matches = check_grammar_similarity(manifest, tmp_path, warn_threshold=0.80)
    assert len(matches) == 1
    assert matches[0].cross_split is True
    assert {matches[0].left_id, matches[0].right_id} == {"fam_a", "fam_b"}


def test_validate_corpus_missing_manifest_and_cli_error_codes(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    report = validate_corpus(missing)
    assert not report.ok
    assert any("not found" in err for err in report.global_errors)

    assert cli_main(["corpus-validate", "--manifest", str(missing), "--json"]) == 1
    assert cli_main(["corpus-validate", "--latin-samples", "-1", "--json"]) == 1
    assert cli_main(["corpus-merge", str(missing), "-o", str(tmp_path / "out.json")]) == 1
