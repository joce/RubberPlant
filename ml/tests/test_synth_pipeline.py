"""Exhaustive offline & live-CLI tests for `ml/src/rubberplant_ai/synth/` (BP.5 PR 7)."""

from __future__ import annotations

import io
import json
import random
import shutil
import sys
from collections import Counter
from dataclasses import replace as dc_replace
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_DIR = REPO_ROOT / "ml"
if str(ML_DIR) not in sys.path:
    sys.path.insert(0, str(ML_DIR))

from training.dataset import (  # noqa: E402
    load_grpo_jsonl,
    load_sft_jsonl,
    resolve_image_path,
    verify_loss_masking,
)
from training.grpo_reward import GrpoRewardEngine  # noqa: E402
from training.smoke_test_local import DeterministicMockProcessor  # noqa: E402

from rubberplant_ai.agent.prompts import (  # noqa: E402
    build_critique_user_prompt,
    build_edit_user_prompt,
    build_generate_user_prompt,
    build_repair_user_prompt,
    load_prompt_pack,
)
from rubberplant_ai.bridge import (  # noqa: E402
    DEFAULT_BUDGET,
    BinaryNotFoundError,
    BridgeError,
    CliWorker,
    resolve_cli_binary,
)
from rubberplant_ai.cli import main as cli_main  # noqa: E402
from rubberplant_ai.corpus.schema import load_split_lock  # noqa: E402
from rubberplant_ai.corpus.similarity import find_banned_token_hits  # noqa: E402
from rubberplant_ai.corpus.synth_corpus import load_synth_manifest  # noqa: E402
from rubberplant_ai.synth import (  # noqa: E402
    CORPUS_TRAIN_GEN_CAP,
    EXCLUDED_ABOP_EXAMPLES,
    UNSEEN_BENCH_BANNED_TOKENS,
    CaptionOverride,
    SynthBuildConfig,
    build_synth_dataset,
    is_eligible_abop_example,
    load_caption_overrides,
    load_heldout_gate_context,
    load_training_sources,
    validate_synth_dataset,
)
from rubberplant_ai.synth.builder import (  # noqa: E402
    _assign_ids_and_render_images,
    _build_critique_candidate,
    _DraftRecord,
    _load_extra_repair_traces,
    _prepare_single_source,
)
from rubberplant_ai.synth.captions import (  # noqa: E402
    _clean_description,
    build_critique_accept_turn,
    build_critique_refine_turn,
    build_generation_instruction_and_assertions,
)
from rubberplant_ai.synth.tokens import extract_all_rp_blocks  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers for constructing minimal valid & adversarially corrupted datasets
# ---------------------------------------------------------------------------

CLEAN_RP_A = (
    "settings { derivations = 4; angle = 24; step = 0.5; width = 0.08; }\n"
    "let trunk_h = 1.6;\n"
    "let twig_len = 0.45;\n"
    "axiom: !(0.08) F(trunk_h) CrownA(3);\n"
    "CrownA(n) :\n"
    "  when n > 0 -> F(twig_len) [ +(28) F(twig_len) CrownA(n - 1) ] "
    "[ -(28) /(137.5) F(twig_len) CrownA(n - 1) ]\n"
    "  else -> { . +(20) f(0.22) . -(40) f(0.22) . };\n"
)

CLEAN_RP_B = (
    "settings { derivations = 4; angle = 28; step = 0.5; width = 0.09; }\n"
    "let trunk_h = 2.1;\n"
    "let twig_len = 0.58;\n"
    "axiom: !(0.09) F(trunk_h) CrownA(3);\n"
    "CrownA(n) :\n"
    "  when n > 0 -> F(twig_len) [ +(28) F(twig_len) CrownA(n - 1) ] "
    "[ -(28) /(137.5) F(twig_len) CrownA(n - 1) ]\n"
    "  else -> { . +(20) f(0.22) . -(40) f(0.22) . };\n"
)


def _tiny_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(52, 120, 64)).save(buf, format="PNG")
    return buf.getvalue()


def _pack_v2() -> Any:
    return load_prompt_pack(REPO_ROOT, version="v2")


def _make_clean_sft_record(
    *,
    record_id: str = "synth_gen_000001",
    task_kind: str = "generation",
    origin: str = "corpus_train",
    family_ids: list[str] | None = None,
    instruction: str = "Create a 3D layered evergreen conifer with tiered branches.",
    assistant_rp: str = CLEAN_RP_A,
    messages: list[dict[str, Any]] | None = None,
    prompt_pack_sha256: str | None = None,
    provenance_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pack = _pack_v2()
    sha = pack.sha256 if prompt_pack_sha256 is None else prompt_pack_sha256
    fids = ["conifer_layered_cedar"] if family_ids is None else family_ids
    if messages is None:
        user_text = (
            build_generate_user_prompt(instruction)
            if task_kind == "generation"
            else build_edit_user_prompt(CLEAN_RP_A, instruction)
        )
        asst_text = (
            "I built the requested plant model with clean geometry.\n\n"
            f"```rp\n{assistant_rp.rstrip()}\n```"
        )
        messages = [
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {"role": "user", "train": False, "parts": [{"type": "text", "text": user_text}]},
            {"role": "assistant", "train": True, "parts": [{"type": "text", "text": asst_text}]},
        ]
    prov = (
        provenance_override
        if provenance_override is not None
        else {
            "origin": origin,
            "source_family_ids": fids,
            "mutation_ops": ["AlphaRename"],
            "seed": 42,
        }
    )
    return {
        "id": record_id,
        "schema_version": 1,
        "task_kind": task_kind,
        "prompt_pack_version": "v2",
        "prompt_pack_sha256": sha,
        "messages": messages,
        "provenance": prov,
    }


def _make_clean_grpo_record(
    *,
    record_id: str = "grpo_param_000001",
    category: str = "param_edit",
    origin: str = "corpus_train",
    family_ids: list[str] | None = None,
    instruction: str = "Make the conifer taller by at least 20% while keeping crown width stable.",
    starter_source: str | None = CLEAN_RP_A,
    assertions: list[dict[str, Any]] | None = None,
    prompt_messages: list[dict[str, Any]] | None = None,
    base_dir: str = "examples",
) -> dict[str, Any]:
    pack = _pack_v2()
    fids = ["conifer_layered_cedar"] if family_ids is None else family_ids
    if category == "generation":
        starter_source = None
    if prompt_messages is None:
        user_text = (
            build_generate_user_prompt(instruction)
            if category == "generation"
            else build_edit_user_prompt(starter_source or CLEAN_RP_A, instruction)
        )
        prompt_messages = [
            {"role": "system", "parts": [{"type": "text", "text": pack.system_prompt}]},
            {"role": "user", "parts": [{"type": "text", "text": user_text}]},
        ]
    if assertions is None:
        assertions = (
            [{"kind": "stats_range", "metric": "geometry.height", "min": 2.0, "role": "target"}]
            if category == "generation"
            else [
                {
                    "kind": "stats_ratio_vs_starter",
                    "metric": "geometry.height",
                    "min_ratio": 1.2,
                    "role": "target",
                },
                {"kind": "edit_preservation", "role": "preservation"},
            ]
        )
    return {
        "id": record_id,
        "schema_version": 1,
        "category": category,
        "prompt_pack_version": "v2",
        "prompt_pack_sha256": pack.sha256,
        "base_dir": base_dir,
        "prompt_messages": prompt_messages,
        "starter_source": starter_source,
        "starter_stats": None if category == "generation" else {"geometry": {"height": 2.0}},
        "seed": 0,
        "assertions": assertions,
        "provenance": {
            "origin": origin,
            "source_family_ids": fids,
            "mutation_ops": ["ParamLetSingle"],
            "seed": 11,
        },
    }


def _write_dataset(
    ds_dir: Path,
    *,
    train: list[dict[str, Any]],
    sft_dev: list[dict[str, Any]] | None = None,
    grpo: list[dict[str, Any]] | None = None,
) -> Path:
    ds_dir.mkdir(parents=True, exist_ok=True)

    def _dump(path: Path, rows: list[dict[str, Any]]) -> None:
        text = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
        path.write_text(text, encoding="utf-8", newline="\n")

    _dump(ds_dir / "train.jsonl", train)
    if sft_dev is not None:
        _dump(ds_dir / "sft_dev.jsonl", sft_dev)
    if grpo is not None:
        _dump(ds_dir / "grpo_train.jsonl", grpo)
    return ds_dir


def _has_live_cli() -> bool:
    try:
        resolve_cli_binary(repo_root=REPO_ROOT)
        return True
    except BinaryNotFoundError:
        return False


# ---------------------------------------------------------------------------
# 1. Source inventory tests (`sources.py`)
# ---------------------------------------------------------------------------


def test_source_inventory_strictly_train_only_and_disjoint_dev() -> None:
    inv = load_training_sources(REPO_ROOT, ablation_45_only=False, seed=42)
    split_lock = load_split_lock(REPO_ROOT / "corpus" / "splits.v2.lock.json")
    heldout_ids = {fid for fid, sp in split_lock.splits.items() if sp in ("val", "test")}
    synth_manifest = load_synth_manifest(REPO_ROOT / "synth_corpus" / "manifest.json")

    assert inv.corpus_train_count == 45
    assert inv.synth_corpus_count == len(synth_manifest.species)
    assert inv.abop_example_count >= 20

    all_ids = {s.family_id for s in inv.all_sources}
    assert all_ids.isdisjoint(heldout_ids)

    # Confirm ZERO excluded/2D/abstract/timed ABOP examples leaked in
    example_filenames = {
        s.source_path.name for s in inv.all_sources if s.origin == "abop_example"
    }
    must_exclude = {
        "dragon.rp",
        "hilbert-3d.rp",
        "koch-island.rp",
        "sierpinski.rp",
        "lsystem-1-7.rp",
        "fig1-30a.rp",
        "fig1-31a.rp",
        "fig4-11-cylinder.rp",
        "fig6-3-anabaena.rp",
        "fig6-4-timed-branching.rp",
        "timed-flower-shoot.rp",
        "lsystem-4-1-carex.rp",
        "fig1-24a.rp",
        "stochastic.rp",
    }
    assert example_filenames.isdisjoint(must_exclude)
    assert example_filenames.isdisjoint(EXCLUDED_ABOP_EXAMPLES)

    # Confirm representative 3D botanical non-timed examples are included with base_dir="examples"
    for expected in (
        "fig2-8a.rp",
        "fig3-5-capsella.rp",
        "fig4-4-sunflower.rp",
        "query-crown-tree.rp",
    ):
        assert expected in example_filenames
    for s in inv.all_sources:
        if s.origin == "abop_example":
            assert s.base_dir == "examples"

    # Confirm internal sft_dev split is deterministic and 100% disjoint from train_sources
    train_ids = {s.family_id for s in inv.train_sources}
    dev_ids = {s.family_id for s in inv.dev_sources}
    assert train_ids.isdisjoint(dev_ids)
    assert len(dev_ids) >= 10
    assert sum(1 for s in inv.dev_sources if s.origin == "corpus_train") == 3

    inv_repeat = load_training_sources(REPO_ROOT, ablation_45_only=False, seed=42)
    assert [s.family_id for s in inv.dev_sources] == [s.family_id for s in inv_repeat.dev_sources]


def test_source_inventory_ablation_45_only() -> None:
    inv = load_training_sources(REPO_ROOT, ablation_45_only=True, seed=42)
    assert inv.ablation_45_only is True
    assert inv.corpus_train_count == 45
    assert inv.synth_corpus_count == 0
    assert inv.abop_example_count == 0
    assert all(s.origin == "corpus_train" for s in inv.all_sources)
    assert len(inv.train_sources) + len(inv.dev_sources) == 45
    assert len(inv.dev_sources) == 3


def test_is_eligible_abop_example_auto_filters_timed_and_2d() -> None:
    assert not is_eligible_abop_example("custom-2d.rp", "axiom: F;\nF -> F + F - F;\n")
    assert not is_eligible_abop_example(
        "custom-timed.rp", "settings { time = 2.0; }\naxiom: A;\nA at 1 -> F &(20) A;\n"
    )
    assert is_eligible_abop_example(
        "custom-3d-tree.rp", "axiom: F;\nF -> F [ +(25) /(137.5) &(15) F ];\n"
    )


# ---------------------------------------------------------------------------
# 2. Strict Two-Level Leakage & Integrity Gate tests (`validate.py`)
# ---------------------------------------------------------------------------


def test_synth_validate_clean_baseline_passes(tmp_path: Path) -> None:
    pack = _pack_v2()
    # Include a Critique <ACCEPT/> turn with an image to verify accept + image both pass
    img_path = tmp_path / "images" / "crit_turn1.png"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    img_path.write_bytes(_tiny_png_bytes())

    crit_rec = _make_clean_sft_record(
        record_id="synth_critique_000001",
        task_kind="critique",
        family_ids=["conifer_sugar_pine"],
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [
                    {
                        "type": "text",
                        "text": build_generate_user_prompt("Create a tall sugar pine conifer."),
                    }
                ],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Created conifer.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [
                    {
                        "type": "text",
                        "text": build_critique_user_prompt(
                            instruction="Create a tall sugar pine conifer.",
                            current_source=CLEAN_RP_A,
                            stats_summary="- Geometry: height=4.0, crown_width=2.5",
                            has_image=True,
                        ),
                    },
                    {"type": "image", "path": "images/crit_turn1.png"},
                ],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [
                    {
                        "type": "text",
                        "text": (
                            "Telemetry and contact sheet confirm height=4.0 and 0 warnings.\n"
                            "<ACCEPT/>"
                        ),
                    }
                ],
            },
        ],
    )

    ds = _write_dataset(
        tmp_path,
        train=[_make_clean_sft_record(record_id="synth_gen_000001"), crit_rec],
        sft_dev=[
            _make_clean_sft_record(
                record_id="sftdev_gen_000001", family_ids=["broadleaf_crowned_maple"]
            )
        ],
        grpo=[_make_clean_grpo_record(record_id="grpo_param_000001")],
    )
    report = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert report.ok, f"unexpected errors: {report.errors}"
    assert report.train_count == 2
    assert report.sft_dev_count == 1
    assert report.grpo_count == 1

    # Verify CLI returns exit 0
    assert cli_main(["synth-validate", str(ds), "--repo-root", str(REPO_ROOT), "--json"]) == 0


