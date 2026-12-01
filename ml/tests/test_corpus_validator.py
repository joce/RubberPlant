"""Unit tests for box probes, fragment merging, similarity checks, and offline validator paths."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rubberplant_ai.cli import main as cli_main
from rubberplant_ai.corpus import (
    CATEGORIES,
    CorpusManifest,
    FamilyEntry,
    SplitLock,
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

    # Preserves higher split_version (e.g. 2) and rejects inconsistent versions across fragments
    v2_paths: list[Path] = []
    for p in frag_paths:
        data = json.loads(p.read_text(encoding="utf-8"))
        data["split_version"] = 2
        v2_p = tmp_path / f"v2_{p.name}"
        v2_p.write_text(json.dumps(data), encoding="utf-8", newline="\n")
        v2_paths.append(v2_p)

    merged_v2 = merge_fragments(v2_paths, tmp_path / "manifest_v2.json")
    assert merged_v2.split_version == 2

    with pytest.raises(ValueError, match="inconsistent split_version"):
        merge_fragments([frag_paths[0], *v2_paths[1:]], tmp_path / "manifest_mixed.json")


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


def _write_fake_corpus(
    corpus_dir: Path,
    *,
    split_version: int = 1,
    extra_train_in_conifers: bool = False,
) -> tuple[CorpusManifest, Path]:
    arch_dir = corpus_dir / "archetypes"
    arch_dir.mkdir(parents=True, exist_ok=True)
    rp_template = (
        "settings { derivations = 2; }\n"
        "let p_lin = 2.0;\nlet p_log = 1.0;\nlet p_a = 30.0;\nlet p_b = 0.5;\nlet p_c = 0.2;\n"
        "axiom: !(p_c) F(p_lin) [ +(p_a) F(p_log) ] [ -(p_a) F(p_b) ];\n"
        "F(d) -> F(d * 0.9);\n"
    )
    entries: list[FamilyEntry] = []
    for cat in CATEGORIES:
        for i in range(4):
            entries.append(_make_family(f"{cat}_tr_{i}", category=cat, split="train"))
        entries.append(_make_family(f"{cat}_va", category=cat, split="val"))
        entries.append(_make_family(f"{cat}_te", category=cat, split="test"))
    if extra_train_in_conifers:
        entries.append(_make_family("conifers_tr_extra", category="conifers", split="train"))

    for fam in entries:
        (arch_dir / f"{fam.family_id}.rp").write_text(rp_template, encoding="utf-8", newline="\n")

    manifest = CorpusManifest(split_version=split_version, families=entries)
    manifest_path = corpus_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest, manifest_path


def _install_stub_cli_pool(monkeypatch: Any) -> None:
    import rubberplant_ai.corpus.validator as validator_mod
    from rubberplant_ai.bridge import BatchResponse

    stats_payload = json.dumps(
        {
            "derivation": {
                "steps": 2,
                "derived_modules": 10,
                "drawing_modules": 10,
                "max_bracket_depth": 1,
                "total_rule_firings": 3,
                "rule_firings": [{"line": 4, "predecessor": "F", "arity": 1, "count": 3}],
            },
            "geometry": {
                "bbox": {
                    "min": [-1.0, 0.0, -1.0],
                    "max": [1.0, 4.0, 1.0],
                    "extent": [2.0, 4.0, 2.0],
                },
                "height": 4.0,
                "crown_width": 2.0,
                "aspect_ratio": 2.0,
                "segment_count": 60,
                "polygon_count": 0,
                "gc_count": 0,
                "surface_count": 0,
            },
        }
    )

    class _FakeCliWorker:
        def check(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout="", stderr="")

        def stats(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout=stats_payload, stderr="")

    class _FakePool:
        def __init__(self, **_kwargs: Any) -> None:
            self._worker = _FakeCliWorker()

        def __enter__(self) -> _FakePool:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def map(self, fn: Any, items: list[Any]) -> list[Any]:
            return [fn(self._worker, item) for item in items]

    monkeypatch.setattr(validator_mod, "CliWorkerPool", _FakePool)


def test_validate_corpus_enforces_split_lock_and_allows_train_additions(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _install_stub_cli_pool(monkeypatch)
    corpus_dir = tmp_path / "corpus"
    manifest, manifest_path = _write_fake_corpus(corpus_dir, split_version=1)
    lock_v1 = corpus_dir / "splits.v1.lock.json"

    # 1. Missing lockfile fails validation
    missing_lock_rep = validate_corpus(manifest_path, latin_samples=0)
    assert not missing_lock_rep.ok
    assert any("missing split lockfile" in e for e in missing_lock_rep.global_errors)

    # 2. Matching lockfile passes validation
    lock_v1.write_text(
        SplitLock.from_manifest(manifest).to_json_text(),
        encoding="utf-8",
        newline="\n",
    )
    ok_rep = validate_corpus(manifest_path, latin_samples=0)
    assert ok_rep.ok, ok_rep.to_dict()
    assert len(ok_rep.families) == 66

    # 3. Swapping a train and test family (keeping 4/1/1 per category) fails validation
    swapped_data = manifest.model_dump(mode="json")
    for fam in swapped_data["families"]:
        if fam["family_id"] == "conifers_tr_0":
            fam["split"] = "test"
        elif fam["family_id"] == "conifers_te":
            fam["split"] = "train"
    manifest_path.write_text(
        json.dumps(swapped_data, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    swap_rep = validate_corpus(manifest_path, latin_samples=0)
    assert not swap_rep.ok
    assert any("split immutability violation" in e for e in swap_rep.global_errors)

    # 3b. Even with --category filter, full-manifest split lock tamper is still rejected
    cat_swap_rep = validate_corpus(manifest_path, category="broadleaf", latin_samples=0)
    assert not cat_swap_rep.ok
    assert any("split immutability violation" in e for e in cat_swap_rep.global_errors)

    # 3c. With --fragment and explicit --split-lock, a tampered fragment entry is rejected
    frag_path = corpus_dir / "frag_conifers.json"
    frag_data = {
        "split_version": 1,
        "families": [
            fam for fam in swapped_data["families"] if fam["category"] == "conifers"
        ],
    }
    frag_path.write_text(json.dumps(frag_data, indent=2) + "\n", encoding="utf-8", newline="\n")
    frag_swap_rep = validate_corpus(
        frag_path,
        corpus_dir=corpus_dir,
        split_lock_path=lock_v1,
        fragment=True,
        latin_samples=0,
    )
    assert not frag_swap_rep.ok
    assert any("split immutability violation" in e for e in frag_swap_rep.global_errors)

    # 4. Adding a hypothetical new train family under split_version=1 passes validation
    expanded_manifest, _ = _write_fake_corpus(
        corpus_dir, split_version=1, extra_train_in_conifers=True
    )
    add_rep = validate_corpus(manifest_path, latin_samples=0)
    assert add_rep.ok, add_rep.to_dict()
    assert len(add_rep.families) == 67

    # 5. Bumping split_version=2 without splits.v2.lock.json fails; with matching v2 lock passes
    bumped, _ = _write_fake_corpus(corpus_dir, split_version=2, extra_train_in_conifers=True)
    no_v2_lock_rep = validate_corpus(manifest_path, latin_samples=0)
    assert not no_v2_lock_rep.ok
    assert any(
        "missing split lockfile for split_version=2" in e
        for e in no_v2_lock_rep.global_errors
    )

    (corpus_dir / "splits.v2.lock.json").write_text(
        SplitLock.from_manifest(bumped).to_json_text(), encoding="utf-8", newline="\n"
    )
    v2_ok_rep = validate_corpus(manifest_path, latin_samples=0)
    assert v2_ok_rep.ok, v2_ok_rep.to_dict()
    assert expanded_manifest.split_version == 1
