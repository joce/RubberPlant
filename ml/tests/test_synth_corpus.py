"""Unit and integration tests for `gen_unseen`, memorization audit, and `synth_corpus/`."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from rubberplant_ai.bench import (
    SEEN_SUBJECT_V2_GEN_IDS,
    UNSEEN_SUBJECT_V2_GEN_IDS,
    GenUnseenSubjectsLock,
    TaskRunResult,
    audit_generation_memorization,
    compute_text_sha256,
    find_banned_token_hits,
    load_benchmark_suite,
    load_gen_unseen_subjects,
    summarize_generation_subject_split,
    validate_benchmark_suites,
)
from rubberplant_ai.bridge import BatchResponse, find_repo_root
from rubberplant_ai.cli import build_parser
from rubberplant_ai.cli import main as cli_main
from rubberplant_ai.corpus import (
    CATEGORIES,
    SpeciesPlan,
    SynthCorpusManifest,
    SynthSpeciesEntry,
    load_species_plan,
    merge_synth_fragments,
    validate_synth_corpus,
)


def _sample_rp(body_lines: list[str] | None = None, *, pad_to: int = 44) -> str:
    lines = [
        "(* Synthetic test species *)",
        "let p_a = 2.0;",
        "let p_b = 1.0;",
        "let p_c = 30.0;",
        "let p_d = 0.5;",
        "let p_e = 0.2;",
        "settings {",
        "  derivations = 3;",
        "  angle = 25;",
        "}",
        "axiom: Trunk(3);",
    ]
    if body_lines is None:
        lines.extend(
            [
                "Trunk(n) : when n > 0 -> !(p_e) F(p_a) [ +(p_c) Twig(n - 1) ] Trunk(n - 1);",
                "Trunk(n) -> F(p_b);",
                "Twig(k) : when k > 0 -> !(p_d * 0.4) F(p_b) [ -(p_c) Leaf ] Twig(k - 1);",
                "Twig(k) -> Leaf;",
                "Leaf as { . +(25) f(0.2) . -(50) f(0.2) . -(130) f(0.2) . };",
            ]
        )
    else:
        lines.extend(body_lines)
    while len(lines) < pad_to:
        lines.append(f"(* pad line {len(lines)} *)")
    return "\n".join(lines) + "\n"


def _make_synth_entry(
    species_id: str,
    source: str,
    *,
    category: str = "conifers",
    batch: str = "batch_1",
    common_name: str = "Stone Pine Test",
    botanical_name: str = "Pinus pinea",
    stochastic: bool = False,
) -> dict[str, Any]:
    return {
        "species_id": species_id,
        "category": category,
        "split": "train",
        "batch": batch,
        "path": f"archetypes/{species_id}.rp",
        "sha256": compute_text_sha256(source),
        "common_name": common_name,
        "botanical_name": botanical_name,
        "description": f"Synthetic test species {species_id}.",
        "tags": [category, "gc"],
        "default_seed": 0,
        "stochastic": stochastic,
        "features": ["gc", "as"],
        "author_method": "antigravity_gemini_helium",
        "tunable_params": {
            "p_a": {
                "min": 1.0,
                "max": 3.0,
                "default": 2.0,
                "scale": "linear",
                "description": "Trunk length",
            },
            "p_b": {
                "min": 0.5,
                "max": 2.0,
                "default": 1.0,
                "scale": "log",
                "description": "Twig length",
            },
            "p_c": {
                "min": 15.0,
                "max": 45.0,
                "default": 30.0,
                "scale": "linear",
                "description": "Branch angle",
            },
            "p_d": {
                "min": 0.2,
                "max": 0.8,
                "default": 0.5,
                "scale": "linear",
                "description": "Twig ratio",
            },
            "p_e": {
                "min": 0.1,
                "max": 0.4,
                "default": 0.2,
                "scale": "linear",
                "description": "Base width",
            },
        },
    }


def _install_stub_cli_pool(
    monkeypatch: Any,
    *,
    fail_probe_indices: set[int] | None = None,
) -> None:
    import rubberplant_ai.corpus.synth_corpus as synth_mod

    failed_indices = fail_probe_indices or set()
    stats_payload = json.dumps(
        {
            "derivation": {
                "steps": 3,
                "derived_modules": 40,
                "drawing_modules": 30,
                "max_bracket_depth": 2,
                "total_rule_firings": 12,
                "rule_firings": [{"line": 12, "predecessor": "Trunk", "arity": 1, "count": 4}],
            },
            "geometry": {
                "bbox": {
                    "min": [-1.2, 0.0, -1.2],
                    "max": [1.2, 4.5, 1.2],
                    "extent": [2.4, 4.5, 2.4],
                },
                "height": 4.5,
                "crown_width": 2.4,
                "aspect_ratio": 1.875,
                "segment_count": 80,
                "polygon_count": 20,
                "gc_count": 10,
                "surface_count": 0,
            },
        }
    )

    class _StubWorker:
        def __init__(self) -> None:
            self._stats_calls = 0

        def check(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout="", stderr="")

        def stats(self, **_kwargs: Any) -> BatchResponse:
            call_idx = self._stats_calls
            self._stats_calls += 1
            # call_idx == 0 is default stats; 1..N are probes (0-based probe index = call_idx - 1)
            if call_idx > 0 and (call_idx - 1) in failed_indices:
                return BatchResponse(
                    exit_code=1,
                    stdout="",
                    stderr="error RP0206: module budget exceeded",
                )
            return BatchResponse(exit_code=0, stdout=stats_payload, stderr="")

    class _StubPool:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _StubPool:
            return self

        def __exit__(self, *_exc: Any) -> None:
            return None

        def map(self, fn: Any, items: Any) -> list[Any]:
            return [fn(_StubWorker(), item) for item in items]

    monkeypatch.setattr(synth_mod, "CliWorkerPool", _StubPool)


def _build_minimal_repo(tmp_path: Path) -> Path:
    repo_root = find_repo_root()
    fake = tmp_path / "repo"
    shutil.copytree(repo_root / "corpus", fake / "corpus")
    shutil.copytree(repo_root / "examples", fake / "examples")
    shutil.copytree(
        repo_root / "benchmarks" / "v2",
        fake / "benchmarks" / "v2",
        ignore=shutil.ignore_patterns("runs"),
    )
    (fake / "synth_corpus").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        repo_root / "synth_corpus" / "species_plan.json",
        fake / "synth_corpus" / "species_plan.json",
    )
    (fake / "synth_corpus" / "manifest.json").write_text(
        '{"schema_version": 1, "species": []}\n',
        encoding="utf-8",
        newline="\n",
    )
    return fake


# ---------------------------------------------------------------------------
# Banned-token matching, gen_unseen schema & memorization audit
# ---------------------------------------------------------------------------


def test_find_banned_token_hits_word_boundaries_and_phrases() -> None:
    assert find_banned_token_hits("First confirm the coniferous spire.", ["fir"]) == []
    assert find_banned_token_hits("Boreal balsam fir tree.", ["fir", "abies"]) == ["fir"]
    assert find_banned_token_hits("Queen Anne's lace meadow plant", ["queen_anne"]) == [
        "queen_anne"
    ]
    assert find_banned_token_hits("Yucca brevifolia Mojave tree", ["yucca_brevifolia"]) == [
        "yucca_brevifolia"
    ]
    assert find_banned_token_hits("Hart's-tongue fern rosette", ["hart_s_tongue"]) == [
        "hart_s_tongue"
    ]
    assert find_banned_token_hits("Queen Anne's lace meadow plant", ["queen anne"]) == [
        "queen anne"
    ]
    assert find_banned_token_hits("Soapweed Yucca elata desert plant", ["yucca_brevifolia"]) == []


def test_gen_unseen_subjects_schema_validation() -> None:
    repo_root = find_repo_root()
    lock = load_gen_unseen_subjects(repo_root / "benchmarks" / "v2" / "gen_unseen_subjects.json")
    assert len(lock.subjects) == 15
    assert {s.category for s in lock.subjects.values()} == set(CATEGORIES)

    with pytest.raises(ValueError, match="requires non-empty source_family_id"):
        GenUnseenSubjectsLock.model_validate(
            {
                "schema_version": 1,
                "suite_file": "benchmarks/v2/gen_unseen.json",
                "subjects": {
                    "t1": {
                        "subject_slug": "test_fir",
                        "category": "conifers",
                        "origin": "corpus_test_concept",
                        "source_family_id": None,
                        "banned_tokens": ["fir"],
                    }
                },
            }
        )

    with pytest.raises(ValueError, match="source_family_id=null"):
        GenUnseenSubjectsLock.model_validate(
            {
                "schema_version": 1,
                "suite_file": "benchmarks/v2/gen_unseen.json",
                "subjects": {
                    "t1": {
                        "subject_slug": "ginkgo_tree",
                        "category": "broadleaf",
                        "origin": "novel_species",
                        "source_family_id": "broadleaf_spreading_oak",
                        "banned_tokens": ["ginkgo"],
                    }
                },
            }
        )


def test_seen_unseen_subject_split_matches_frozen_tasks_json() -> None:
    repo_root = find_repo_root()
    full_suite = load_benchmark_suite(repo_root / "benchmarks" / "v2" / "tasks.json")
    gen_ids = {t.id for t in full_suite.tasks if t.category == "generation"}
    assert len(SEEN_SUBJECT_V2_GEN_IDS) == 12
    assert len(UNSEEN_SUBJECT_V2_GEN_IDS) == 3
    assert SEEN_SUBJECT_V2_GEN_IDS.isdisjoint(UNSEEN_SUBJECT_V2_GEN_IDS)
    assert gen_ids == SEEN_SUBJECT_V2_GEN_IDS | UNSEEN_SUBJECT_V2_GEN_IDS

    def _mk(tid: str, passed: bool) -> TaskRunResult:
        return TaskRunResult(
            task_id=tid,
            category="generation",
            instruction="test",
            starter_path=None,
            seed=0,
            final_status="ok",
            final_ok=True,
            compile_at_1=True,
            compile_at_3=True,
            zero_warning=True,
            budget_pass=True,
            render_pass=True,
            constraint_pass_all=passed,
            constraint_pass_rate=1.0 if passed else 0.0,
            unexercised_rules_count=0,
        )

    rows = [_mk(tid, True) for tid in sorted(SEEN_SUBJECT_V2_GEN_IDS)] + [
        _mk(tid, False) for tid in sorted(UNSEEN_SUBJECT_V2_GEN_IDS)
    ]
    split = summarize_generation_subject_split(
        rows,
        lambda items: {
            "task_count": len(items),
            "constraint_pass_all": sum(1 for x in items if x.constraint_pass_all) / len(items),
        },
    )
    assert split is not None
    assert split["seen_subject"] == {"task_count": 12, "constraint_pass_all": 1.0}
    assert split["unseen_subject"] == {"task_count": 3, "constraint_pass_all": 0.0}


def test_audit_generation_memorization_flags_exact_and_renamed_copies() -> None:
    repo_root = find_repo_root()
    train_src = (repo_root / "corpus" / "archetypes" / "conifer_layered_cedar.rp").read_text(
        encoding="utf-8"
    )
    # Alpha-renamed copy of a train archetype should score ~1.0 under normalized rule tokens
    renamed_src = train_src.replace("Trunk", "BoleRenamed").replace("Bough", "LimbRenamed")
    novel_src = (
        "settings { derivations = 2; angle = 22; }\n"
        "axiom: UniqueStem(2);\n"
        "UniqueStem(n) : when n > 0 -> "
        "!(0.12) F(1.5) /(111) [ &(45) UniqueLeaf ] UniqueStem(n - 1);\n"
        "UniqueLeaf as ContourCup StartGC F(0.3) EndGC;\n"
    )

    def _res(tid: str, rp: str) -> TaskRunResult:
        return TaskRunResult(
            task_id=tid,
            category="generation",
            instruction="test",
            starter_path=None,
            seed=0,
            final_status="ok",
            final_ok=True,
            compile_at_1=True,
            compile_at_3=True,
            zero_warning=True,
            budget_pass=True,
            render_pass=True,
            constraint_pass_all=True,
            constraint_pass_rate=1.0,
            unexercised_rules_count=0,
            final_rp=rp,
        )

    unclosed_comment_src = "(* broken unclosed comment\naxiom: F(1);\n"
    audit = audit_generation_memorization(
        [
            _res("copy_exact", train_src),
            _res("copy_renamed", renamed_src),
            _res("novel_plant", novel_src),
            _res("broken_comment", unclosed_comment_src),
        ],
        repo_root,
    )
    assert audit["train_reference_count"] >= 45
    assert audit["checked_count"] == 4
    assert audit["flagged_count"] == 2
    assert set(audit["flagged_tasks"]) == {"copy_exact", "copy_renamed"}
    assert audit["per_task"]["copy_exact"]["exact_sha256_match"] is True
    assert audit["per_task"]["copy_renamed"]["exact_sha256_match"] is False
    assert audit["per_task"]["copy_renamed"]["max_similarity"] >= 0.90
    assert audit["per_task"]["novel_plant"]["flagged"] is False
    assert audit["per_task"]["broken_comment"]["flagged"] is False
    assert "scan_error" in audit["per_task"]["broken_comment"]


# ---------------------------------------------------------------------------
# synth_corpus schema, validator gates, and fragment merge
# ---------------------------------------------------------------------------


def test_synth_corpus_schemas_reject_invalid_split_and_plan_mismatch() -> None:
    rp = _sample_rp()
    bad_entry = _make_synth_entry("conifer_stone_pine", rp)
    bad_entry["split"] = "val"
    with pytest.raises(ValueError):
        SynthSpeciesEntry.model_validate(bad_entry)

    bad_path = _make_synth_entry("conifer_stone_pine", rp)
    bad_path["path"] = "archetypes/wrong_name.rp"
    with pytest.raises(ValueError, match="path must be"):
        SynthSpeciesEntry.model_validate(bad_path)

    with pytest.raises(ValueError, match="integer >= 1"):
        SpeciesPlan.model_validate(
            {
                "schema_version": 1,
                "target_count": 1,
                "batches": {"batch_1": True},
                "species": [
                    {
                        "species_id": "conifer_stone_pine",
                        "category": "conifers",
                        "batch": "batch_1",
                        "common_name": "Stone Pine",
                        "botanical_name": "Pinus pinea",
                        "target_features": ["gc"],
                        "brief": "Umbrella pine.",
                    }
                ],
            }
        )


def test_validate_synth_corpus_gates_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _build_minimal_repo(tmp_path)
    _install_stub_cli_pool(monkeypatch)

    # 1. Empty initial manifest + valid 165-species plan passes cleanly
    rep_empty = validate_synth_corpus(repo_root=fake)
    assert rep_empty.ok, rep_empty.global_errors
    assert rep_empty.plan_count == 165
    assert len(rep_empty.species) == 0

    # 2. Land one valid species from species_plan.json
    arch_dir = fake / "synth_corpus" / "archetypes"
    arch_dir.mkdir(parents=True, exist_ok=True)
    sp1_src = _sample_rp()
    sp1_path = arch_dir / "conifer_stone_pine.rp"
    sp1_path.write_text(sp1_src, encoding="utf-8", newline="\n")
    entry1 = _make_synth_entry("conifer_stone_pine", sp1_src)
    manifest_path = fake / "synth_corpus" / "manifest.json"
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "species": [entry1]}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    rep_ok = validate_synth_corpus(repo_root=fake)
    assert rep_ok.ok, (rep_ok.global_errors, [s.errors for s in rep_ok.species])
    assert rep_ok.passed_count == 1

    # 3. 1 failed probe out of 8 (87.5% >= 80%) passes with warning; 2 failed (75% < 80%) fails
    _install_stub_cli_pool(monkeypatch, fail_probe_indices={0})
    rep_87 = validate_synth_corpus(repo_root=fake)
    assert rep_87.ok
    assert len(rep_87.species[0].warnings) == 1

    _install_stub_cli_pool(monkeypatch, fail_probe_indices={0, 1})
    rep_75 = validate_synth_corpus(repo_root=fake)
    assert not rep_75.ok
    assert any("probe pass rate" in e for e in rep_75.species[0].errors)
    _install_stub_cli_pool(monkeypatch)

    # 4. Line-count violation (< 40 lines) fails
    short_src = _sample_rp(pad_to=20)
    sp1_path.write_text(short_src, encoding="utf-8", newline="\n")
    entry1_short = _make_synth_entry("conifer_stone_pine", short_src)
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "species": [entry1_short]}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    rep_short = validate_synth_corpus(repo_root=fake)
    assert not rep_short.ok
    assert any("line count" in e for e in rep_short.species[0].errors)

    # Restore valid sp1
    sp1_path.write_text(sp1_src, encoding="utf-8", newline="\n")
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "species": [entry1]}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    # 5. Held-out leakage (copying a val family grammar) fails
    val_src = (fake / "corpus" / "archetypes" / "conifer_drooping_larch.rp").read_text(
        encoding="utf-8"
    )
    sp2_src = val_src.replace("Larch", "FakePine")
    (arch_dir / "conifer_austrian_pine.rp").write_text(sp2_src, encoding="utf-8", newline="\n")
    entry2 = _make_synth_entry("conifer_austrian_pine", sp2_src, common_name="Austrian Pine")
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "species": [entry1, entry2]}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    rep_leak = validate_synth_corpus(repo_root=fake)
    assert not rep_leak.ok
    sp2_res = next(s for s in rep_leak.species if s.species_id == "conifer_austrian_pine")
    assert any("held-out" in e for e in sp2_res.errors), sp2_res.errors

    # 6. Pairwise near-duplicate inside synth_corpus (>= 0.85) fails
    sp2_dup = sp1_src.replace("Trunk", "StemCopy").replace("Twig", "BranchCopy")
    (arch_dir / "conifer_austrian_pine.rp").write_text(sp2_dup, encoding="utf-8", newline="\n")
    entry2_dup = _make_synth_entry("conifer_austrian_pine", sp2_dup, common_name="Austrian Pine")
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "species": [entry1, entry2_dup]}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    rep_dup = validate_synth_corpus(repo_root=fake)
    assert not rep_dup.ok
    assert any("near-duplicate" in e for s in rep_dup.species for e in s.errors)

    # 6b. Unclosed (* comment returns structured per-species error instead of crashing
    sp2_bad = "(* unclosed comment\n" + sp1_src
    (arch_dir / "conifer_austrian_pine.rp").write_text(sp2_bad, encoding="utf-8", newline="\n")
    entry2_bad = _make_synth_entry("conifer_austrian_pine", sp2_bad, common_name="Austrian Pine")
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "species": [entry1, entry2_bad]}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    rep_bad = validate_synth_corpus(repo_root=fake)
    assert not rep_bad.ok
    sp2_bad_res = next(s for s in rep_bad.species if s.species_id == "conifer_austrian_pine")
    assert any("scan error" in e for e in sp2_bad_res.errors), sp2_bad_res.errors

    # 7. Orphan file in archetypes/ fails 1:1 filesystem sweep
    (arch_dir / "conifer_austrian_pine.rp").unlink()
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "species": [entry1]}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (arch_dir / "orphan_plant.rp").write_text(sp1_src, encoding="utf-8", newline="\n")
    rep_orphan = validate_synth_corpus(repo_root=fake)
    assert not rep_orphan.ok
    assert any("orphan archetype file" in e for e in rep_orphan.global_errors)
    (arch_dir / "orphan_plant.rp").unlink()

    # 7b. Explicit missing --plan with --fragment fails cleanly
    rep_no_plan = validate_synth_corpus(
        manifest_path,
        plan_path=tmp_path / "does_not_exist.json",
        synth_dir=fake / "synth_corpus",
        fragment=True,
        repo_root=fake,
    )
    assert not rep_no_plan.ok
    assert any("missing species_plan.json" in e for e in rep_no_plan.global_errors)

    # 8. Banned token in species_plan fails both synth-corpus-validate and bench-validate
    plan_file = fake / "synth_corpus" / "species_plan.json"
    orig_plan_text = plan_file.read_text(encoding="utf-8")
    plan_data = json.loads(orig_plan_text)
    plan_data["species"][0]["common_name"] = "Balsam Fir Mimic"
    plan_file.write_text(json.dumps(plan_data, indent=2) + "\n", encoding="utf-8", newline="\n")
    rep_ban_synth = validate_synth_corpus(repo_root=fake)
    assert not rep_ban_synth.ok
    assert any("banned token" in e for e in rep_ban_synth.global_errors)

    rep_ban_bench = validate_benchmark_suites(
        fake,
        version=2,
        check_renders=False,
        check_unchanged_starters_fail=False,
    )
    assert not rep_ban_bench.ok
    assert any("banned_tokens" in e for e in rep_ban_bench.errors)

    # 8b. Existing tasks.json/smoke.json generation subjects (e.g. saguaro) are also blocked
    plan_data2 = json.loads(orig_plan_text)
    plan_data2["species"][0]["common_name"] = "Giant Saguaro"
    plan_data2["species"][0]["botanical_name"] = "Carnegiea gigantea"
    plan_file.write_text(json.dumps(plan_data2, indent=2) + "\n", encoding="utf-8", newline="\n")
    rep_gen_ban = validate_synth_corpus(repo_root=fake)
    assert not rep_gen_ban.ok
    assert any("saguaro" in e or "carnegiea" in e for e in rep_gen_ban.global_errors)


def test_merge_synth_fragments_ordering_append_and_replace(tmp_path: Path) -> None:
    rp = _sample_rp()
    f1 = tmp_path / "frag1.json"
    f2 = tmp_path / "frag2.json"
    f1.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "species": [
                    _make_synth_entry("grass_pampas_plume", rp, category="grasses", batch="batch_3")
                ],
            }
        ),
        encoding="utf-8",
    )
    f2.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "species": [
                    _make_synth_entry(
                        "conifer_stone_pine", rp, category="conifers", batch="batch_1"
                    )
                ],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "manifest.json"
    merged = merge_synth_fragments([f1, f2], out)
    assert [s.species_id for s in merged.species] == ["conifer_stone_pine", "grass_pampas_plume"]
    assert "\r" not in out.read_text(encoding="utf-8")

    # Duplicate without replace raises
    with pytest.raises(ValueError, match="duplicate species_id"):
        merge_synth_fragments([f1], out, append_to=out, replace=False)

    # Non-existent append_to raises FileNotFoundError
    with pytest.raises(FileNotFoundError, match="append_to"):
        merge_synth_fragments([f1], out, append_to=tmp_path / "missing_base.json")

    # Replace succeeds
    replaced = merge_synth_fragments([f1], out, append_to=out, replace=True)
    assert len(replaced.species) == 2
    parsed = SynthCorpusManifest.model_validate(json.loads(out.read_text(encoding="utf-8")))
    assert isinstance(parsed, SynthCorpusManifest)


def test_cli_parses_gen_unseen_and_synth_corpus_subcommands() -> None:
    parser = build_parser()
    ns_bench = parser.parse_args(["bench", "--suite", "gen_unseen", "--model", "mock:test"])
    assert ns_bench.suite == "gen_unseen"

    ns_scv = parser.parse_args(["synth-corpus-validate", "--batch", "batch_1", "--json"])
    assert ns_scv.batch == "batch_1"
    assert ns_scv.json is True

    ns_scr = parser.parse_args(["synth-corpus-render", "--category", "conifers", "--size", "512"])
    assert ns_scr.category == "conifers"


def test_live_repo_species_plan_and_synth_corpus_validate() -> None:
    repo_root = find_repo_root()
    plan = load_species_plan(repo_root / "synth_corpus" / "species_plan.json")
    assert len(plan.species) == 165
    assert {sp.category for sp in plan.species} == set(CATEGORIES)

    # Dedicated CI step runs full 5-sample LHS validation; test fast boundary pass + CLI exit code.
    report = validate_synth_corpus(repo_root=repo_root, latin_samples=0)
    assert report.ok, (report.global_errors, [s.errors for s in report.species if not s.ok])
    assert report.plan_count == 165
    assert cli_main(["synth-corpus-validate", "--latin-samples", "0", "--batch", "batch_1"]) == 0