def test_synth_validate_rejects_missing_provenance(tmp_path: Path) -> None:
    rec = _make_clean_sft_record()
    del rec["provenance"]
    ds = _write_dataset(tmp_path, train=[rec])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("provenance" in e for e in rep.errors)
    assert cli_main(["synth-validate", str(ds), "--repo-root", str(REPO_ROOT)]) == 1


@pytest.mark.parametrize("bad_fid", ["conifer_drooping_larch", "broadleaf_orchard_apple"])
def test_synth_validate_rejects_val_and_test_family_ids(tmp_path: Path, bad_fid: str) -> None:
    rec = _make_clean_sft_record(family_ids=[bad_fid])
    ds = _write_dataset(tmp_path, train=[rec])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("held-out" in e for e in rep.errors)


def test_synth_validate_rejects_benchmarks_v2_path_and_starter_hash(tmp_path: Path) -> None:
    starters_lock = json.loads((REPO_ROOT / "benchmarks/v2/starters.lock.json").read_text("utf-8"))
    leaked_sha = next(iter(starters_lock["starters"].values()))["sha256"]

    rec_path = _make_clean_sft_record(
        record_id="r_path",
        provenance_override={
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "source_path": "benchmarks/v2/starters/full/hero_oak_starter.rp",
            "mutation_ops": [],
            "seed": 0,
        },
    )
    rec_hash = _make_clean_sft_record(
        record_id="r_hash",
        provenance_override={
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "starter_sha256": leaked_sha,
            "mutation_ops": [],
            "seed": 0,
        },
    )
    ds = _write_dataset(tmp_path, train=[rec_path, rec_hash])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("benchmarks/v2" in e for e in rep.errors)
    assert any("SHA-256" in e for e in rep.errors)


def test_synth_validate_rejects_cmaes_target_hash(tmp_path: Path) -> None:
    cmaes_val = json.loads(
        (REPO_ROOT / "benchmarks/v2/cmaes/targets.val.v2.json").read_text("utf-8")
    )
    leaked_sha = cmaes_val["targets"][0]["starter_sha256"]
    rec = _make_clean_sft_record(
        provenance_override={
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "note_hash": leaked_sha,
            "mutation_ops": [],
            "seed": 0,
        }
    )
    ds = _write_dataset(tmp_path, train=[rec])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("SHA-256" in e for e in rep.errors)


def test_synth_validate_rejects_exact_sha_leak_in_user_and_assistant(tmp_path: Path) -> None:
    heldout_src = (
        REPO_ROOT / "benchmarks/v2/starters/full/hero_oak_starter.rp"
    ).read_text(encoding="utf-8")
    pack = _pack_v2()

    rec_user = _make_clean_sft_record(
        record_id="leak_user",
        task_kind="param_edit",
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [
                    {"type": "text", "text": build_edit_user_prompt(heldout_src, "Widen crown.")}
                ],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Updated.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
        ],
    )
    rec_asst = _make_clean_sft_record(
        record_id="leak_asst",
        task_kind="generation",
        assistant_rp=heldout_src,
    )
    ds = _write_dataset(tmp_path, train=[rec_user, rec_asst])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("leak_user" in e and "SHA-256" in e for e in rep.errors)
    assert any("leak_asst" in e and "SHA-256" in e for e in rep.errors)


def test_synth_validate_rejects_structural_similarity_ge_072(tmp_path: Path) -> None:
    # Perturb comments & whitespace of a held-out val file so SHA-256 differs,
    # while normalized rule tokens still score ~1.00 >= 0.72!
    val_src = (
        REPO_ROOT / "corpus/archetypes/conifer_drooping_larch.rp"
    ).read_text(encoding="utf-8")
    disguised = "(* disguised copy with different hash *)\n" + val_src.replace("0.5", "0.51")

    rec = _make_clean_sft_record(record_id="sim_leak", assistant_rp=disguised)
    ds = _write_dataset(tmp_path, train=[rec])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("structural similarity" in e and "0.72" in e for e in rep.errors)


@pytest.mark.parametrize("banned_word", ["ginkgo", "hydrangea", "joshua", "azalea", "baobab"])
def test_synth_validate_rejects_banned_generation_subjects(
    tmp_path: Path, banned_word: str
) -> None:
    rec = _make_clean_sft_record(
        record_id=f"gen_{banned_word}",
        task_kind="generation",
        instruction=f"Create a lush 3D {banned_word} plant with broad foliage.",
    )
    ds = _write_dataset(tmp_path, train=[rec])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("banned token" in e for e in rep.errors)


def test_synth_validate_rejects_verbatim_benchmark_instruction(tmp_path: Path) -> None:
    tasks = json.loads((REPO_ROOT / "benchmarks/v2/tasks.json").read_text("utf-8"))
    verbatim = tasks["tasks"][0]["instruction"]
    rec = _make_clean_sft_record(
        record_id="verbatim_leak",
        task_kind="param_edit",
        instruction=verbatim,
    )
    ds = _write_dataset(tmp_path, train=[rec])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("verbatim benchmark instruction" in e for e in rep.errors)


def test_synth_validate_rejects_loss_masking_and_extractor_violations(tmp_path: Path) -> None:
    pack = _pack_v2()

    # 1. train=True on user turn
    r_user_train = _make_clean_sft_record(record_id="user_train")
    r_user_train["messages"][1]["train"] = True

    # 2. zero train=True turns
    r_zero_train = _make_clean_sft_record(record_id="zero_train")
    r_zero_train["messages"][2]["train"] = False

    # 3. extractor failure on train=True draft turn (no code block)
    r_bad_ext = _make_clean_sft_record(record_id="bad_ext")
    r_bad_ext["messages"][2]["parts"][0]["text"] = "No code block here.\n<ACCEPT/>"

    # 4. broken Turn 1 of repair with train=True
    r_repair_unmasked = _make_clean_sft_record(
        record_id="repair_unmasked",
        task_kind="repair",
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [{"type": "text", "text": build_generate_user_prompt("Create conifer.")}],
            },
            {
                "role": "assistant",
                "train": True,  # VIOLATION: broken draft must be train=false!
                "parts": [{"type": "text", "text": f"Draft.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [
                    {
                        "type": "text",
                        "text": build_repair_user_prompt(
                            attempt_source=CLEAN_RP_A,
                            status="compile_error",
                            diagnostics=["<inline>:1:1: error RP0005"],
                        ),
                    }
                ],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Fixed.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
        ],
    )

    ds = _write_dataset(
        tmp_path, train=[r_user_train, r_zero_train, r_bad_ext, r_repair_unmasked]
    )
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("user_train" in e and "train=false" in e for e in rep.errors)
    assert any("zero_train" in e and "at least one assistant turn" in e for e in rep.errors)
    assert any("bad_ext" in e and "extractor failed" in e for e in rep.errors)
    assert any("repair_unmasked" in e and "before Repair" in e for e in rep.errors)


def test_synth_validate_rejects_token_overflows(tmp_path: Path) -> None:
    # 1. assistant_trained > 3,500 (~14,000 chars -> ~4,000 tokens)
    huge_asst_rp = CLEAN_RP_A + ("(* pad *) " * 1400) + "\n"
    r_asst_over = _make_clean_sft_record(record_id="asst_over", assistant_rp=huge_asst_rp)

    # 2. total > 11,500 via massive user message
    r_total_over = _make_clean_sft_record(record_id="total_over")
    r_total_over["messages"][1]["parts"][0]["text"] += "\n" + ("word " * 7000)

    # 3. GRPO prompt > 7,800
    g_over = _make_clean_grpo_record(record_id="grpo_over")
    g_over["prompt_messages"][1]["parts"][0]["text"] += "\n" + ("word " * 5000)

    ds = _write_dataset(tmp_path, train=[r_asst_over, r_total_over], grpo=[g_over])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("asst_over" in e and "3500" in e for e in rep.errors)
    assert any("total_over" in e and "11500" in e for e in rep.errors)
    assert any("grpo_over" in e and "7800" in e for e in rep.errors)


def test_synth_validate_rejects_grpo_silhouette_and_images(tmp_path: Path) -> None:
    g_sil = _make_clean_grpo_record(
        record_id="grpo_sil",
        assertions=[
            {"kind": "silhouette_width_ratio_vs_starter", "min_ratio": 1.2, "role": "target"},
            {"kind": "edit_preservation", "role": "preservation"},
        ],
    )
    g_img = _make_clean_grpo_record(record_id="grpo_img")
    g_img["prompt_messages"][1]["parts"].append({"type": "image", "path": "images/x.png"})

    ds = _write_dataset(tmp_path, train=[_make_clean_sft_record()], grpo=[g_sil, g_img])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("grpo_sil" in e and "silhouette_width_ratio_vs_starter" in e for e in rep.errors)
    assert any("grpo_img" in e and "text-only" in e for e in rep.errors)


def test_synth_validate_rejects_corpus_train_gen_cap_and_missing_image_and_dev_overlap(
    tmp_path: Path,
) -> None:
    # 13 generation records for the same corpus_train family (> 12 cap!)
    gen_records = [
        _make_clean_sft_record(
            record_id=f"gen_cap_{i:02d}",
            task_kind="generation",
            family_ids=["conifer_layered_cedar"],
        )
        for i in range(CORPUS_TRAIN_GEN_CAP + 1)
    ]
    # Attach missing image on record 0
    gen_records[0]["messages"][1]["parts"].append({"type": "image", "path": "images/missing.png"})

    # Put the SAME family into sft_dev.jsonl to test train/sft_dev overlap rejection
    dev_overlap = _make_clean_sft_record(
        record_id="dev_overlap_01",
        task_kind="param_edit",
        family_ids=["conifer_layered_cedar"],
    )

    ds = _write_dataset(tmp_path, train=gen_records, sft_dev=[dev_overlap])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("anti-memorization cap exceeded" in e for e in rep.errors)
    assert any("missing image file" in e for e in rep.errors)
    assert any("sft_dev topology leakage" in e for e in rep.errors)


def test_caption_overrides_loader(tmp_path: Path) -> None:
    cap_path = tmp_path / "captions.json"
    cap_path.write_text(
        json.dumps(
            {
                "k1": "Natural botanical instruction.",
                "k2": {
                    "instruction": "Widen the spruce crown naturally.",
                    "assistant_rationale": "Updated spread_ang to widen crown.",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = load_caption_overrides(cap_path)
    assert loaded["k1"].instruction == "Natural botanical instruction."
    assert loaded["k2"].assistant_rationale == "Updated spread_ang to widen crown."


# ---------------------------------------------------------------------------
# 3. End-to-end live-CLI build + validate + ml/training/dataset.py round-trip
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.skipif(not _has_live_cli(), reason="rubberplant CLI binary not built")
def test_end_to_end_mini_build_validate_and_training_loader_roundtrip(tmp_path: Path) -> None:
    out_dir = tmp_path / "mini_ds"
    cfg = SynthBuildConfig(
        out_dir=out_dir,
        seed=123,
        target_sft=25,
        target_grpo=9,
        target_sft_dev=5,
        ablation_45_only=False,
        workers=2,
        render=False,
        repo_root=REPO_ROOT,
    )
    report = build_synth_dataset(cfg)

    assert report.train_count >= 20
    assert report.sft_dev_count >= 4
    assert report.grpo_count >= 6
    assert report.images_written == 0

    # Confirm all 5 SFT slices & all 3 GRPO categories are represented
    for slice_name in ("param_edit", "struct_edit", "generation", "repair", "critique"):
        assert report.train_slice_counts.get(slice_name, 0) >= 1, (
            f"missing slice {slice_name}: {report.train_slice_counts}"
        )
    for cat in ("param_edit", "struct_edit", "generation"):
        assert report.grpo_category_counts.get(cat, 0) >= 1, (
            f"missing GRPO category {cat}: {report.grpo_category_counts}"
        )

    # Confirm LF UTF-8 without BOM on all written files
    for fname in ("train.jsonl", "sft_dev.jsonl", "grpo_train.jsonl", "build_manifest.json"):
        raw = (out_dir / fname).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{fname} has BOM"
        assert b"\r" not in raw, f"{fname} has CR/CRLF"

    # 1. Strict `synth-validate` gate must PASS with 0 errors!
    val_rep = validate_synth_dataset(out_dir, repo_root=REPO_ROOT)
    assert val_rep.ok, f"synth-validate failed: {val_rep.errors}"
    assert val_rep.train_count == report.train_count
    assert val_rep.sft_dev_count == report.sft_dev_count
    assert val_rep.grpo_count == report.grpo_count

    # 2. Cross-validate directly against `ml/training/dataset.py` frozen §5.3 loaders!
    train_sft = load_sft_jsonl(
        out_dir / "train.jsonl", verify_prompt_pack=True, repo_root=REPO_ROOT
    )
    dev_sft = load_sft_jsonl(
        out_dir / "sft_dev.jsonl", verify_prompt_pack=True, repo_root=REPO_ROOT
    )
    grpo_recs = load_grpo_jsonl(
        out_dir / "grpo_train.jsonl", verify_prompt_pack=True, repo_root=REPO_ROOT
    )
    assert len(train_sft) == report.train_count
    assert len(dev_sft) == report.sft_dev_count
    assert len(grpo_recs) == report.grpo_count

    # Verify repair records mask Turn 1 (train=False) and train Turn 2 (train=True)
    repair_recs = [r for r in train_sft if r.task_kind == "repair"]
    assert repair_recs
    for r in repair_recs:
        assert len(r.messages) == 5
        assert r.messages[2].role == "assistant" and r.messages[2].train is False
        assert r.messages[4].role == "assistant" and r.messages[4].train is True

    # Verify critique records include BOTH <ACCEPT/> and refine turns
    crit_recs = [r for r in train_sft if r.task_kind == "critique"]
    assert len(crit_recs) >= 2
    has_accept = any(
        any("<ACCEPT/>" in p.text for p in r.messages[-1].parts if p.type == "text")
        and r.messages[2].train is True
        for r in crit_recs
    )
    has_refine = any(
        r.messages[2].train is False and r.messages[-1].train is True
        for r in crit_recs
    )
    assert has_accept, "expected at least one Critique <ACCEPT/> record"
    assert has_refine, "expected at least one Critique refine record"

    # Verify determinism: re-running with the same seed yields byte-identical train.jsonl
    out_dir_2 = tmp_path / "mini_ds_repeat"
    cfg2 = SynthBuildConfig(
        out_dir=out_dir_2,
        seed=123,
        target_sft=25,
        target_grpo=9,
        target_sft_dev=5,
        ablation_45_only=False,
        workers=2,
        render=False,
        repo_root=REPO_ROOT,
    )
    build_synth_dataset(cfg2)
    assert (out_dir / "train.jsonl").read_text("utf-8") == (out_dir_2 / "train.jsonl").read_text(
        "utf-8"
    )
    assert (out_dir / "grpo_train.jsonl").read_text("utf-8") == (
        out_dir_2 / "grpo_train.jsonl"
    ).read_text("utf-8")

    # 3. Cross-check GRPO records directly against live `ml/training/grpo_reward.py` engine
    edit_grpo = [g for g in grpo_recs if g.starter_source is not None]
    assert edit_grpo
    sample_grpo = edit_grpo[0]
    with GrpoRewardEngine(
        repo_root=REPO_ROOT, base_dir=REPO_ROOT / "examples", workers=1
    ) as reward_engine:
        noop_completion = f"Unchanged attempt.\n\n```rp\n{sample_grpo.starter_source}\n```"
        scores = reward_engine.score_batch([(sample_grpo, noop_completion)])
        assert len(scores) == 1
        assert scores[0].reward <= 0.0, f"expected starter no-op penalty, got {scores[0]}"


@pytest.mark.integration
@pytest.mark.skipif(not _has_live_cli(), reason="rubberplant CLI binary not built")
def test_end_to_end_mock_image_rendering_and_loss_masking(tmp_path: Path) -> None:
    png_bytes = _tiny_png_bytes()
    out_dir = tmp_path / "mini_img_ds"

    cfg = SynthBuildConfig(
        out_dir=out_dir,
        seed=77,
        target_sft=15,
        target_grpo=6,
        target_sft_dev=5,
        ablation_45_only=False,
        workers=2,
        render=True,
        repo_root=REPO_ROOT,
    )
    report = build_synth_dataset(
        cfg,
        render_fn=lambda _src, _bdir, _seed, _sz: png_bytes,
    )
    assert report.images_written > 0
    assert (out_dir / "images").is_dir()

    val_rep = validate_synth_dataset(out_dir, repo_root=REPO_ROOT)
    assert val_rep.ok, f"synth-validate failed on rendered dataset: {val_rep.errors}"

    sft_recs = load_sft_jsonl(out_dir / "train.jsonl", verify_prompt_pack=True, repo_root=REPO_ROOT)
    img_paths = [
        p.path
        for rec in sft_recs
        for msg in rec.messages
        for p in msg.parts
        if p.type == "image"
    ]
    assert img_paths, "expected rendered ImagePartSpec attachments in train.jsonl"
    for rel in img_paths:
        assert resolve_image_path(rel, out_dir).is_file()

    # Cross-check exact per-message loss masking with ml/training's DeterministicMockProcessor!
    proc = DeterministicMockProcessor()
    mask_reports = verify_loss_masking(sft_recs[:6], proc, dataset_dir=out_dir)
    assert len(mask_reports) == min(6, len(sft_recs))
    assert all(mr.unmasked_tokens > 0 and mr.masked_tokens > 0 for mr in mask_reports)


@pytest.mark.integration
@pytest.mark.skipif(not _has_live_cli(), reason="rubberplant CLI binary not built")
def test_end_to_end_ablation_45_only_and_cli_subcommands(tmp_path: Path) -> None:
    out_dir = tmp_path / "ablation_45"
    rc = cli_main(
        [
            "synth-build",
            "--out-dir",
            str(out_dir),
            "--seed",
            "99",
            "--target-sft",
            "15",
            "--target-grpo",
            "6",
            "--ablation-45-only",
            "--workers",
            "2",
            "--no-render",
            "--json",
        ]
    )
    assert rc == 0

    manifest = json.loads((out_dir / "build_manifest.json").read_text("utf-8"))
    assert manifest["ablation_45_only"] is True
    assert set(manifest["origin_counts"].keys()) == {"corpus_train"}

    rc_val = cli_main(["synth-validate", str(out_dir), "--repo-root", str(REPO_ROOT), "--json"])
    assert rc_val == 0


def test_synth_validate_rejects_unfenced_leak_wrong_sha_traversal_and_smoke_instr(
    tmp_path: Path,
) -> None:
    pack = _pack_v2()
    heldout_src = (
        REPO_ROOT / "benchmarks/v2/starters/full/hero_oak_starter.rp"
    ).read_text("utf-8")

    # 1. Unfenced `.rp` leak in assistant turn (even without ```rp fence)
    rec_unfenced = _make_clean_sft_record(
        record_id="unfenced_leak",
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [{"type": "text", "text": build_generate_user_prompt("Build a pine.")}],
            },
            {
                "role": "assistant",
                "train": False,
                "parts": [{"type": "text", "text": heldout_src}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [
                    {
                        "type": "text",
                        "text": build_repair_user_prompt(
                            attempt_source=CLEAN_RP_A,
                            status="extract_error",
                            diagnostics=["missing fence"],
                        ),
                    }
                ],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Fixed.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
        ],
    )
    ds1 = _write_dataset(tmp_path / "unfenced", train=[rec_unfenced])
    rep1 = validate_synth_dataset(ds1, repo_root=REPO_ROOT)
    assert not rep1.ok
    assert any("Level-2 leak" in e for e in rep1.errors)

    # 2. Wrong prompt_pack_sha256
    rec_sha = _make_clean_sft_record(record_id="bad_sha", prompt_pack_sha256="0" * 64)
    ds2 = _write_dataset(tmp_path / "bad_sha", train=[rec_sha])
    rep2 = validate_synth_dataset(ds2, repo_root=REPO_ROOT)
    assert not rep2.ok
    assert any("prompt_pack_sha256" in e for e in rep2.errors)

    # 3. Relative image path traversal escaping dataset_dir
    escape_png = tmp_path / "escape.png"
    escape_png.write_bytes(_tiny_png_bytes())
    rec_trav = _make_clean_sft_record(record_id="img_traversal")
    rec_trav["messages"][1]["parts"].append({"type": "image", "path": "../escape.png"})
    ds3 = _write_dataset(tmp_path / "trav", train=[rec_trav])
    rep3 = validate_synth_dataset(ds3, repo_root=REPO_ROOT)
    assert not rep3.ok
    assert any("escapes dataset_dir" in e for e in rep3.errors)

    # 4. System turn train=True
    rec_sys = _make_clean_sft_record(record_id="sys_train")
    rec_sys["messages"][0]["train"] = True
    ds4 = _write_dataset(tmp_path / "sys_train", train=[rec_sys])
    rep4 = validate_synth_dataset(ds4, repo_root=REPO_ROOT)
    assert not rep4.ok
    assert any("'system' turn must have train=false" in e for e in rep4.errors)

    # 5. Verbatim instruction from smoke.json & gen_unseen.json
    for bench_fname in ("smoke.json", "gen_unseen.json"):
        suite = json.loads((REPO_ROOT / "benchmarks" / "v2" / bench_fname).read_text("utf-8"))
        instr = suite["tasks"][0]["instruction"]
        rec_v = _make_clean_sft_record(
            record_id=f"verb_{bench_fname}", task_kind="param_edit", instruction=instr
        )
        ds_v = _write_dataset(tmp_path / f"verb_{bench_fname}", train=[rec_v])
        rep_v = validate_synth_dataset(ds_v, repo_root=REPO_ROOT)
        assert not rep_v.ok
        assert any("verbatim benchmark instruction" in e for e in rep_v.errors)


def test_extra_repair_traces_filters_leaks_and_ingests_clean_train_trace(tmp_path: Path) -> None:
    pack = _pack_v2()
    gate_ctx = load_heldout_gate_context(REPO_ROOT)
    heldout_src = (
        REPO_ROOT / "benchmarks/v2/starters/full/hero_oak_starter.rp"
    ).read_text("utf-8")
    tasks_suite = json.loads((REPO_ROOT / "benchmarks" / "v2" / "tasks.json").read_text("utf-8"))
    bench_instr = tasks_suite["tasks"][0]["instruction"]

    traces_path = tmp_path / "extra_repairs.jsonl"
    traces = [
        # 1. Clean train-only trace -> MUST be accepted
        {
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "instruction": "Build a layered 3D conifer with clean taper.",
            "broken_source": CLEAN_RP_A.replace(";", "", 1),
            "fixed_source": CLEAN_RP_A,
            "status": "compile_error",
            "diagnostics": ["RP0101: expected ';'"],
            "seed": 11,
        },
        # 2. Held-out val family -> MUST be rejected
        {
            "origin": "corpus_train",
            "source_family_ids": ["conifer_drooping_larch"],
            "instruction": "Build a conifer.",
            "broken_source": CLEAN_RP_A.replace(";", "", 1),
            "fixed_source": CLEAN_RP_A,
            "status": "compile_error",
            "diagnostics": ["RP0101: expected ';'"],
            "seed": 12,
        },
        # 3. Held-out starter `.rp` content -> MUST be rejected by Level-2 gate
        {
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "instruction": "Fix this conifer.",
            "broken_source": heldout_src,
            "fixed_source": CLEAN_RP_A,
            "status": "compile_error",
            "diagnostics": ["RP0101: syntax error"],
            "seed": 13,
        },
        # 4. Verbatim benchmark instruction -> MUST be rejected
        {
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "instruction": bench_instr,
            "broken_source": CLEAN_RP_A.replace(";", "", 1),
            "fixed_source": CLEAN_RP_A,
            "status": "compile_error",
            "diagnostics": ["RP0101: expected ';'"],
            "seed": 14,
        },
        # 5. Origin mismatch (claiming synth_corpus for a corpus_train family) -> MUST be rejected
        {
            "origin": "synth_corpus",
            "source_family_ids": ["conifer_layered_cedar"],
            "instruction": "Build a layered 3D conifer.",
            "broken_source": CLEAN_RP_A.replace(";", "", 1),
            "fixed_source": CLEAN_RP_A,
            "status": "compile_error",
            "diagnostics": ["RP0101: expected ';'"],
            "seed": 15,
        },
    ]
    traces_path.write_text(
        "\n".join(json.dumps(t) for t in traces) + "\n", encoding="utf-8", newline="\n"
    )

    drafts = _load_extra_repair_traces(
        traces_path,
        pack=pack,
        allowed_train_family_origins={"conifer_layered_cedar": "corpus_train"},
        banned_tokens=gate_ctx.gen_banned_tokens,
        gate_ctx=gate_ctx,
    )
    assert len(drafts) == 1
    rec = drafts[0].payload
    assert rec["task_kind"] == "repair"
    assert rec["provenance"]["mutation_ops"] == ["RealRepairTrace"]
    assert rec["messages"][2]["train"] is False
    assert rec["messages"][4]["train"] is True
    # Resulting record must pass full synth-validate cleanly!
    rec["id"] = "extra_repair_000001"
    ds = _write_dataset(tmp_path / "extra_ds", train=[rec])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert rep.ok, f"ingested clean repair trace failed synth-validate: {rep.errors}"


# ---------------------------------------------------------------------------
# Adversarial P0 / P1 / P2 regression tests
# ---------------------------------------------------------------------------


def test_p0_1_non_rp_fence_and_unfenced_residual_leak_rejected(tmp_path: Path) -> None:
    pack = _pack_v2()
    heldout_src = (
        REPO_ROOT / "benchmarks/v2/starters/full/hero_oak_starter.rp"
    ).read_text("utf-8")

    # 1. Held-out `.rp` hidden inside non-rp fence tag (```l-system and ```txt)
    for tag in ("l-system", "txt"):
        rec = _make_clean_sft_record(
            record_id=f"fence_{tag}",
            messages=[
                {
                    "role": "system",
                    "train": False,
                    "parts": [{"type": "text", "text": pack.system_prompt}],
                },
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {
                            "type": "text",
                            "text": (
                                "Task: Edit this plant.\n\n"
                                f"```{tag}\n{heldout_src.rstrip()}\n```"
                            ),
                        }
                    ],
                },
                {
                    "role": "assistant",
                    "train": True,
                    "parts": [{"type": "text", "text": f"Edited.\n\n```rp\n{CLEAN_RP_A}```"}],
                },
            ],
        )
        ds = _write_dataset(tmp_path / f"ds_{tag}", train=[rec])
        rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
        assert not rep.ok
        assert any("Level-2 leak" in e for e in rep.errors)

    # 2. Held-out `.rp` hidden in unfenced residual ALONGSIDE a clean ```rp block
    mixed_asst = f"Notes:\n{heldout_src}\n\nClean output:\n```rp\n{CLEAN_RP_A}```"
    rec_mixed = _make_clean_sft_record(
        record_id="unfenced_plus_clean_fence",
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [{"type": "text", "text": build_generate_user_prompt("Build a conifer.")}],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": mixed_asst}],
            },
        ],
    )
    ds_m = _write_dataset(tmp_path / "ds_mixed", train=[rec_mixed])
    rep_m = validate_synth_dataset(ds_m, repo_root=REPO_ROOT)
    assert not rep_m.ok
    assert any("Level-2 leak" in e for e in rep_m.errors)


def test_p0_2_multiparagraph_generation_and_critique_banned_token_rejected(tmp_path: Path) -> None:
    pack = _pack_v2()

    # 1. Multi-paragraph generation prompt with banned token in paragraph 2
    multi_para_instr = (
        "Create a 3D ornamental specimen with layered branches.\n\n"
        "Give it fan-shaped ginkgo foliage and a tall trunk."
    )
    rec_mp = _make_clean_sft_record(
        record_id="gen_para2_ginkgo",
        task_kind="generation",
        instruction=multi_para_instr,
    )
    ds1 = _write_dataset(tmp_path / "mp_gen", train=[rec_mp])
    rep1 = validate_synth_dataset(ds1, repo_root=REPO_ROOT)
    assert not rep1.ok
    assert any("ginkgo" in e for e in rep1.errors)

    # 2. Generation-mode Turn 2 Critique prompt containing banned token in Original instruction
    crit_user = build_critique_user_prompt(
        instruction="Build a broadleaf tree.\n\nStyle it like an ancient baobab.",
        current_source=CLEAN_RP_A,
        stats_summary="height=4.0, crown_width=2.5, warnings=0",
        has_image=False,
    )
    rec_crit = _make_clean_sft_record(
        record_id="gen_crit_baobab",
        task_kind="critique",
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [{"type": "text", "text": build_generate_user_prompt("Build a 3D tree.")}],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Draft.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
            {"role": "user", "train": False, "parts": [{"type": "text", "text": crit_user}]},
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": "Telemetry looks good.\n<ACCEPT/>"}],
            },
        ],
    )
    ds2 = _write_dataset(tmp_path / "crit_gen", train=[rec_crit])
    rep2 = validate_synth_dataset(ds2, repo_root=REPO_ROOT)
    assert not rep2.ok
    assert any("baobab" in e for e in rep2.errors)


def test_p0_3_provenance_loopholes_rejected(tmp_path: Path) -> None:
    starters_lock = json.loads((REPO_ROOT / "benchmarks/v2/starters.lock.json").read_text("utf-8"))
    leaked_sha = next(iter(starters_lock["starters"].values()))["sha256"]

    # 1. Path separator / traversal in source_family_ids
    r_sep = _make_clean_sft_record(
        record_id="prov_sep",
        provenance_override={
            "origin": "synth_corpus",
            "source_family_ids": ["../conifer_layered_cedar"],
            "mutation_ops": [],
            "seed": 0,
        },
    )
    # 2. Uppercase held-out SHA-256
    r_upper = _make_clean_sft_record(
        record_id="prov_upper_sha",
        provenance_override={
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "note": leaked_sha.upper(),
            "mutation_ops": [],
            "seed": 0,
        },
    )
    # 3. `sha256:`-prefixed held-out hash
    r_pref = _make_clean_sft_record(
        record_id="prov_pref_sha",
        provenance_override={
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "digest": f"sha256:{leaked_sha}",
            "mutation_ops": [],
            "seed": 0,
        },
    )
    # 4. Embedded held-out family ID inside path string
    r_emb = _make_clean_sft_record(
        record_id="prov_embedded_id",
        provenance_override={
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "src_path": "corpus/archetypes/conifer_drooping_larch.rp",
            "mutation_ops": [],
            "seed": 0,
        },
    )

    ds = _write_dataset(tmp_path, train=[r_sep, r_upper, r_pref, r_emb])
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("prov_sep" in e and "path separator" in e for e in rep.errors)
    assert any("prov_upper_sha" in e and "SHA-256" in e for e in rep.errors)
    assert any("prov_pref_sha" in e and "SHA-256" in e for e in rep.errors)
    assert any("prov_embedded_id" in e and "conifer_drooping_larch" in e for e in rep.errors)


def test_p1_6_system_prompt_critique_refine_masking_and_grpo_roles(tmp_path: Path) -> None:
    pack = _pack_v2()
    heldout_src = (
        REPO_ROOT / "benchmarks/v2/starters/full/hero_oak_starter.rp"
    ).read_text("utf-8")

    # 1. Modified system prompt text in SFT (also containing a hidden held-out `.rp`!)
    r_bad_sys = _make_clean_sft_record(record_id="bad_sys_sft")
    r_bad_sys["messages"][0]["parts"][0]["text"] = f"Custom sys:\n```rp\n{heldout_src}```"

    # 2. Repair Turn 1 with train=True when task_kind is NOT "repair"
    r_cross_repair = _make_clean_sft_record(
        record_id="cross_kind_repair",
        task_kind="param_edit",
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [{"type": "text", "text": build_edit_user_prompt(CLEAN_RP_A, "Taller.")}],
            },
            {
                "role": "assistant",
                "train": True,  # VIOLATION: precedes Repair user turn
                "parts": [{"type": "text", "text": f"Attempt.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [
                    {
                        "type": "text",
                        "text": build_repair_user_prompt(
                            attempt_source=CLEAN_RP_A,
                            status="compile_error",
                            diagnostics=["error RP0005"],
                        ),
                    }
                ],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Fixed.\n\n```rp\n{CLEAN_RP_B}```"}],
            },
        ],
    )

    # 3. Critique Refine record with Turn 1 train=True (Turn 2 emits revised code, not <ACCEPT/>)
    crit_prompt = build_critique_user_prompt(
        instruction="Make the crown wider.",
        current_source=CLEAN_RP_A,
        stats_summary="height=4.0, crown_width=2.0",
        has_image=False,
    )
    r_crit_unmasked = _make_clean_sft_record(
        record_id="crit_refine_t1_unmasked",
        task_kind="critique",
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [{"type": "text", "text": build_generate_user_prompt("Build conifer.")}],
            },
            {
                "role": "assistant",
                "train": True,  # VIOLATION: Turn 2 refines code, so Turn 1 must be train=False
                "parts": [{"type": "text", "text": f"Attempt.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
            {"role": "user", "train": False, "parts": [{"type": "text", "text": crit_prompt}]},
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Refined.\n\n```rp\n{CLEAN_RP_B}```"}],
            },
        ],
    )

    # 4. GRPO with modified system prompt & GRPO with assistant turn in prompt_messages
    g_bad_sys = _make_clean_grpo_record(record_id="grpo_bad_sys")
    g_bad_sys["prompt_messages"][0]["parts"][0]["text"] = "Not Prompt Pack v2"

    g_asst_role = _make_clean_grpo_record(record_id="grpo_asst_role")
    g_asst_role["prompt_messages"].insert(
        1, {"role": "assistant", "parts": [{"type": "text", "text": "Unexpected assistant turn"}]}
    )

    ds = _write_dataset(
        tmp_path,
        train=[r_bad_sys, r_cross_repair, r_crit_unmasked],
        grpo=[g_bad_sys, g_asst_role],
    )
    rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
    assert not rep.ok
    assert any("bad_sys_sft" in e and "system prompt text" in e for e in rep.errors)
    assert any("bad_sys_sft" in e and "Level-2 leak" in e for e in rep.errors)
    assert any("cross_kind_repair" in e and "before Repair" in e for e in rep.errors)
    assert any("crit_refine_t1_unmasked" in e and "Critique refine" in e for e in rep.errors)
    assert any("grpo_bad_sys" in e and "system prompt text" in e for e in rep.errors)
    assert any("grpo_asst_role" in e and "assistant" in e for e in rep.errors)


def test_p1_7_unambiguous_species_plurals_banned_and_zero_train_false_positives(
    tmp_path: Path,
) -> None:
    # 1. Confirm unambiguous plural species tokens are rejected in generation prompts
    for plural_word in ("azaleas", "baobabs", "wisterias", "larches", "junipers"):
        rec = _make_clean_sft_record(
            record_id=f"gen_{plural_word}",
            task_kind="generation",
            instruction=f"Design a grove of sculpted 3D {plural_word}.",
        )
        ds = _write_dataset(tmp_path / plural_word, train=[rec])
        rep = validate_synth_dataset(ds, repo_root=REPO_ROOT)
        assert not rep.ok, f"expected plural {plural_word!r} to be rejected"
        assert any(plural_word in e for e in rep.errors)

    # 2. Confirm ZERO false positives across ALL landed train sources (45 + 165 + examples)
    #    including `weeping_cherry_blossom`'s "small umbels of blossoms"!
    inv = load_training_sources(repo_root=REPO_ROOT, ablation_45_only=False, seed=42)
    ctx = load_heldout_gate_context(REPO_ROOT)
    banned = ctx.gen_banned_tokens | UNSEEN_BENCH_BANNED_TOKENS
    assert "umbels" not in banned
    for src in inv.all_sources:
        cleaned = f"{src.title} {_clean_description(src.description)}"
        hits = find_banned_token_hits(cleaned, banned)
        assert not hits, f"false positive banned token on {src.family_id}: {hits}"


def test_p1_8_and_p1_9_bridge_error_resilience_canonical_dedup_and_no_orphan_pngs(
    tmp_path: Path,
) -> None:
    pack = _pack_v2()
    png_bytes = _tiny_png_bytes()
    bdir = REPO_ROOT / "examples"

    # Two AlphaRenamed variants sharing the SAME canonical pre-rename source -> 1 render call!
    rec1 = _make_clean_sft_record(record_id="", task_kind="param_edit")
    rec2 = _make_clean_sft_record(record_id="", task_kind="param_edit")
    # Overflowing record (> 11,500 tokens with image) -> MUST be skipped BEFORE rendering!
    rec_over = _make_clean_sft_record(record_id="", task_kind="param_edit")
    rec_over["messages"][1]["parts"][0]["text"] += "\n" + ("word " * 7000)
    # Record whose second image fails with BridgeError -> MUST NOT abort build or leave orphan PNG!
    rec_fail = _make_clean_sft_record(record_id="", task_kind="critique")
    rec_fail["messages"].append(
        {"role": "user", "train": False, "parts": [{"type": "text", "text": "Critique:"}]}
    )
    rec_fail["messages"].append(
        {"role": "assistant", "train": True, "parts": [{"type": "text", "text": "Ok.\n<ACCEPT/>"}]}
    )

    drafts = [
        _DraftRecord(
            kind="param_edit",
            payload=rec1,
            pending_images={"starter": (CLEAN_RP_A + "\n(* ren1 *)\n", bdir, 0, CLEAN_RP_A)},
            image_slots_by_msg={1: "starter"},
        ),
        _DraftRecord(
            kind="param_edit",
            payload=rec2,
            pending_images={"starter": (CLEAN_RP_A + "\n(* ren2 *)\n", bdir, 0, CLEAN_RP_A)},
            image_slots_by_msg={1: "starter"},
        ),
        _DraftRecord(
            kind="param_edit",
            payload=rec_over,
            pending_images={"starter": ("(* overflow *)\n" + CLEAN_RP_B, bdir, 0, "OVERFLOW_SRC")},
            image_slots_by_msg={1: "starter"},
        ),
        _DraftRecord(
            kind="critique",
            payload=rec_fail,
            pending_images={
                "starter": ("(* partial_ok *)\n" + CLEAN_RP_B, bdir, 0, "PARTIAL_OK_SRC"),
                "turn1": ("(* trigger_bridge_err *)\n", bdir, 0, "BRIDGE_ERR_SRC"),
            },
            image_slots_by_msg={1: "starter", 3: "turn1"},
        ),
    ]

    render_calls: list[str] = []

    def fake_render(src: str, _bdir: Path, _seed: int, _sz: int) -> bytes | None:
        render_calls.append(src)
        if "trigger_bridge_err" in src:
            raise BridgeError("simulated viewer timeout")
        return png_bytes

    skipped: Counter[str] = Counter()
    final, imgs_written = _assign_ids_and_render_images(
        drafts,
        id_prefix="test",
        out_dir=tmp_path,
        render=True,
        contact_sheet_size=768,
        viewer_pool=None,
        render_fn=fake_render,
        budget=DEFAULT_BUDGET,
        skipped=skipped,
    )
    # 1. Both clean records succeeded and share ONE canonical render call & ONE PNG file
    assert len(final) == 2
    assert imgs_written == 1
    assert not any("overflow" in s for s in render_calls), "overflow record should not render"
    assert sum(1 for s in render_calls if "ren1" in s or "ren2" in s) == 1
    # 2. Failed BridgeError record skipped cleanly & its partial_ok PNG pruned (ZERO orphan PNGs!)
    assert skipped["param_edit:total_token_overflow"] == 1
    assert skipped["critique:render_failed"] == 1
    disk_pngs = sorted((tmp_path / "images").glob("*.png"))
    referenced = {
        p["path"]
        for r in final
        for m in r["messages"]
        for p in m["parts"]
        if p["type"] == "image"
    }
    assert len(disk_pngs) == len(referenced) == 1
    assert pack.sha256 == final[0]["prompt_pack_sha256"]


def test_p1_10_and_p2_polish_bounds_accept_line_per_turn_cap_and_cmaes_fail_closed(
    tmp_path: Path,
) -> None:
    # 1. P1-10: generation instruction explicitly states EVERY asserted height/aspect bound
    inv = load_training_sources(repo_root=REPO_ROOT, ablation_45_only=True, seed=42)
    arch = inv.train_sources[0]
    fake_stats = {
        "geometry": {
            "height": 4.0,
            "crown_width": 2.4,
            "aspect_ratio": 1.67,
            "total_primitives": 120,
            "segment_count": 80,
            "polygon_count": 40,
            "gc_count": 0,
            "max_branch_order": 3,
            "width_max": 0.2,
            "bbox": {"min": [-1.2, 0.0, -1.2], "max": [1.2, 4.0, 1.2], "extent": [2.4, 4.0, 2.4]},
        }
    }
    instr, assertions = build_generation_instruction_and_assertions(
        arch, fake_stats, CLEAN_RP_A, random.Random(7)
    )
    h_spec = next(a for a in assertions if a.get("metric") == "geometry.height")
    ar_spec = next(a for a in assertions if a.get("metric") == "geometry.aspect_ratio")
    assert str(h_spec["max"]) in instr, f"height max missing from prompt: {instr}"
    assert str(ar_spec["min"]) in instr and str(ar_spec["max"]) in instr, (
        f"aspect_ratio range missing from prompt: {instr}"
    )

    # 2. P2-13: Critique accept override with inline `<ACCEPT/>` gets standalone final line
    acc = build_critique_accept_turn(
        fake_stats,
        rng=random.Random(1),
        override=CaptionOverride(critique_rationale="Looks great <ACCEPT/>"),
    )
    assert acc.splitlines()[-1].strip() == "<ACCEPT/>"
    assert len(acc.splitlines()) == 2

    # 3. P2-11: Per-turn <= 3,500 check permits valid Critique Accept whose 2-turn sum > 3,500
    pack = _pack_v2()
    # Turn 1 ~3,300 tokens (<= 3,500), Turn 2 ~350 tokens (<= 3,500), sum ~3,650 (> 3,500)
    t1_rp = CLEAN_RP_A + ("(* ok *) " * 1250) + "\n"
    t2_acc = ("Verified clean proportions. " * 40) + "\n<ACCEPT/>"
    crit_u = build_critique_user_prompt(
        instruction="Build a 3D conifer.",
        current_source=CLEAN_RP_A,
        stats_summary="height=4.0, warnings=0",
        has_image=False,
    )
    rec_pt = _make_clean_sft_record(
        record_id="per_turn_cap_ok",
        task_kind="critique",
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [{"type": "text", "text": build_generate_user_prompt("Build a conifer.")}],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Built.\n\n```rp\n{t1_rp}```"}],
            },
            {"role": "user", "train": False, "parts": [{"type": "text", "text": crit_u}]},
            {"role": "assistant", "train": True, "parts": [{"type": "text", "text": t2_acc}]},
        ],
    )
    ds_pt = _write_dataset(tmp_path / "per_turn_ok", train=[rec_pt])
    rep_pt = validate_synth_dataset(ds_pt, repo_root=REPO_ROOT)
    assert rep_pt.ok, f"expected per-turn <= 3500 Critique Accept to pass, got {rep_pt.errors}"

    # 4. P2-14: Missing CMA-ES targets.{val,test}.v2.json fails closed in load_errors
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "benchmarks" / "v2" / "cmaes").mkdir(parents=True)
    shutil.copy(
        REPO_ROOT / "benchmarks/v2/starters.lock.json",
        fake_repo / "benchmarks/v2/starters.lock.json",
    )
    ctx_missing = load_heldout_gate_context(fake_repo)
    assert any("missing CMA-ES target file" in e for e in ctx_missing.load_errors)


@pytest.mark.integration
@pytest.mark.skipif(not _has_live_cli(), reason="rubberplant CLI binary not built")
def test_p0_4_and_p0_5_critique_refine_gc_direction_query_p_and_undershoot() -> None:
    pack = _pack_v2()
    ctx = load_heldout_gate_context(REPO_ROOT)
    banned = ctx.gen_banned_tokens | UNSEEN_BENCH_BANNED_TOKENS
    inv = load_training_sources(repo_root=REPO_ROOT, ablation_45_only=False, seed=42)

    # Find `?P` + `weight` and `ContourCup`/`ContourV` candidates in train inventory
    qp_candidates = [
        s for s in inv.train_sources if "?P" in s.source_text and "weight" in s.source_text
    ]
    gc_blade_candidates = [
        s
        for s in inv.train_sources
        if ("ContourCup" in s.source_text or "ContourV" in s.source_text)
        and "{ ." not in s.source_text
    ]
    assert qp_candidates and gc_blade_candidates
    param_arch = next(s for s in inv.train_sources if s.bounds_list)

    with CliWorker(repo_root=REPO_ROOT, timeout_s=15.0) as worker:
        # Pick a `?P` + `weight` species where `struct_strip_query_p` actually applies
        qp_arch = next(
            cand
            for cand in qp_candidates
            if worker.mutate(cand.source_text, "struct_strip_query_p", seed=1).ok
        )
        # Pick a normal-length species whose `struct_poly_gc_swap` runs `gc_to_poly`
        # (and fits the 11,500-token 2-turn Critique budget without AlphaRename).
        gc_blade_arch = gc_blade_candidates[0]
        for cand in sorted(gc_blade_candidates, key=lambda c: len(c.source_text)):
            probe = worker.mutate(cand.source_text, "struct_poly_gc_swap", seed=1)
            if probe.ok and probe.metadata.get("swap_direction") == "gc_to_poly":
                gc_blade_arch = cand
                break
        # 1. P0-4a: `?P` Critique Refine must mention `?P` on Turn 1 and NOT say "underdeveloped"
        qp_prep = _prepare_single_source(
            worker, qp_arch, repo_root=REPO_ROOT, budget=DEFAULT_BUDGET
        )
        assert qp_prep is not None
        found_qp = False
        for seed in range(1, 40):
            draft, _ = _build_critique_candidate(
                worker,
                prep=qp_prep,
                want_accept=False,
                job_seed=seed,
                pack=pack,
                repo_root=REPO_ROOT,
                budget=DEFAULT_BUDGET,
                render=False,
                banned_tokens=banned,
                captions={},
            )
            if (
                draft is not None
                and "StructStripQueryP" in draft.payload["provenance"]["mutation_ops"]
            ):
                t1_user = draft.payload["messages"][1]["parts"][0]["text"]
                t2_asst = draft.payload["messages"][4]["parts"][0]["text"]
                assert "?P" in t1_user, f"Turn 1 prompt missing ?P: {t1_user}"
                assert "underdeveloped" not in t2_asst.lower(), (
                    f"?P Critique Refine must not say 'underdeveloped': {t2_asst[:200]}"
                )
                found_qp = True
                break
        assert found_qp, "expected to construct at least one StructStripQueryP Critique Refine"

        # 2. P0-4b: `gc_to_poly` Critique Refine must upgrade polygons -> sculpted GC (gc2 > gc1)
        gc_prep = _prepare_single_source(
            worker, gc_blade_arch, repo_root=REPO_ROOT, budget=DEFAULT_BUDGET
        )
        assert gc_prep is not None
        found_gc = False
        for seed in range(1, 60):
            draft, _ = _build_critique_candidate(
                worker,
                prep=gc_prep,
                want_accept=False,
                job_seed=seed,
                pack=pack,
                repo_root=REPO_ROOT,
                budget=DEFAULT_BUDGET,
                render=False,
                banned_tokens=banned,
                captions={},
            )
            if (
                draft is not None
                and "StructPolyGcSwap" in draft.payload["provenance"]["mutation_ops"]
            ):
                t1_rp = extract_all_rp_blocks(draft.payload["messages"][2]["parts"][0]["text"])[0]
                t2_rp = extract_all_rp_blocks(draft.payload["messages"][4]["parts"][0]["text"])[0]
                bdir = (REPO_ROOT / gc_blade_arch.base_dir).resolve()
                s1 = worker.stats(source=t1_rp, base_dir=bdir, args=["--seed", "0"]).json_stdout()
                s2 = worker.stats(source=t2_rp, base_dir=bdir, args=["--seed", "0"]).json_stdout()
                assert s2["geometry"]["gc_count"] > s1["geometry"]["gc_count"], (
                    "Critique Refine inverted gc_to_poly direction!"
                )
                found_gc = True
                break
        assert found_gc, "expected to construct at least one StructPolyGcSwap Critique Refine"

        # 3. P0-5: Strategy A (`param_undershoot`) never emits mixed gen/edit turns
        p_prep = _prepare_single_source(
            worker, param_arch, repo_root=REPO_ROOT, budget=DEFAULT_BUDGET
        )
        assert p_prep is not None
        found_param = False
        for seed in range(1, 60):
            draft, _ = _build_critique_candidate(
                worker,
                prep=p_prep,
                want_accept=False,
                job_seed=seed,
                pack=pack,
                repo_root=REPO_ROOT,
                budget=DEFAULT_BUDGET,
                render=False,
                banned_tokens=banned,
                captions={},
            )
            if draft is not None and any(
                op.startswith("ParamLet") for op in draft.payload["provenance"]["mutation_ops"]
            ):
                t1_user = draft.payload["messages"][1]["parts"][0]["text"]
                t2_asst = draft.payload["messages"][4]["parts"][0]["text"]
                assert t1_user.startswith("Task: Edit the `.rp` L-system"), (
                    "param_undershoot must keep edit Turn 1 (never convert to generation)"
                )
                assert "under-shot" in t2_asst
                # Verify overflow skips cleanly instead of dropping starter context!
                oversized_pack = dc_replace(
                    pack, system_prompt=pack.system_prompt + (" pad" * 7500)
                )
                ov_draft, ov_reason = _build_critique_candidate(
                    worker,
                    prep=p_prep,
                    want_accept=False,
                    job_seed=seed,
                    pack=oversized_pack,
                    repo_root=REPO_ROOT,
                    budget=DEFAULT_BUDGET,
                    render=False,
                    banned_tokens=banned,
                    captions={},
                )
                assert ov_draft is None and ov_reason == "total_token_overflow"
                found_param = True
                break
        assert found_param, "expected at least one verified Strategy A param_undershoot record"

    # Also confirm build_critique_refine_turn for `gen_query_p_overshoot` directly
    q_turn = build_critique_refine_turn(
        "gen_query_p_overshoot",
        {"geometry": {"min_y": -1.5, "crown_width": 4.2, "total_primitives": 200}},
        {"geometry": {"min_y": 0.0, "crown_width": 2.8, "total_primitives": 140}},
        CLEAN_RP_A,
    )
    assert "underdeveloped" not in q_turn.lower()
    assert "overshoot" in q_turn.lower()


@pytest.mark.integration
@pytest.mark.skipif(not _has_live_cli(), reason="rubberplant CLI binary not built")
def test_codex_extra_repair_verifies_fixed_source_and_rebuild_removes_stale_splits(
    tmp_path: Path,
) -> None:
    """Codex P2 regressions: verify extra_repair fixed_source via CLI and delete stale splits."""
    from collections import Counter

    from rubberplant_ai.bridge.pool import CliWorkerPool

    cli = resolve_cli_binary(repo_root=REPO_ROOT).argv
    pack = _pack_v2()
    gate_ctx = load_heldout_gate_context(REPO_ROOT)

    # 1. Extra repair trace with broken fixed_source (`settings {` unclosed) is rejected via CLI
    traces_path = tmp_path / "verify_extra.jsonl"
    traces = [
        {
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "instruction": "Build a clean conifer.",
            "broken_source": "settings { derivations = 2; }\naxiom: F(1)\n",
            "fixed_source": "settings { derivations = 2;\naxiom: F(1);\n",
            "status": "compile_error",
            "diagnostics": ["RP0002: missing ';'"],
            "seed": 1,
        },
        {
            "origin": "corpus_train",
            "source_family_ids": ["conifer_layered_cedar"],
            "instruction": "Build a clean conifer.",
            "broken_source": CLEAN_RP_A.replace(";", "", 1),
            "fixed_source": CLEAN_RP_A,
            "status": "compile_error",
            "diagnostics": ["RP0002: missing ';'"],
            "seed": 2,
        },
    ]
    traces_path.write_text(
        "\n".join(json.dumps(t) for t in traces) + "\n", encoding="utf-8", newline="\n"
    )
    skipped: Counter[str] = Counter()
    with CliWorkerPool(max_workers=1, binary=cli, timeout_s=15.0) as pool:
        drafts = _load_extra_repair_traces(
            traces_path,
            pack=pack,
            allowed_train_family_origins={"conifer_layered_cedar": "corpus_train"},
            banned_tokens=gate_ctx.gen_banned_tokens,
            gate_ctx=gate_ctx,
            cli_pool=pool,
            repo_root=REPO_ROOT,
            budget=DEFAULT_BUDGET,
            skipped=skipped,
        )
    assert len(drafts) == 1
    assert skipped["extra_repair:invalid_fixed_source"] == 1

    # 2. Rebuilding with target_grpo=0 / target_sft_dev=0 removes stale split files
    out_dir = tmp_path / "stale_rebuild"
    out_dir.mkdir()
    stale_grpo = out_dir / "grpo_train.jsonl"
    stale_dev = out_dir / "sft_dev.jsonl"
    stale_grpo.write_text('{"id":"stale_grpo"}\n', encoding="utf-8", newline="\n")
    stale_dev.write_text('{"id":"stale_dev"}\n', encoding="utf-8", newline="\n")

    cfg = SynthBuildConfig(
        out_dir=out_dir,
        seed=55,
        target_sft=5,
        target_sft_dev=0,
        target_grpo=0,
        ablation_45_only=True,
        workers=1,
        render=False,
        cli_binary=cli,
        repo_root=REPO_ROOT,
    )
    rep = build_synth_dataset(cfg)
    assert rep.train_count >= 1
    assert rep.sft_dev_count == 0
    assert rep.grpo_count == 0
    assert not stale_grpo.exists(), "stale grpo_train.jsonl must be removed when grpo_count == 0"
    assert not stale_dev.exists(), "stale sft_dev.jsonl must be removed when sft_dev_count == 0"
    val_rep = validate_synth_dataset(out_dir, repo_root=REPO_ROOT)
    assert val_rep.ok, val_rep.errors


def test_option_a_draft_prose_no_fabricated_stats_and_critique_diversity() -> None:
    """Option A: Draft/repair prose never fabricates post-compile stats; critique accepts vary."""
    from rubberplant_ai.synth.captions import (
        build_generation_assistant_turn,
        build_param_edit_assistant_turn,
        build_repair_fix_turn,
        build_struct_edit_assistant_turn,
    )
    from rubberplant_ai.synth.sources import SourceArchetype

    arch = SourceArchetype(
        family_id="conifer_test_spruce",
        origin="synth_corpus",
        category="conifers",
        source_path=REPO_ROOT / "synth_corpus/archetypes/conifer_stone_pine.rp",
        base_dir=".",
        title="test spruce",
        description="Conical evergreen conifer with tiered whorls.",
        source_text=CLEAN_RP_A,
        default_seed=0,
        tunable_params={},
    )
    b_stats = {
        "geometry": {
            "height": 4.0,
            "crown_width": 2.5,
            "aspect_ratio": 1.6,
            "segment_count": 60,
            "polygon_count": 20,
            "gc_count": 0,
            "surface_count": 0,
            "width_max": 0.2,
            "total_segment_length": 15.0,
            "bbox": {"min": [-1.25, 0.0, -1.25], "max": [1.25, 4.0, 1.25]},
        }
    }
    a_stats = {
        "geometry": {
            "height": 5.4,
            "crown_width": 2.6,
            "aspect_ratio": 2.08,
            "segment_count": 75,
            "polygon_count": 20,
            "gc_count": 12,
            "surface_count": 0,
            "width_max": 0.28,
            "total_segment_length": 21.0,
            "bbox": {"min": [-1.3, 0.0, -1.3], "max": [1.3, 5.4, 1.3]},
        }
    }

    p_turn = build_param_edit_assistant_turn(
        "param_let_single",
        {"changes": [{"name": "trunk_h", "old": 4.0, "new": 5.4}]},
        b_stats,
        a_stats,
        CLEAN_RP_A,
    )
    p_prose = p_turn.split("```rp")[0]
    assert "trunk_h" in p_prose
    assert "height=" not in p_prose and "from 4 to 5.4" not in p_prose

    s_turn = build_struct_edit_assistant_turn(
        "struct_add_weight", {"target_rule": "Branch"}, b_stats, a_stats, CLEAN_RP_A
    )
    s_prose = s_turn.split("```rp")[0]
    assert "`Branch`" in s_prose and "weight" in s_prose
    assert "height=" not in s_prose and "crown_width=" not in s_prose

    g_turn = build_generation_assistant_turn(arch, a_stats, CLEAN_RP_A)
    g_prose = g_turn.split("```rp")[0]
    assert "height=" not in g_prose and "primitives" not in g_prose

    r_turn = build_repair_fix_turn(
        "fault_syntax",
        {"fault_kind": "missing_semicolon", "error_codes": ["RP0002"]},
        "compile_error",
        ["error RP0002: expected ';'"],
        a_stats,
        CLEAN_RP_A,
    )
    r_prose = r_turn.split("```rp")[0]
    assert "RP0002" in r_prose and "height=" not in r_prose

    # Critique accept turns vary phrasing across seeds rather than one verbatim rubber-stamp
    accepts = {
        build_critique_accept_turn(
            a_stats, starter_stats=b_stats, has_image=True, rng=random.Random(s)
        )
        for s in range(20)
    }
    assert len(accepts) >= 6

    # New refine modes (`param_noop`, `struct_incomplete`, `gen_scale_miss`) cite Turn 1 telemetry
    noop_turn = build_critique_refine_turn(
        "param_noop", b_stats, a_stats, CLEAN_RP_A, starter_stats=b_stats, detail_hint="`trunk_h`"
    )
    assert "unchanged" in noop_turn and "under-shot" in noop_turn
    assert "height=5.4" not in noop_turn.split("```rp")[0]

    scale_turn = build_critique_refine_turn(
        "gen_scale_miss",
        b_stats,
        a_stats,
        CLEAN_RP_A,
        detail_hint="`trunk_h`",
        failed_metrics=["height", "aspect_ratio"],
    )
    assert "missed the target scale on `height`, `aspect_ratio`" in scale_turn
    assert "height=5.4" not in scale_turn.split("```rp")[0]

    struct_inv_turn = build_critique_refine_turn(
        "struct_incomplete",
        b_stats,
        b_stats,
        CLEAN_RP_A,
        starter_stats=b_stats,
        detail_hint="reusable prelude `fn` helper function",
        geometry_invariant=True,
        has_image=True,
    )
    struct_prose = struct_inv_turn.split("```rp")[0]
    assert "and stats telemetry and current" not in struct_prose
    assert "alongside the current `.rp`" in struct_prose
    assert "remain invariant relative to starter" in struct_prose
    assert "moves the edit onto target" not in struct_prose


@pytest.mark.integration
@pytest.mark.skipif(not _has_live_cli(), reason="rubberplant CLI binary not built")
def test_option_a_generation_no_alpha_rename_and_critique_refine_modes(tmp_path: Path) -> None:
    """Option A: no AlphaRename/abop_example on gen, clean refine modes, and P1 regressions."""
    cli = resolve_cli_binary(repo_root=REPO_ROOT).argv
    out_dir = tmp_path / "opt_a_check"
    cfg = SynthBuildConfig(
        out_dir=out_dir,
        seed=901,
        target_sft=40,
        target_grpo=9,
        target_sft_dev=5,
        ablation_45_only=False,
        workers=2,
        render=False,
        cli_binary=cli,
        repo_root=REPO_ROOT,
    )
    build_synth_dataset(cfg)
    val_rep = validate_synth_dataset(out_dir, repo_root=REPO_ROOT)
    assert val_rep.ok, val_rep.errors

    train_sft = load_sft_jsonl(
        out_dir / "train.jsonl", verify_prompt_pack=True, repo_root=REPO_ROOT
    )
    gen_recs = [r for r in train_sft if r.task_kind == "generation"]
    assert gen_recs
    for rec in gen_recs:
        assert "AlphaRename" not in rec.provenance.mutation_ops, (
            f"generation record {rec.id} must not use AlphaRename"
        )
        assert rec.provenance.origin != "abop_example", (
            f"generation record {rec.id} must prefer rich 3D species over abop_example"
        )

    # P2-2: generation-mode repair must never leak AlphaRename symbols
    for rec in train_sft:
        if rec.task_kind == "repair":
            t1_user_text = next(p.text for p in rec.messages[1].parts if p.type == "text")
            if t1_user_text.startswith("Task: Generate"):
                assert "AlphaRename" not in rec.provenance.mutation_ops, (
                    f"gen-mode repair {rec.id} leaked AlphaRename"
                )

    crit_recs = [r for r in train_sft if r.task_kind == "critique"]
    assert len(crit_recs) >= 6
    n_accept = sum(
        1
        for r in crit_recs
        if any("<ACCEPT/>" in p.text for p in r.messages[-1].parts if p.type == "text")
    )
    n_refine = len(crit_recs) - n_accept
    assert n_accept >= 1
    assert n_refine > n_accept, (
        f"expected refine-majority critique split (~75/25), got {n_refine} vs {n_accept}"
    )

    # Verify Strategy A1 (partial-axis truth), A2 (struct_incomplete + gc_to_poly contour),
    # and B1 (gen_scale_miss yield & scale-metric truthfulness) directly against live CLI.
    import re

    from rubberplant_ai.corpus.let_params import parse_top_level_lets

    pack = _pack_v2()
    ctx = load_heldout_gate_context(REPO_ROOT)
    banned = ctx.gen_banned_tokens | UNSEEN_BENCH_BANNED_TOKENS
    inv = load_training_sources(repo_root=REPO_ROOT, ablation_45_only=False, seed=42)
    with CliWorker(repo_root=REPO_ROOT, timeout_s=15.0) as worker:
        prep = _prepare_single_source(
            worker, inv.train_sources[0], repo_root=REPO_ROOT, budget=DEFAULT_BUDGET
        )
        assert prep is not None
        found_struct_inc = False
        found_gen_scale = False
        found_param_ref = False
        for seed in range(1, 60):
            draft, _ = _build_critique_candidate(
                worker,
                prep=prep,
                want_accept=False,
                job_seed=seed,
                pack=pack,
                repo_root=REPO_ROOT,
                budget=DEFAULT_BUDGET,
                render=False,
                banned_tokens=banned,
                captions={},
            )
            if draft is None:
                continue
            t1_u = draft.payload["messages"][1]["parts"][0]["text"]
            t1_a = draft.payload["messages"][2]["parts"][0]["text"]
            t2_a = draft.payload["messages"][4]["parts"][0]["text"]
            t2_prose = t2_a.split("```rp")[0]

            # P1-1: never emit invalid `StartGC` + `polygon` instruction
            assert "`StartGC` + `polygon`" not in t1_u
            assert "`StartGC` and `polygon`" not in t1_u

            if "did not yet complete the requested structural change" in t2_prose:
                assert t1_u.startswith("Task: Edit the `.rp` L-system")
                found_struct_inc = True
            elif "missed the target scale on " in t2_prose:
                assert any(
                    m in t2_prose for m in ("`height`", "`crown_width`", "`aspect_ratio`")
                )
                assert draft.payload["provenance"]["mutation_ops"] == ["GenScaleMiss"]
                found_gen_scale = True
            elif "I pushed " in t2_prose:
                # P1-3: every parameter claimed to be pushed must actually differ Turn 1 -> Turn 2
                t1_rp = t1_a.split("```rp\n", 1)[1].rsplit("\n```", 1)[0]
                t2_rp = t2_a.split("```rp\n", 1)[1].rsplit("\n```", 1)[0]
                t1_lets = parse_top_level_lets(t1_rp)
                t2_lets = parse_top_level_lets(t2_rp)
                pushed_seg = t2_prose.split("I pushed ", 1)[1].split(" further", 1)[0]
                for tok in re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", pushed_seg):
                    if tok in t1_lets and tok in t2_lets:
                        assert t1_lets[tok].value != t2_lets[tok].value, (
                            f"seed={seed}: claimed pushing `{tok}` which was unchanged Turn 1->2"
                        )
                found_param_ref = True

            if found_struct_inc and found_gen_scale and found_param_ref:
                break

        assert found_struct_inc, "expected at least one struct_incomplete Critique Refine"
        assert found_gen_scale, "expected at least one gen_scale_miss Critique Refine"
        assert found_param_ref, "expected at least one param_undershoot Critique Refine"

        # P1-1 direct check on a ContourCup/ContourV species (e.g. desert_opuntia_pads)
        opuntia = next(
            (s for s in inv.train_sources if s.family_id == "desert_opuntia_pads"), None
        )
        if opuntia is not None:
            op_prep = _prepare_single_source(
                worker, opuntia, repo_root=REPO_ROOT, budget=DEFAULT_BUDGET
            )
            assert op_prep is not None
            for seed in range(1, 50):
                draft, _ = _build_critique_candidate(
                    worker,
                    prep=op_prep,
                    want_accept=False,
                    job_seed=seed,
                    pack=pack,
                    repo_root=REPO_ROOT,
                    budget=DEFAULT_BUDGET,
                    render=False,
                    banned_tokens=banned,
                    captions={},
                )
                if draft is not None:
                    t1_u = draft.payload["messages"][1]["parts"][0]["text"]
                    assert "`StartGC` + `polygon`" not in t1_u
                    assert "`StartGC` and `polygon`" not in t1_u


# ---------------------------------------------------------------------------
# BP.6 Thinking-Mode Dataset Tests (`--thinking` & `--expect-thinking`)
# ---------------------------------------------------------------------------


def test_bp6_thinking_parser_and_formatter_contract() -> None:
    from rubberplant_ai.synth.tokens import (
        MAX_THINK_TOKENS,
        estimate_text_tokens,
        format_thinking_response,
        parse_sft_thinking_message,
        sanitize_think_body,
    )

    clean = format_thinking_response(
        "  Goal: raise height by +25%.\nPlan: scale `trunk_h` 1.6 -> 2.1.  ",
        f"Updated `trunk_h`.\n\n```rp\n{CLEAN_RP_A}```",
    )
    tb, ab, err = parse_sft_thinking_message(clean)
    assert err is None
    assert tb is not None and tb.startswith("Goal:") and "trunk_h" in tb
    assert ab.startswith("Updated") and "```rp" in ab
    assert estimate_text_tokens(tb) <= MAX_THINK_TOKENS

    # Sanitizer strips embedded tags and fenced lines safely
    dirty = sanitize_think_body("Check <think> and </think>\n```rp\naxiom: F;\n```\nDone.")
    assert "<think>" not in dirty and "</think>" not in dirty and "```" not in dirty

    # Rejection cases
    for bad_msg, expected_sub in [
        ("No think prefix\n```rp\naxiom: F;\n```", "must start with"),
        ("<think>\nunclosed body\n```rp\naxiom: F;\n```", "missing canonical"),
        ("<think>\n   \n</think>\n\n<ACCEPT/>", "non-empty and trimmed"),
        ("<think>\n ok\n</think>\n\n<ACCEPT/>", "non-empty and trimmed"),
        ("<think>\nok\n</think>\n\n <ACCEPT/> ", "non-empty and trimmed"),
        ("<think>\nnested <think> tag\n</think>\n\n<ACCEPT/>", "duplicate"),
        ("<think>\nok\n</think>\n\n<ACCEPT/> </think>", "stray"),
        ("<think>\nBad fence:\n```rp\naxiom: F;\n```\n</think>\n\n<ACCEPT/>", "fenced"),
        (
            f"<think>\n{('word ' * 420).strip()}\n</think>\n\n<ACCEPT/>",
            f"> {MAX_THINK_TOKENS}",
        ),
    ]:
        _, _, perr = parse_sft_thinking_message(bad_msg)
        assert perr is not None and expected_sub in perr, (
            f"expected {expected_sub!r} for {bad_msg[:40]!r}, got {perr!r}"
        )


def test_bp6_thinking_captions_all_slices_grounded_and_clean() -> None:
    from rubberplant_ai.synth.captions import (
        build_generation_assistant_turn,
        build_param_edit_assistant_turn,
        build_repair_fix_turn,
        build_struct_edit_assistant_turn,
    )
    from rubberplant_ai.synth.sources import SourceArchetype
    from rubberplant_ai.synth.tokens import (
        MAX_THINK_TOKENS,
        estimate_text_tokens,
        parse_sft_thinking_message,
    )

    arch = SourceArchetype(
        family_id="conifer_test_cedar",
        origin="synth_corpus",
        category="conifers",
        source_path=REPO_ROOT / "synth_corpus/archetypes/conifer_stone_pine.rp",
        base_dir=".",
        title="test cedar",
        description="Tiered evergreen conifer with drooping boughs.",
        source_text=CLEAN_RP_A,
        default_seed=0,
        tunable_params={},
    )
    b_stats = {
        "geometry": {
            "height": 4.0,
            "crown_width": 2.4,
            "aspect_ratio": 1.67,
            "segment_count": 60,
            "polygon_count": 20,
            "gc_count": 0,
            "surface_count": 0,
            "width_max": 0.2,
            "max_branch_order": 2,
            "total_primitives": 80,
            "total_segment_length": 15.0,
            "bbox": {"min": [-1.2, 0.0, -1.2], "max": [1.2, 4.0, 1.2]},
        }
    }
    a_stats = {
        "geometry": {
            "height": 5.4,
            "crown_width": 2.5,
            "aspect_ratio": 2.16,
            "segment_count": 75,
            "polygon_count": 20,
            "gc_count": 12,
            "surface_count": 0,
            "width_max": 0.22,
            "max_branch_order": 3,
            "total_primitives": 107,
            "total_segment_length": 21.0,
            "bbox": {"min": [-1.25, 0.0, -1.25], "max": [1.25, 5.4, 1.25]},
        }
    }

    samples: list[str] = [
        build_param_edit_assistant_turn(
            "param_let_single",
            {"changes": [{"name": "trunk_h", "old": 1.6, "new": 2.2}]},
            b_stats,
            a_stats,
            CLEAN_RP_B,
            thinking=True,
            rng=random.Random(1),
            instruction="Make the tree at least 25% taller.",
        ),
        build_struct_edit_assistant_turn(
            "struct_poly_gc_swap",
            {"target_rule": "Leaf", "contour": "ContourCup", "swap_direction": "gc_to_poly"},
            b_stats,
            a_stats,
            CLEAN_RP_B,
            thinking=True,
            rng=random.Random(2),
        ),
        build_generation_assistant_turn(
            arch,
            a_stats,
            CLEAN_RP_A,
            thinking=True,
            rng=random.Random(3),
            instruction="Build a 3D baobab-free conifer with height in [3, 6].",
            banned_tokens=UNSEEN_BENCH_BANNED_TOKENS,
        ),
        build_repair_fix_turn(
            "fault_warning_or_blank",
            {"fault_kind": "unclosed_gc", "warning_codes": ["RP0305"]},
            "warning",
            ["warning RP0305: StartGC not closed before EndBranch"],
            a_stats,
            CLEAN_RP_A,
            thinking=True,
            rng=random.Random(4),
        ),
        build_critique_accept_turn(
            a_stats,
            starter_stats=b_stats,
            has_image=True,
            rng=random.Random(5),
            thinking=True,
            instruction="Make the tree taller by at least 25%.",
        ),
        build_critique_accept_turn(
            a_stats,
            starter_stats=None,
            has_image=True,
            rng=random.Random(6),
            thinking=True,
            instruction="Create a 3D evergreen specimen.",
        ),
        build_critique_refine_turn(
            "param_noop",
            b_stats,
            a_stats,
            CLEAN_RP_B,
            starter_stats=b_stats,
            detail_hint="`trunk_h`",
            has_image=True,
            thinking=True,
            rng=random.Random(7),
            instruction="Increase height by at least 25%.",
            let_changes_hint=[("trunk_h", 1.6, 1.6, 2.2)],
        ),
        build_critique_refine_turn(
            "param_undershoot",
            b_stats,
            a_stats,
            CLEAN_RP_B,
            starter_stats=b_stats,
            detail_hint="`trunk_h`",
            has_image=True,
            thinking=True,
            rng=random.Random(8),
            instruction="Increase height by at least 25%.",
            let_changes_hint=[("trunk_h", 1.6, 1.81, 2.2)],
        ),
        build_critique_refine_turn(
            "struct_incomplete",
            b_stats,
            a_stats,
            CLEAN_RP_B,
            starter_stats=b_stats,
            detail_hint="stochastic `weight` branching alternatives",
            has_image=True,
            thinking=True,
            rng=random.Random(9),
            instruction="Add stochastic weight rules.",
        ),
        build_critique_refine_turn(
            "gen_scale_miss",
            b_stats,
            a_stats,
            CLEAN_RP_B,
            detail_hint="`trunk_h`",
            failed_metrics=["height"],
            has_image=True,
            thinking=True,
            rng=random.Random(10),
            instruction="Create a tall conifer.",
        ),
    ]

    for idx, msg in enumerate(samples):
        tb, ab, err = parse_sft_thinking_message(msg)
        assert err is None, f"sample[{idx}] failed thinking contract: {err}"
        assert tb is not None and estimate_text_tokens(tb) <= MAX_THINK_TOKENS
        assert ab

    # Verify generation thinking scrubs banned words cleanly
    gen_tb, _, _ = parse_sft_thinking_message(samples[2])
    assert gen_tb is not None and not find_banned_token_hits(gen_tb, UNSEEN_BENCH_BANNED_TOKENS)

    # Verify param_undershoot thinking cites exact starter -> turn1 -> target let values
    under_tb, _, _ = parse_sft_thinking_message(samples[7])
    assert under_tb is not None and "1.81 -> 2.2" in under_tb and "starter 1.6" in under_tb

    # Verify struct_poly_gc_swap gc_to_poly renders literal `{ . }` properly
    poly_tb, _, _ = parse_sft_thinking_message(samples[1])
    assert poly_tb is not None and "{ . }" in poly_tb


def test_bp6_synth_validate_thinking_mode_enforcement(tmp_path: Path) -> None:
    from rubberplant_ai.synth.tokens import format_thinking_response

    pack = _pack_v2()

    def _make_thinking_sft(
        record_id: str,
        *,
        task_kind: str = "generation",
        think_body: str = (
            "Blueprint: 3-order conifer with bounded derivations and balanced scopes."
        ),
        answer_rp: str = CLEAN_RP_A,
    ) -> dict[str, Any]:
        asst = format_thinking_response(
            think_body,
            f"Built the requested model.\n\n```rp\n{answer_rp.rstrip()}\n```",
        )
        rec = _make_clean_sft_record(record_id=record_id, task_kind=task_kind)
        rec["messages"][2]["parts"][0]["text"] = asst
        return rec

    # 1. Valid thinking dataset with Critique <ACCEPT/> Turn 1 train=False + zero <think>
    crit_accept_rec = _make_clean_sft_record(
        record_id="synth_critique_000001",
        task_kind="critique",
        family_ids=["conifer_sugar_pine"],
        messages=[
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [{"type": "text", "text": build_generate_user_prompt("Create conifer.")}],
            },
            {
                "role": "assistant",
                "train": False,  # BP.6 §3.1: non-final Turn 1 MUST be train=False, zero <think>
                "parts": [{"type": "text", "text": f"Created conifer.\n\n```rp\n{CLEAN_RP_A}```"}],
            },
            {
                "role": "user",
                "train": False,
                "parts": [
                    {
                        "type": "text",
                        "text": build_critique_user_prompt(
                            instruction="Create conifer.",
                            current_source=CLEAN_RP_A,
                            stats_summary="height=4.0, crown_width=2.5, warnings=0",
                            has_image=False,
                        ),
                    }
                ],
            },
            {
                "role": "assistant",
                "train": True,
                "parts": [
                    {
                        "type": "text",
                        "text": format_thinking_response(
                            "Telemetry confirms height=4.0, crown_width=2.5, 0 warnings -> accept.",
                            "<ACCEPT/>",
                        ),
                    }
                ],
            },
        ],
    )
    # Also allow assistant turn in 3,501..4,096 token band when thinking_mode=True
    big_rp = CLEAN_RP_A + ("(* pad *) " * 1300) + "\n"
    big_think_rec = _make_thinking_sft("synth_gen_000002", answer_rp=big_rp)

    ds_ok = _write_dataset(
        tmp_path / "ok_thinking",
        train=[_make_thinking_sft("synth_gen_000001"), crit_accept_rec, big_think_rec],
    )
    (ds_ok / "build_manifest.json").write_text(
        json.dumps({"schema_version": 1, "thinking_mode": True}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    rep_ok = validate_synth_dataset(ds_ok, repo_root=REPO_ROOT)
    assert rep_ok.ok, f"valid thinking dataset failed: {rep_ok.errors}"
    assert rep_ok.thinking_mode is True

    # Manifest mismatch when --expect-thinking false is passed
    rep_mismatch = validate_synth_dataset(ds_ok, repo_root=REPO_ROOT, expect_thinking=False)
    assert not rep_mismatch.ok
    assert any("thinking_mode mismatch" in e for e in rep_mismatch.errors)
    assert (
        cli_main(
            [
                "synth-validate",
                str(ds_ok),
                "--repo-root",
                str(REPO_ROOT),
                "--expect-thinking",
                "false",
            ]
        )
        == 1
    )

    # 2. Adversarial thinking-mode violations
    # 2a. Non-final assistant turn with train=True (BP.5 Critique Accept Turn 1)
    bad_t1_train = json.loads(json.dumps(crit_accept_rec))
    bad_t1_train["id"] = "bad_t1_train"
    bad_t1_train["messages"][2]["train"] = True

    # 2b. Non-final assistant turn containing <think>
    bad_t1_tag = json.loads(json.dumps(crit_accept_rec))
    bad_t1_tag["id"] = "bad_t1_tag"
    bad_t1_tag["messages"][2]["parts"][0]["text"] = format_thinking_response(
        "Leaked historical think.", f"Draft.\n\n```rp\n{CLEAN_RP_A}```"
    )

    # 2c. Final train=True turn missing <think>
    bad_missing_think = _make_clean_sft_record(record_id="bad_missing_think")

    # 2d. Fenced code block inside <think>
    bad_fence_think = _make_clean_sft_record(record_id="bad_fence_think")
    bad_fence_think["messages"][2]["parts"][0]["text"] = (
        f"<think>\nSnippet:\n```rp\naxiom: F;\n```\n</think>\n\nDraft.\n\n```rp\n{CLEAN_RP_A}```"
    )

    # 2e. Banned subject token hidden inside generation <think>
    bad_banned_think = _make_thinking_sft(
        "bad_banned_think",
        think_body="Plan: copy a classic baobab trunk silhouette with wide crown.",
    )

    # 2f. Oversized <think> (> 480 estimated tokens)
    bad_long_think = _make_thinking_sft(
        "bad_long_think",
        think_body="check " * 400,
    )

    ds_bad = _write_dataset(
        tmp_path / "bad_thinking",
        train=[
            bad_t1_train,
            bad_t1_tag,
            bad_missing_think,
            bad_fence_think,
            bad_banned_think,
            bad_long_think,
        ],
    )
    rep_bad = validate_synth_dataset(ds_bad, repo_root=REPO_ROOT, expect_thinking=True)
    assert not rep_bad.ok
    assert any("bad_t1_train" in e and "train=false on non-final" in e for e in rep_bad.errors)
    assert any("bad_t1_tag" in e and "forbids <think>/</think>" in e for e in rep_bad.errors)
    assert any("bad_missing_think" in e and "must start with" in e for e in rep_bad.errors)
    assert any("bad_fence_think" in e and "fenced code block" in e for e in rep_bad.errors)
    assert any("bad_banned_think" in e and "baobab" in e for e in rep_bad.errors)
    assert any("bad_long_think" in e and "> 480" in e for e in rep_bad.errors)

    # 3. Extra repair traces in thinking mode pass synth-validate --expect-thinking true
    gate_ctx = load_heldout_gate_context(REPO_ROOT)
    traces_path = tmp_path / "extra_thinking_repairs.jsonl"
    traces_path.write_text(
        json.dumps(
            {
                "origin": "corpus_train",
                "source_family_ids": ["conifer_layered_cedar"],
                "instruction": "Build a layered 3D conifer.",
                "broken_source": CLEAN_RP_A.replace(";", "", 1),
                "fixed_source": CLEAN_RP_A,
                "status": "compile_error",
                "diagnostics": ["RP0002: expected ';'"],
                "seed": 7,
            }
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    drafts = _load_extra_repair_traces(
        traces_path,
        pack=pack,
        allowed_train_family_origins={"conifer_layered_cedar": "corpus_train"},
        banned_tokens=gate_ctx.gen_banned_tokens,
        gate_ctx=gate_ctx,
        thinking=True,
    )
    assert len(drafts) == 1
    drafts[0].payload["id"] = "extra_think_000001"
    ds_ex = _write_dataset(tmp_path / "extra_think_ds", train=[drafts[0].payload])
    rep_ex = validate_synth_dataset(ds_ex, repo_root=REPO_ROOT, expect_thinking=True)
    assert rep_ex.ok, f"thinking extra repair failed validation: {rep_ex.errors}"


@pytest.mark.integration
@pytest.mark.skipif(not _has_live_cli(), reason="rubberplant CLI binary not built")
def test_bp6_end_to_end_thinking_build_validate_and_cli(tmp_path: Path) -> None:
    from rubberplant_ai.synth.tokens import (
        MAX_THINK_TOKENS,
        THINK_CLOSE_TAG,
        THINK_OPEN_TAG,
        estimate_text_tokens,
        parse_sft_thinking_message,
    )

    out_dir = tmp_path / "smoke_thinking"
    rc = cli_main(
        [
            "synth-build",
            "--out-dir",
            str(out_dir),
            "--seed",
            "321",
            "--smoke",
            "--thinking",
            "--workers",
            "2",
            "--no-render",
            "--json",
        ]
    )
    assert rc == 0

    manifest = json.loads((out_dir / "build_manifest.json").read_text("utf-8"))
    assert manifest["thinking_mode"] is True
    think_stats = manifest["token_summary"]["sft_think_tokens"]
    assert 10 <= think_stats["min"] <= think_stats["median"] <= think_stats["max"]
    assert think_stats["max"] <= MAX_THINK_TOKENS
    for slice_name in ("param_edit", "struct_edit", "generation", "repair", "critique"):
        assert manifest["train_slice_counts"].get(slice_name, 0) >= 1

    # Auto-detect thinking_mode=True via CLI & reject --expect-thinking false
    assert cli_main(["synth-validate", str(out_dir), "--repo-root", str(REPO_ROOT), "--json"]) == 0
    assert (
        cli_main(
            [
                "synth-validate",
                str(out_dir),
                "--repo-root",
                str(REPO_ROOT),
                "--expect-thinking",
                "false",
            ]
        )
        == 1
    )

    # Verify every single train.jsonl record enforces BP.6 §3.1 invariants
    train_sft = load_sft_jsonl(
        out_dir / "train.jsonl", verify_prompt_pack=True, repo_root=REPO_ROOT
    )
    assert len(train_sft) >= 35
    saw_crit_accept = False
    crit_refine_total = 0
    crit_refine_param = 0
    for rec in train_sft:
        asst_indices = [i for i, m in enumerate(rec.messages) if m.role == "assistant"]
        assert asst_indices
        last_idx = asst_indices[-1]
        for idx in asst_indices:
            msg = rec.messages[idx]
            text = "\n".join(p.text for p in msg.parts if p.type == "text")
            if idx != last_idx:
                assert msg.train is False, (
                    f"{rec.id}[{idx}] non-final assistant must be train=False"
                )
                assert THINK_OPEN_TAG not in text and THINK_CLOSE_TAG not in text, (
                    f"{rec.id}[{idx}] non-final assistant leaked <think> tag"
                )
            else:
                assert msg.train is True
                tb, ab, err = parse_sft_thinking_message(text)
                assert err is None, f"{rec.id}: {err}"
                assert tb is not None and estimate_text_tokens(tb) <= MAX_THINK_TOKENS
                if rec.task_kind == "critique":
                    if ab.strip() == "<ACCEPT/>":
                        saw_crit_accept = True
                    else:
                        crit_refine_total += 1
                        if any(op.startswith("ParamLet") for op in rec.provenance.mutation_ops):
                            crit_refine_param += 1
    assert saw_crit_accept, "expected at least one Critique <ACCEPT/> record in thinking build"
    assert crit_refine_total >= 4
    assert (crit_refine_param / crit_refine_total) >= 0.45, (
        f"expected >= 45% param refine share in --thinking mode, "
        f"got {crit_refine_param}/{crit_refine_total}"
    )

    # Determinism check: re-running with same seed produces byte-identical train.jsonl
    out_dir_2 = tmp_path / "smoke_thinking_repeat"
    rc2 = cli_main(
        [
            "synth-build",
            "--out-dir",
            str(out_dir_2),
            "--seed",
            "321",
            "--smoke",
            "--thinking",
            "--workers",
            "2",
            "--no-render",
            "--json",
        ]
    )
    assert rc2 == 0
    assert (out_dir / "train.jsonl").read_text("utf-8") == (out_dir_2 / "train.jsonl").read_text(
        "utf-8"
    )


def test_bp6_review_regressions_fences_crlf_non_thinking_trailing_user_and_delta_threshold(
    tmp_path: Path,
) -> None:
    """Regressions for all BP.6 PR 2 adversarial review findings (P1 #1-#5 & P2 #1-#6)."""
    from rubberplant_ai.synth.captions import (
        _fmt_signed_pct,
        build_param_edit_assistant_turn,
        build_repair_fix_turn,
    )
    from rubberplant_ai.synth.tokens import (
        format_thinking_response,
        parse_sft_thinking_message,
        sanitize_think_body,
    )

    # P1 #3 & P2 #1: inline/indented fences, CR/CRLF, BOM rejected; sanitizer idempotent
    for bad_msg, expected_sub in [
        ("<think>\nInline ```rp code``` here\n</think>\n\n<ACCEPT/>", "fenced"),
        (
            "<think>\nPlan:\n    ```rp\n    axiom: F;\n    ```\nDone.\n</think>\n\n<ACCEPT/>",
            "fenced",
        ),
        ("<think>\nInline ~~~ tilde ~~~\n</think>\n\n<ACCEPT/>", "fenced"),
        ("\ufeff<think>\nPlan\n</think>\n\n<ACCEPT/>", "BOM"),
        ("<think>\r\nPlan\r\n</think>\r\n\r\n<ACCEPT/>", "LF"),
    ]:
        _, _, perr = parse_sft_thinking_message(bad_msg)
        assert perr is not None and expected_sub in perr, (
            f"expected {expected_sub!r} for {bad_msg!r}, got {perr!r}"
        )

    nested_clean = sanitize_think_body(
        "\ufeff<<think>> and <</think>> and " + "`" * 9 + " " + "~" * 7
    )
    assert "<think>" not in nested_clean and "</think>" not in nested_clean
    assert "```" not in nested_clean and "~~~" not in nested_clean
    assert not nested_clean.startswith("\ufeff")
    assert sanitize_think_body(nested_clean) == nested_clean

    # P1 #2: non-thinking mode MUST reject <think> / </think> tags (even with no manifest)
    pack = _pack_v2()
    leaked_think_rec = _make_clean_sft_record(record_id="think_in_bp5")
    leaked_think_rec["messages"][2]["parts"][0]["text"] = format_thinking_response(
        "Leaked scratchpad.", f"Done.\n\n```rp\n{CLEAN_RP_A}```"
    )
    ds_non_think = _write_dataset(tmp_path / "non_think_leak", train=[leaked_think_rec])
    rep_nt = validate_synth_dataset(ds_non_think, repo_root=REPO_ROOT, expect_thinking=False)
    assert not rep_nt.ok
    assert any("non-thinking mode forbids <think>" in e for e in rep_nt.errors)

    # P2 #2: trailing user message after final assistant turn rejected in thinking_mode=True
    trailing_rec = _make_clean_sft_record(record_id="trailing_user")
    trailing_rec["messages"][2]["parts"][0]["text"] = format_thinking_response(
        "Drafting conifer.", f"Done.\n\n```rp\n{CLEAN_RP_A}```"
    )
    trailing_rec["messages"].append(
        {"role": "user", "train": False, "parts": [{"type": "text", "text": "Extra trailing user"}]}
    )
    ds_trail = _write_dataset(tmp_path / "trailing_user", train=[trailing_rec])
    rep_tr = validate_synth_dataset(ds_trail, repo_root=REPO_ROOT, expect_thinking=True)
    assert not rep_tr.ok
    assert any("final message to be role='assistant'" in e for e in rep_tr.errors)

    # P2 #3: non-object build_manifest.json rejected explicitly
    ds_bad_man = _write_dataset(tmp_path / "bad_manifest", train=[_make_clean_sft_record()])
    (ds_bad_man / "build_manifest.json").write_text("[]\n", encoding="utf-8", newline="\n")
    rep_bm = validate_synth_dataset(ds_bad_man, repo_root=REPO_ROOT)
    assert not rep_bm.ok
    assert any("build_manifest.json must be a JSON object" in e for e in rep_bm.errors)

    # P1 #4 & P2 #5: param_edit <think> uses 0.10 threshold (no preserved-axis hallucination),
    # handles None/sign-flip metadata safely, and clamps -0.0%
    b_s = {
        "geometry": {
            "height": 4.0,
            "crown_width": 2.0,
            "aspect_ratio": 2.0,
            "total_segment_length": 10.0,
            "width_max": 0.2,
            "total_primitives": 80,
        }
    }
    a_s = {
        "geometry": {
            "height": 5.2,  # +30% (target)
            "crown_width": 2.16,  # +8% (preserved, <10%!)
            "aspect_ratio": 2.41,
            "total_segment_length": 11.2,  # +12% (target)
            "width_max": 0.2,
            "total_primitives": 85,
        }
    }
    p_msg = build_param_edit_assistant_turn(
        "param_let_single",
        {"changes": [{"name": "lean", "old": -1.0, "new": 1.5}, {"name": "bad", "old": None}]},
        b_s,
        a_s,
        CLEAN_RP_B,
        thinking=True,
        rng=random.Random(1),
    )
    p_tb, _, p_err = parse_sft_thinking_message(p_msg)
    assert p_err is None and p_tb is not None
    assert "crown_width >=" not in p_tb, f"8% preserved axis leaked into <think> targets: {p_tb}"
    assert "-1.50x" not in p_tb, f"sign-flip should not format negative multiplier: {p_tb}"
    assert _fmt_signed_pct(0.9998) == "+0.0%"

    # P1 #5: generation-mode repair <think> scrubs banned tokens from diagnostics
    rep_msg = build_repair_fix_turn(
        "fault_syntax",
        {"fault_kind": "missing_semicolon", "error_codes": ["RP0002"]},
        "compile_error",
        ["error RP0002: near `baobab_trunk` missing ';'"],
        a_s,
        CLEAN_RP_A,
        thinking=True,
        rng=random.Random(3),
        banned_tokens=UNSEEN_BENCH_BANNED_TOKENS,
    )
    rep_tb, _, rep_err = parse_sft_thinking_message(rep_msg)
    assert rep_err is None and rep_tb is not None
    assert not find_banned_token_hits(rep_tb, UNSEEN_BENCH_BANNED_TOKENS)

    # P2 #4: Critique accept CaptionOverride preserved inside <think> when thinking=True
    acc_ov = build_critique_accept_turn(
        a_s,
        starter_stats=b_s,
        has_image=True,
        rng=random.Random(2),
        override=CaptionOverride(critique_rationale="Custom telemetry check passed cleanly."),
        thinking=True,
    )
    acc_tb, acc_ab, acc_err = parse_sft_thinking_message(acc_ov)
    assert acc_err is None and acc_ab == "<ACCEPT/>"
    assert acc_tb is not None and "Custom telemetry check passed cleanly." in acc_tb

    # Confirm pack reference used cleanly
    assert pack.version == "v2"

    # Codex P2: shortfall in param refine caps non-param refine so param share stays >= 45%
    from rubberplant_ai.synth.builder import _cap_other_refine_target

    assert _cap_other_refine_target(100, 50, has_param_sources=True) == 50
    capped_40 = _cap_other_refine_target(100, 40, has_param_sources=True)
    assert capped_40 == 48 and (40 / (40 + capped_40)) >= 0.45
    assert _cap_other_refine_target(100, 0, has_param_sources=True) == 0
    assert _cap_other_refine_target(100, 0, has_param_sources=False) == 100



