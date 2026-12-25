"""Offline unit tests (and optional live CLI integration test) for `ml/training/` (BP.5 PR 8).

Runs completely without `torch`, `unsloth`, or `trl` installed.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import sys
import types
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_DIR = REPO_ROOT / "ml"
if str(ML_DIR) not in sys.path:
    sys.path.insert(0, str(ML_DIR))

from training.dataset import (  # noqa: E402
    IGNORE_INDEX,
    GrpoRecord,
    LossMaskAlignmentError,
    PerMessageTrainCollator,
    SftRecord,
    SftRecordDataset,
    TruncationError,
    build_sft_labels,
    build_trl_sft_dataset,
    load_grpo_jsonl,
    load_sft_jsonl,
    verify_grpo_prompt_lengths,
    verify_loss_masking,
    verify_zero_truncation,
)
from training.grpo_reward import (  # noqa: E402
    GrpoRewardEngine,
    _clamp,
    _extract_completion_text,
    _resolve_record_base_dir,
    compute_concise_shaping,
    compute_rule_similarity,
    make_trl_reward_func,
)
from training.grpo_train import (  # noqa: E402
    CLI_HEALTH_PROBE_SOURCE,
    configure_grpo_tokenizer,
    resolve_grpo_grad_accum,
    validate_grpo_text_only_prompts,
)
from training.grpo_train import build_parser as build_grpo_parser  # noqa: E402
from training.sft_train import (  # noqa: E402
    apply_language_only_lora,
    audit_language_only_lora,
    build_gguf_commands,
    prepare_trainer_config_kwargs,
    resolve_resume_checkpoint,
    select_stratified_sanity_sample,
    sync_checkpoint_to_drive,
)
from training.sft_train import build_parser as build_sft_parser  # noqa: E402
from training.smoke_test_local import (  # noqa: E402
    DeterministicMockProcessor,
    _sample_rp,
    audit_reloaded_lora_model,
    run_smoke_test,
)
from training.smoke_test_local import build_parser as build_smoke_parser  # noqa: E402

from rubberplant_ai.agent.prompts import load_prompt_pack  # noqa: E402
from rubberplant_ai.bridge import (  # noqa: E402
    DEFAULT_BUDGET,
    BinaryNotFoundError,
    WorkerTimeoutError,
    resolve_cli_binary,
)
from rubberplant_ai.bridge.worker import BatchResponse  # noqa: E402

DUMMY_SHA = "a" * 64

STARTER_RP = (
    "settings { derivations = 4; angle = 25; }\n"
    "let trunk_h = 1.5;\n"
    "let branch_len = 0.6;\n"
    "axiom: !(0.10) F(trunk_h) Apex(3);\n"
    "Apex(n) :\n"
    "  when n > 0 -> F(branch_len) [ +(25) F(branch_len) Apex(n - 1) ] "
    "[ -(25) /(137.5) F(branch_len) Apex(n - 1) ]\n"
    "  else -> { . +(20) f(0.25) . -(40) f(0.25) . };\n"
)

EDITED_RP_VALID = (
    "settings { derivations = 4; angle = 30; }\n"
    "let trunk_h = 2.1;\n"
    "let branch_len = 0.72;\n"
    "axiom: !(0.10) F(trunk_h) Apex(3);\n"
    "Apex(n) :\n"
    "  when n > 0 -> F(branch_len) [ +(25) F(branch_len) Apex(n - 1) ] "
    "[ -(25) /(137.5) F(branch_len) Apex(n - 1) ]\n"
    "  else -> { . +(20) f(0.25) . -(40) f(0.25) . };\n"
)

EDITED_RP_CHEAT_RULES = """\
settings { derivations = 4; angle = 30; }
let trunk_h = 2.1;
let branch_len = 0.72;
axiom: !(0.10) F(trunk_h) Apex(3) Spike(4);
Apex(n) :
  when n > 0 -> F(branch_len) [ +(60) F(2.5) ] [ -(60) F(2.5) ] Apex(n - 1)
  else -> F(0.2);
Spike(k) :
  when k > 0 -> +(90) F(1.5) -(90) F(1.5) Spike(k - 1)
  else -> empty;
"""


def _make_stats(
    *,
    height: float = 4.0,
    crown_width: float = 2.5,
    segments: int = 40,
    polygons: int = 16,
    gcs: int = 0,
    surfaces: int = 0,
    width_max: float = 0.10,
    total_len: float = 16.0,
    bbox_present: bool = True,
    rule_line: int = 5,
    dormant_rule: bool = False,
) -> dict[str, Any]:
    half_w = crown_width * 0.5
    firings = [{"line": rule_line, "predecessor": "Apex", "arity": 1, "count": 15}]
    if dormant_rule:
        firings.append(
            {"line": rule_line + 4, "predecessor": "DormantGuard", "arity": 1, "count": 0}
        )
    return {
        "derivation": {
            "steps": 4,
            "derived_modules": segments * 3,
            "drawing_modules": segments * 2,
            "max_bracket_depth": 3,
            "total_rule_firings": 15,
            "rule_firings": firings,
        },
        "geometry": {
            "height": height,
            "crown_width": crown_width,
            "aspect_ratio": height / max(crown_width, 1e-6),
            "segment_count": segments,
            "polygon_count": polygons,
            "gc_count": gcs,
            "surface_count": surfaces,
            "total_segment_length": total_len,
            "width_min": width_max * 0.3,
            "width_max": width_max,
            "center_of_mass": [0.0, height * 0.5, 0.0],
            "lean": [0.0, 0.0],
            "bbox": (
                {
                    "min": [-half_w, 0.0, -half_w],
                    "max": [half_w, height, half_w],
                    "extent": [crown_width, height, crown_width],
                }
                if bbox_present
                else None
            ),
            "branch_order": [
                {"order": 0, "segment_count": 4, "polygon_count": 0, "total_length": height},
                {
                    "order": 1,
                    "segment_count": max(0, segments - 4),
                    "polygon_count": polygons,
                    "total_length": max(0.0, total_len - height),
                },
            ],
        },
    }


def _save_tiny_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), color=(64, 128, 72)).save(path, format="PNG")


class _FakeCliWorker:
    """Deterministic in-memory stand-in for `CliWorker`."""

    def __init__(
        self,
        *,
        check_fn: Callable[[str], BatchResponse] | None = None,
        stats_fn: Callable[[str, Sequence[str]], BatchResponse] | None = None,
    ) -> None:
        self._check_fn = check_fn or (lambda _src: BatchResponse(0, "", ""))
        self._stats_fn = stats_fn or (
            lambda _src, _args: BatchResponse(0, json.dumps(_make_stats()), "")
        )

    def check(
        self,
        *,
        source: str,
        base_dir: Path | None = None,
        args: Sequence[str] = (),
        timeout_s: float | None = None,
    ) -> BatchResponse:
        del base_dir, args, timeout_s
        return self._check_fn(source)

    def stats(
        self,
        *,
        source: str,
        base_dir: Path | None = None,
        args: Sequence[str] = (),
        budget: Any = None,
        timeout_s: float | None = None,
    ) -> BatchResponse:
        del base_dir, budget, timeout_s
        return self._stats_fn(source, args)

    def close(self) -> None:
        pass


class _FakeCliPool:
    """In-memory stand-in for `CliWorkerPool` preserving `.submit()` and `.map()` semantics."""

    def __init__(self, worker: _FakeCliWorker) -> None:
        self._worker = worker
        self.closed = False

    def submit(self, fn: Callable[[Any], Any]) -> Future[Any]:
        fut: Future[Any] = Future()
        try:
            fut.set_result(fn(self._worker))
        except Exception as exc:
            fut.set_exception(exc)
        return fut

    def map(self, fn: Callable[[Any, Any], Any], items: Iterable[Any]) -> list[Any]:
        return [fn(self._worker, item) for item in items]

    def close(self) -> None:
        self.closed = True


def _base_sft_dict(
    *,
    record_id: str = "synth_gen_0001",
    task_kind: str = "generation",
    sha: str = DUMMY_SHA,
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": record_id,
        "schema_version": 1,
        "task_kind": task_kind,
        "prompt_pack_version": "v2",
        "prompt_pack_sha256": sha,
        "messages": messages
        or [
            {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
            {"role": "user", "train": False, "parts": [{"type": "text", "text": "Create plant."}]},
            {
                "role": "assistant",
                "train": True,
                "parts": [{"type": "text", "text": f"Created plant.\n\n```rp\n{STARTER_RP}```"}],
            },
        ],
        "provenance": {
            "origin": "synth_corpus",
            "source_family_ids": ["test_sp_01"],
            "mutation_ops": ["AlphaRename"],
            "seed": 7,
        },
        "estimated_tokens": {"total": 250, "vision": 0, "assistant_trained": 80},
    }


def _base_grpo_record(
    *,
    record_id: str = "grpo_param_001",
    category: str = "param_edit",
    starter_source: str | None = STARTER_RP,
    starter_stats: dict[str, Any] | None = None,
    assertions: list[dict[str, Any]] | None = None,
) -> GrpoRecord:
    if starter_stats is None and category != "generation":
        starter_stats = _make_stats(height=4.0, crown_width=2.5)
    if assertions is None:
        assertions = [
            {
                "kind": "stats_ratio_vs_starter",
                "metric": "geometry.height",
                "min_ratio": 1.30,
                "role": "target",
            },
            {
                "kind": "edit_preservation",
                "crown_width_ratio": [0.80, 1.25],
                "role": "preservation",
            },
        ]
    return GrpoRecord.model_validate(
        {
            "id": record_id,
            "schema_version": 1,
            "category": category,
            "prompt_pack_version": "v2",
            "prompt_pack_sha256": DUMMY_SHA,
            "base_dir": "examples",
            "prompt_messages": [
                {"role": "system", "parts": [{"type": "text", "text": "SYS"}]},
                {"role": "user", "parts": [{"type": "text", "text": "Edit plant height +30%."}]},
            ],
            "starter_source": starter_source,
            "starter_stats": starter_stats,
            "seed": 0,
            "assertions": assertions,
            "provenance": {
                "origin": "corpus_train",
                "source_family_ids": ["conifer_layered_cedar"],
                "mutation_ops": ["ParamLetSingle"],
                "seed": 11,
            },
        }
    )


# ---------------------------------------------------------------------------
# 1. §5.3 Schema Validation Tests (SFT & GRPO)
# ---------------------------------------------------------------------------


def test_sft_jsonl_valid_and_prompt_pack_v2_verification(tmp_path: Path) -> None:
    pack = load_prompt_pack(repo_root=REPO_ROOT, version="v2")
    jsonl_path = tmp_path / "train.jsonl"
    rec = _base_sft_dict(sha=pack.sha256)
    jsonl_path.write_text(json.dumps(rec) + "\n", encoding="utf-8")

    loaded = load_sft_jsonl(jsonl_path, verify_prompt_pack=True, repo_root=REPO_ROOT)
    assert len(loaded) == 1
    assert loaded[0].id == "synth_gen_0001"
    assert loaded[0].prompt_pack_sha256 == pack.sha256

    with pytest.raises(ValueError, match="prompt_pack_sha256"):
        load_sft_jsonl(jsonl_path, expected_prompt_pack_sha256="b" * 64)


def test_sft_schema_rejects_invalid_records(tmp_path: Path) -> None:
    # Bad schema_version
    bad_ver = _base_sft_dict()
    bad_ver["schema_version"] = 2
    with pytest.raises(ValidationError):
        SftRecord.model_validate(bad_ver)

    # Bad prompt_pack_version
    bad_pack = _base_sft_dict()
    bad_pack["prompt_pack_version"] = "v1"
    with pytest.raises(ValidationError):
        SftRecord.model_validate(bad_pack)

    # Missing provenance
    no_prov = _base_sft_dict()
    del no_prov["provenance"]
    with pytest.raises(ValidationError):
        SftRecord.model_validate(no_prov)

    # Empty source_family_ids
    empty_fam = _base_sft_dict()
    empty_fam["provenance"]["source_family_ids"] = []
    with pytest.raises(ValidationError):
        SftRecord.model_validate(empty_fam)

    # Zero train=True assistant turns
    no_train = _base_sft_dict()
    no_train["messages"][-1]["train"] = False
    with pytest.raises(ValueError, match="train=true"):
        SftRecord.model_validate(no_train)

    # train=True on system turn
    sys_train = _base_sft_dict()
    sys_train["messages"][0]["train"] = True
    with pytest.raises(ValueError, match="train=false"):
        SftRecord.model_validate(sys_train)

    # train=True on user turn
    user_train = _base_sft_dict()
    user_train["messages"][1]["train"] = True
    with pytest.raises(ValueError, match="train=false"):
        SftRecord.model_validate(user_train)

    # Image part on assistant turn
    asst_img = _base_sft_dict()
    asst_img["messages"][2]["parts"].append({"type": "image", "path": "images/a.png"})
    with pytest.raises(ValueError, match="only allowed in 'user'"):
        SftRecord.model_validate(asst_img)

    # Duplicate record IDs in JSONL
    dup_path = tmp_path / "dup.jsonl"
    rec_json = json.dumps(_base_sft_dict())
    dup_path.write_text(f"{rec_json}\n{rec_json}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate record id"):
        load_sft_jsonl(dup_path)


def test_grpo_schema_valid_and_rejects_silhouette_assertions(tmp_path: Path) -> None:
    valid = _base_grpo_record()
    jsonl_path = tmp_path / "grpo_train.jsonl"
    jsonl_path.write_text(valid.model_dump_json() + "\n", encoding="utf-8")
    loaded = load_grpo_jsonl(jsonl_path)
    assert len(loaded) == 1
    assert loaded[0].id == valid.id

    # Reject viewer-only silhouette_width_ratio_vs_starter
    with pytest.raises(ValueError, match="silhouette_width_ratio_vs_starter"):
        _base_grpo_record(
            assertions=[
                {
                    "kind": "silhouette_width_ratio_vs_starter",
                    "min_ratio": 1.2,
                    "role": "target",
                }
            ]
        )

    # Reject viewer-only silhouette_band_ratio
    with pytest.raises(ValueError, match="silhouette_band_ratio"):
        _base_grpo_record(
            category="generation",
            starter_source=None,
            starter_stats=None,
            assertions=[
                {
                    "kind": "silhouette_band_ratio",
                    "upper_band": [0.6, 0.9],
                    "lower_band": [0.1, 0.4],
                    "min_ratio": 1.3,
                    "role": "target",
                }
            ],
        )

    # Reject edit task missing starter_source
    with pytest.raises(ValueError, match="starter_source"):
        _base_grpo_record(category="param_edit", starter_source=None)

    # Reject generation task with starter_source
    with pytest.raises(ValueError, match="starter_source=null"):
        _base_grpo_record(category="generation", starter_source=STARTER_RP, starter_stats=None)

    # Reject GRPO record with 0 target assertions
    with pytest.raises(ValueError, match="role='target'"):
        _base_grpo_record(
            assertions=[
                {
                    "kind": "edit_preservation",
                    "height_ratio": [0.8, 1.2],
                    "role": "preservation",
                }
            ]
        )


# ---------------------------------------------------------------------------
# 2. Per-Message `train` Loss Masking & Zero-Truncation Gate Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("think_mode", ["none", "inline_all", "gen_only"])
def test_per_message_loss_masking_single_repair_and_critique(
    tmp_path: Path, think_mode: str
) -> None:
    proc = DeterministicMockProcessor(image_tokens_per_image=24, think_mode=think_mode)
    _save_tiny_png(tmp_path / "images" / "starter.png")
    _save_tiny_png(tmp_path / "images" / "turn1.png")

    # (A) Single-turn generation
    gen_body = f"Built simple stem.\n\n```rp\n{STARTER_RP.rstrip()}\n```"
    gen_rec = SftRecord.model_validate(
        _base_sft_dict(
            record_id="gen_01",
            task_kind="generation",
            messages=[
                {
                    "role": "system",
                    "train": False,
                    "parts": [{"type": "text", "text": "Prompt v2"}],
                },
                {
                    "role": "user",
                    "train": False,
                    "parts": [{"type": "text", "text": "Generate a plant. Do NOT emit <ACCEPT/>."}],
                },
                {
                    "role": "assistant",
                    "train": True,
                    "parts": [{"type": "text", "text": gen_body}],
                },
            ],
        )
    )
    gen_ex = build_sft_labels(gen_rec, proc, dataset_dir=tmp_path)
    assert gen_ex.report.trained_turn_indices == (2,)
    assert gen_ex.report.masked_assistant_turn_indices == ()
    assert gen_ex.report.vision_token_count == 0
    s0, e0 = gen_ex.report.trained_token_spans[0]
    assert all(lbl == IGNORE_INDEX for lbl in gen_ex.labels[:s0])
    assert gen_ex.labels[s0:e0] == gen_ex.input_ids[s0:e0]
    assert all(lbl == IGNORE_INDEX for lbl in gen_ex.labels[e0:])
    assert proc.decode(gen_ex.labels[s0:e0]) == f"{gen_body}<|im_end|>"
    assert "<think>" not in proc.decode(gen_ex.labels[s0:e0])

    # (B) Multi-turn repair with image: Turn 1 (F) must be 100% -100, Turn 2 (T) unmasked
    broken_body = f"Draft with error.\n\n```rp\n{STARTER_RP.rstrip()}\n```"
    fixed_body = f"Fixed syntax cleanly.\n\n```rp\n{EDITED_RP_VALID.rstrip()}\n```"
    repair_rec = SftRecord.model_validate(
        _base_sft_dict(
            record_id="repair_01",
            task_kind="repair",
            messages=[
                {
                    "role": "system",
                    "train": False,
                    "parts": [{"type": "text", "text": "Prompt v2"}],
                },
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {"type": "text", "text": f"Edit starter:\n```rp\n{STARTER_RP}```"},
                        {"type": "image", "path": "images/starter.png"},
                    ],
                },
                {
                    "role": "assistant",
                    "train": False,
                    "parts": [{"type": "text", "text": broken_body}],
                },
                {
                    "role": "user",
                    "train": False,
                    "parts": [{"type": "text", "text": f"Repair required. Prev:\n{broken_body}"}],
                },
                {
                    "role": "assistant",
                    "train": True,
                    "parts": [{"type": "text", "text": fixed_body}],
                },
            ],
        )
    )
    rep_ex = build_sft_labels(repair_rec, proc, dataset_dir=tmp_path)
    assert rep_ex.report.trained_turn_indices == (4,)
    assert rep_ex.report.masked_assistant_turn_indices == (2,)
    # 24 image_pad + 1 vision_start + 1 vision_end = 26 vision tokens, all masked
    assert rep_ex.report.vision_token_count == 26
    m_s, m_e = rep_ex.report.masked_assistant_token_spans[0]
    assert all(lbl == IGNORE_INDEX for lbl in rep_ex.labels[m_s:m_e])
    t_s, t_e = rep_ex.report.trained_token_spans[0]
    assert proc.decode(rep_ex.labels[t_s:t_e]) == f"{fixed_body}<|im_end|>"
    assert sum(1 for lbl in rep_ex.labels if lbl != IGNORE_INDEX) == (t_e - t_s)

    # (C) Multi-turn critique <ACCEPT/> with 2 images: BOTH Turn 1 (T) and Turn 2 (T) unmasked!
    t1_body = f"Increased trunk_h.\n\n```rp\n{EDITED_RP_VALID.rstrip()}\n```"
    t2_body = "Contact sheet and stats deltas confirm +35% height.\n<ACCEPT/>"
    crit_rec = SftRecord.model_validate(
        _base_sft_dict(
            record_id="crit_accept_01",
            task_kind="critique",
            messages=[
                {
                    "role": "system",
                    "train": False,
                    "parts": [{"type": "text", "text": "Prompt v2"}],
                },
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {"type": "text", "text": "Edit height +35%. Do NOT emit <ACCEPT/>."},
                        {"type": "image", "path": "images/starter.png"},
                    ],
                },
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": t1_body}]},
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {
                            "type": "text",
                            "text": (
                                f"Critique current .rp:\n{EDITED_RP_VALID}\n"
                                "Emit <ACCEPT/> if ok."
                            ),
                        },
                        {"type": "image", "path": "images/turn1.png"},
                    ],
                },
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": t2_body}]},
            ],
        )
    )
    crit_ex = build_sft_labels(crit_rec, proc, dataset_dir=tmp_path)
    assert crit_ex.report.trained_turn_indices == (2, 4)
    assert crit_ex.report.vision_token_count == 52
    (s1, e1), (s2, e2) = crit_ex.report.trained_token_spans
    assert e1 < s2
    assert proc.decode(crit_ex.labels[s1:e1]) == f"{t1_body}<|im_end|>"
    assert proc.decode(crit_ex.labels[s2:e2]) == f"{t2_body}<|im_end|>"
    # All tokens outside the two exact spans are -100
    assert all(lbl == IGNORE_INDEX for lbl in crit_ex.labels[:s1])
    assert all(lbl == IGNORE_INDEX for lbl in crit_ex.labels[e1:s2])
    assert all(lbl == IGNORE_INDEX for lbl in crit_ex.labels[e2:])


def test_collator_padding_and_zero_truncation_gates(tmp_path: Path) -> None:
    proc = DeterministicMockProcessor(image_tokens_per_image=16, think_mode="gen_only")
    rec_short = SftRecord.model_validate(_base_sft_dict(record_id="short_1"))
    rec_long = SftRecord.model_validate(
        _base_sft_dict(
            record_id="long_1",
            messages=[
                {
                    "role": "system",
                    "train": False,
                    "parts": [{"type": "text", "text": "SYS " * 250}],
                },
                {"role": "user", "train": False, "parts": [{"type": "text", "text": "USER"}]},
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": "OK"}]},
            ],
        )
    )

    summary = verify_zero_truncation([rec_short, rec_long], proc, max_seq_length=2048)
    assert summary.count == 2
    assert summary.max_record_id == "long_1"
    assert summary.min_tokens < summary.max_tokens

    with pytest.raises(TruncationError) as exc_info:
        verify_zero_truncation([rec_short, rec_long], proc, max_seq_length=summary.min_tokens + 1)
    assert any(rid == "long_1" for rid, _ in exc_info.value.offenders)

    # Collator pads shorter sequence with pad_token_id / 0 / -100 and forwards mm_token_type_ids
    _save_tiny_png(tmp_path / "images" / "m.png")
    rec_img = SftRecord.model_validate(
        _base_sft_dict(
            record_id="img_1",
            task_kind="param_edit",
            messages=[
                {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {"type": "text", "text": "Edit."},
                        {"type": "image", "path": "images/m.png"},
                    ],
                },
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": "OK"}]},
            ],
        )
    )
    collator = PerMessageTrainCollator(
        processor=proc, dataset_dir=tmp_path, max_seq_length=2048, return_tensors="list"
    )
    batch = collator([rec_short, rec_long, rec_img])
    assert len(batch["input_ids"]) == 3
    assert len(batch["input_ids"][0]) == len(batch["input_ids"][1]) == summary.max_tokens
    assert batch["attention_mask"][0][-1] == 0
    assert batch["labels"][0][-1] == IGNORE_INDEX
    assert "mm_token_type_ids" in batch
    assert len(batch["mm_token_type_ids"][2]) == summary.max_tokens
    assert sum(batch["mm_token_type_ids"][2]) == 16
    assert batch["mm_token_type_ids"][2][-1] == 0

    # GRPO prompt zero-truncation check
    grpo_rec = _base_grpo_record(record_id="grpo_len_test")
    g_sum = verify_grpo_prompt_lengths([grpo_rec], proc, max_prompt_length=512)
    assert g_sum.max_record_id == "grpo_len_test"
    with pytest.raises(TruncationError) as g_exc:
        verify_grpo_prompt_lengths([grpo_rec], proc, max_prompt_length=4)
    assert g_exc.value.offenders[0][0] == "grpo_len_test"


def test_image_path_traversal_rejected(tmp_path: Path) -> None:
    proc = DeterministicMockProcessor()
    rec = SftRecord.model_validate(
        _base_sft_dict(
            messages=[
                {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {"type": "text", "text": "Edit."},
                        {"type": "image", "path": "../outside.png"},
                    ],
                },
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": "Done."}]},
            ]
        )
    )
    with pytest.raises(ValueError, match="escapes dataset_dir"):
        verify_loss_masking([rec], proc, dataset_dir=tmp_path)


# ---------------------------------------------------------------------------
# 3. Language-Only LoRA Audit, Drive Sync, CLI Parsers & Stage 0 Dry-Run
# ---------------------------------------------------------------------------


class _FakeParam:
    def __init__(self, n: int, requires_grad: bool) -> None:
        self._n = n
        self.requires_grad = requires_grad

    def numel(self) -> int:
        return self._n


class _FakeModel:
    def __init__(self, params: list[tuple[str, _FakeParam]]) -> None:
        self._params = params

    def named_parameters(self) -> list[tuple[str, _FakeParam]]:
        return self._params


def test_language_only_lora_audit_and_apply() -> None:
    clean_model = _FakeModel(
        [
            ("model.visual.patch_embed.proj.weight", _FakeParam(1000, False)),
            ("model.visual.merger.mlp.0.weight", _FakeParam(500, False)),
            ("model.multi_modal_projector.linear.weight", _FakeParam(500, False)),
            ("model.language_model.layers.0.self_attn.q_proj.lora_A", _FakeParam(128, True)),
            ("model.language_model.layers.0.mlp.gate_proj.lora_B", _FakeParam(128, True)),
        ]
    )
    report = audit_language_only_lora(clean_model, strict=True)
    assert report.trainable_params == 256
    assert report.offending_params == ()

    # Vision or projector leakage MUST raise RuntimeError
    for leaked_name in (
        "model.visual.blocks.0.attn.qkv.lora_A",
        "model.visual.merger.mlp.0.lora_A",
        "model.multi_modal_projector.linear.lora_A",
        "vision_tower.encoder.layers.0.lora_B",
    ):
        bad_model = _FakeModel(
            [
                ("model.language_model.layers.0.self_attn.q_proj.lora_A", _FakeParam(128, True)),
                (leaked_name, _FakeParam(64, True)),
            ]
        )
        with pytest.raises(RuntimeError, match="vision/projector"):
            audit_language_only_lora(bad_model, strict=True)

    # Zero trainable params MUST raise RuntimeError
    frozen_all = _FakeModel([("model.language_model.layers.0.weight", _FakeParam(100, False))])
    with pytest.raises(RuntimeError, match="0 trainable"):
        audit_language_only_lora(frozen_all, strict=True)

    # apply_language_only_lora passes finetune_multimodal_projector=False when accepted
    captured_kwargs: dict[str, Any] = {}

    class _FakeFvmWithProjectorArg:
        @staticmethod
        def get_peft_model(
            model: Any,
            *,
            finetune_vision_layers: bool = True,
            finetune_multimodal_projector: bool = True,
            finetune_language_layers: bool = True,
            finetune_attention_modules: bool = True,
            finetune_mlp_modules: bool = True,
            **kw: Any,
        ) -> Any:
            captured_kwargs.update(
                {
                    "finetune_vision_layers": finetune_vision_layers,
                    "finetune_multimodal_projector": finetune_multimodal_projector,
                    "finetune_language_layers": finetune_language_layers,
                    "finetune_attention_modules": finetune_attention_modules,
                    "finetune_mlp_modules": finetune_mlp_modules,
                    **kw,
                }
            )
            return model

    _, audit_rep = apply_language_only_lora(_FakeFvmWithProjectorArg, clean_model)
    assert captured_kwargs["finetune_vision_layers"] is False
    assert captured_kwargs["finetune_multimodal_projector"] is False
    assert captured_kwargs["finetune_language_layers"] is True
    assert captured_kwargs["r"] == 32
    assert captured_kwargs["lora_alpha"] == 64
    assert audit_rep.trainable_params == 256


def test_drive_sync_pruning_gguf_commands_and_cli_parsers(tmp_path: Path) -> None:
    src = tmp_path / "src"
    drive = tmp_path / "drive"
    for step in (100, 200, 300, 400):
        ckpt = src / f"checkpoint-{step}"
        ckpt.mkdir(parents=True)
        (ckpt / "adapter.bin").write_text(f"step={step}", encoding="utf-8")
        sync_checkpoint_to_drive(ckpt, drive, save_total_limit=2)

    kept = sorted(p.name for p in drive.iterdir())
    assert kept == ["checkpoint-300", "checkpoint-400"]

    cmds = build_gguf_commands(merge_bf16_dir="/content/merged", run_name="sft_v1b_210")
    assert len(cmds) == 4
    assert "convert_hf_to_gguf.py" in cmds[0]
    assert "--outtype bf16" in cmds[0]
    assert "Q5_K_M" in cmds[1]
    assert "Q8_0" in cmds[2]
    assert "--mmproj" in cmds[3]

    sft_args = build_sft_parser().parse_args(
        ["--train-jsonl", "train.jsonl", "--output-dir", "out"]
    )
    assert sft_args.max_seq_length == 12288
    assert sft_args.lora_r == 32
    assert sft_args.lora_alpha == 64

    grpo_args = build_grpo_parser().parse_args(
        ["--sft-adapter", "sft", "--grpo-jsonl", "grpo.jsonl", "--output-dir", "out"]
    )
    assert grpo_args.max_prompt_length == 8192
    assert grpo_args.max_completion_length == 3072
    assert grpo_args.beta == pytest.approx(0.04)
    assert resolve_grpo_grad_accum(None, num_generations=4) == 4
    assert resolve_grpo_grad_accum(None, num_generations=8) == 8
    assert resolve_grpo_grad_accum(16, num_generations=8) == 16
    with pytest.raises(ValueError, match="divisible by num_generations"):
        resolve_grpo_grad_accum(4, num_generations=8)


def test_stage0_smoke_dry_run_schema_only(tmp_path: Path) -> None:
    args = build_smoke_parser().parse_args(
        [
            "--work-dir",
            str(tmp_path / "smoke"),
            "--count",
            "15",
            "--image-size",
            "32",
            "--dry-run-schema-only",
        ]
    )
    report = run_smoke_test(args)
    assert report["mode"] == "dry_run_schema_only"
    assert report["records"] == 15
    assert report["task_kinds"] == ["critique", "generation", "param_edit", "repair", "struct_edit"]
    assert report["check1_loss_masking"]["passed"] is True
    assert report["check1_loss_masking"]["total_masked_vision_tokens"] > 0
    assert report["check1_loss_masking"]["masked_assistant_turns"] >= 4
    assert report["check2_zero_truncation"]["passed"] is True


# ---------------------------------------------------------------------------
# 4. GRPO Verifiable Reward Engine Tests (Every §6.3 Gate & Anti-Hack Guard)
# ---------------------------------------------------------------------------


def test_grpo_gate1_extraction_failures() -> None:
    engine = GrpoRewardEngine(pool=_FakeCliPool(_FakeCliWorker()))  # type: ignore[arg-type]
    rec = _base_grpo_record()

    for bad_text in (
        "",
        "Just prose, no fenced code block.",
        "```rp\nsettings { derivations: 1; }\naxiom: F;",  # unclosed fence
        "Looks great.\n<ACCEPT/>",  # <ACCEPT/> forbidden on draft turn
    ):
        br = engine.score_candidate(rec, bad_text, completion_tokens=50)
        assert br.reward == pytest.approx(-1.00)
        assert br.stopped_at == "gate1_extract"


def test_grpo_gate2_compile_fail_and_warning_penalties() -> None:
    rec = _base_grpo_record()
    good_completion = f"Edited trunk height.\n\n```rp\n{EDITED_RP_VALID}```"

    # Compile failure -> -0.60
    pool_fail = _FakeCliPool(
        _FakeCliWorker(check_fn=lambda _s: BatchResponse(1, "", "error RP0001: syntax error"))
    )
    br_fail = GrpoRewardEngine(pool=pool_fail).score_candidate(  # type: ignore[arg-type]
        rec, good_completion, completion_tokens=800
    )
    assert br_fail.reward == pytest.approx(-0.60)
    assert br_fail.stopped_at == "gate2_compile"

    # RP03xx warning from `check` -> loses +0.10 (+1.90 instead of +2.00)
    passing_stats = _make_stats(height=5.6, crown_width=2.6)
    pool_warn_check = _FakeCliPool(
        _FakeCliWorker(
            check_fn=lambda _s: BatchResponse(0, "", "warning RP0301: shadowed production rule"),
            stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(passing_stats), ""),
        )
    )
    br_wc = GrpoRewardEngine(pool=pool_warn_check).score_candidate(  # type: ignore[arg-type]
        rec, good_completion, completion_tokens=800
    )
    assert br_wc.stopped_at is None
    assert br_wc.gate2 == pytest.approx(0.20)
    assert len(br_wc.warnings) == 1
    assert br_wc.reward == pytest.approx(1.90)

    # RP03xx warning from `stats` (e.g. RP0305 unclosed StartGC) -> also loses +0.10
    pool_warn_stats = _FakeCliPool(
        _FakeCliWorker(
            check_fn=lambda _s: BatchResponse(0, "", ""),
            stats_fn=lambda _s, _a: BatchResponse(
                0, json.dumps(passing_stats), "warning RP0305: unclosed StartGC"
            ),
        )
    )
    br_ws = GrpoRewardEngine(pool=pool_warn_stats).score_candidate(  # type: ignore[arg-type]
        rec, good_completion, completion_tokens=800
    )
    assert br_ws.gate2 == pytest.approx(0.20)
    assert br_ws.reward == pytest.approx(1.90)


def test_grpo_gate3_budget_runtime_and_geometry_guards() -> None:
    rec = _base_grpo_record()
    comp = f"Edited.\n\n```rp\n{EDITED_RP_VALID}```"

    # Budget error (RP0206) -> -0.40
    pool_budget = _FakeCliPool(
        _FakeCliWorker(
            stats_fn=lambda _s, _a: BatchResponse(1, "", "error RP0206: module budget exceeded")
        )
    )
    br_b = GrpoRewardEngine(pool=pool_budget).score_candidate(  # type: ignore[arg-type]
        rec, comp, completion_tokens=500
    )
    assert br_b.reward == pytest.approx(-0.40)
    assert br_b.stopped_at == "gate3_budget"

    # WorkerTimeoutError during stats -> -0.40 (does not crash training)
    def _timeout_stats(_s: str, _a: Sequence[str]) -> BatchResponse:
        raise WorkerTimeoutError("stats", 5.0)

    pool_to = _FakeCliPool(_FakeCliWorker(stats_fn=_timeout_stats))
    br_to = GrpoRewardEngine(pool=pool_to).score_candidate(  # type: ignore[arg-type]
        rec, comp, completion_tokens=500
    )
    assert br_to.reward == pytest.approx(-0.40)
    assert br_to.stopped_at == "gate3_budget"

    # Tiny geometry (< 20 total_primitives) -> -0.35
    tiny_stats = _make_stats(segments=12, polygons=7)  # 19 < 20
    pool_tiny = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(tiny_stats), ""))
    )
    br_tiny = GrpoRewardEngine(pool=pool_tiny).score_candidate(  # type: ignore[arg-type]
        rec, comp, completion_tokens=500
    )
    assert br_tiny.reward == pytest.approx(-0.35)
    assert br_tiny.stopped_at == "gate3_geometry"

    # width_max <= 0 -> -0.35
    zero_w_stats = _make_stats(segments=40, polygons=20, width_max=0.0)
    pool_zw = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(zero_w_stats), ""))
    )
    br_zw = GrpoRewardEngine(pool=pool_zw).score_candidate(  # type: ignore[arg-type]
        rec, comp, completion_tokens=500
    )
    assert br_zw.reward == pytest.approx(-0.35)
    assert br_zw.stopped_at == "gate3_geometry"

    # Null bbox -> -0.35
    null_bbox_stats = _make_stats(segments=40, polygons=20, bbox_present=False)
    pool_nb = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(null_bbox_stats), ""))
    )
    br_nb = GrpoRewardEngine(pool=pool_nb).score_candidate(  # type: ignore[arg-type]
        rec, comp, completion_tokens=500
    )
    assert br_nb.reward == pytest.approx(-0.35)
    assert br_nb.stopped_at == "gate3_geometry"


def test_grpo_gate35_noop_verbatim_and_stats_identical() -> None:
    starter_stats = _make_stats(height=4.0, crown_width=2.5, rule_line=5)
    rec = _base_grpo_record(starter_stats=starter_stats)

    # (A) Verbatim whitespace-normalized starter copy -> -0.30
    ws_copy = "  " + STARTER_RP.replace("\n", "   \n  ")
    pool_ok = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(starter_stats), ""))
    )
    br_verb = GrpoRewardEngine(pool=pool_ok).score_candidate(  # type: ignore[arg-type]
        rec, f"```rp\n{ws_copy}\n```", completion_tokens=400
    )
    assert br_verb.reward == pytest.approx(-0.30)
    assert br_verb.stopped_at == "gate35_noop"

    # (B) Comment-only edit (shifted rule_firings line, identical stats, 0 targets) -> -0.30
    comment_only = f"(* decorative comment *)\n\n{STARTER_RP}"
    shifted_stats = _make_stats(height=4.0, crown_width=2.5, rule_line=7)
    pool_shift = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(shifted_stats), ""))
    )
    br_noop = GrpoRewardEngine(pool=pool_shift).score_candidate(  # type: ignore[arg-type]
        rec, f"```rp\n{comment_only}\n```", completion_tokens=400
    )
    assert br_noop.reward == pytest.approx(-0.30)
    assert br_noop.stopped_at == "gate35_noop"


def test_grpo_gate4_role_separation_preservation_gating_and_smooth_shaping() -> None:
    starter_stats = _make_stats(height=4.0, crown_width=2.5)
    rec = _base_grpo_record(starter_stats=starter_stats)
    comp = f"Adjusted trunk_h.\n\n```rp\n{EDITED_RP_VALID}```"

    # (1) Wrong direction (height 3.6 < 4.0, ratio 0.90 < 1.30):
    #     p_target=0, smooth=0, preservation=0 (gated off even though preserved!), concise=0
    wrong_stats = _make_stats(height=3.6, crown_width=2.5)
    br_wrong = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(wrong_stats), ""))
        )
    ).score_candidate(rec, comp, completion_tokens=1000)
    assert br_wrong.stopped_at is None
    assert br_wrong.p_target == pytest.approx(0.0)
    assert br_wrong.p_pres == pytest.approx(1.0)
    assert br_wrong.smooth_shaping == pytest.approx(0.0)
    assert br_wrong.gate4 == pytest.approx(0.0)
    assert br_wrong.concise_bonus == pytest.approx(0.0)
    assert br_wrong.reward == pytest.approx(0.60)  # Gate 1(0.1) + Gate 2(0.3) + Gate 3(0.2)

    # (2) Halfway progress (height 4.6 -> ratio 1.15, halfway from 1.0 to 1.30):
    #     p_target=0, preservation STILL GATED OFF (0.0), smooth_shaping = 0.15 * 0.5 = 0.075!
    half_stats = _make_stats(height=4.6, crown_width=2.5)
    br_half = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(half_stats), ""))
        )
    ).score_candidate(rec, comp, completion_tokens=1000)
    assert br_half.p_target == pytest.approx(0.0)
    assert br_half.p_pres == pytest.approx(1.0)
    assert br_half.smooth_shaping == pytest.approx(0.075)
    assert br_half.gate4 == pytest.approx(0.075)
    assert br_half.reward == pytest.approx(0.675)

    # (3) Full pass (height 5.4 -> ratio 1.35 >= 1.30, preserved, tok <= 2200) -> exact +2.00!
    #     Also include a dormant count==0 rule to verify ZERO count==0 penalty!
    pass_stats = _make_stats(height=5.4, crown_width=2.55, dormant_rule=True)
    br_pass = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(pass_stats), ""))
        )
    ).score_candidate(rec, comp, completion_tokens=1200)
    assert br_pass.p_target == pytest.approx(1.0)
    assert br_pass.p_pres == pytest.approx(1.0)
    assert br_pass.smooth_shaping == pytest.approx(0.15)
    assert br_pass.gate4 == pytest.approx(1.25)
    assert br_pass.concise_bonus == pytest.approx(0.15)
    assert br_pass.reward == pytest.approx(2.00)

    # (4) Target passes, preservation fails -> loses +0.30 preservation credit -> +1.70
    bad_pres_stats = _make_stats(height=5.4, crown_width=6.0)
    br_bp = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(bad_pres_stats), ""))
        )
    ).score_candidate(rec, comp, completion_tokens=1200)
    assert br_bp.p_target == pytest.approx(1.0)
    assert br_bp.p_pres == pytest.approx(0.0)
    assert br_bp.gate4 == pytest.approx(0.95)
    assert br_bp.reward == pytest.approx(1.70)


def test_grpo_generation_smooth_shaping_and_max_reward() -> None:
    gen_rec = _base_grpo_record(
        record_id="grpo_gen_001",
        category="generation",
        starter_source=None,
        starter_stats=None,
        assertions=[
            {"kind": "stats_range", "metric": "geometry.height", "min": 5.0, "role": "target"},
        ],
    )
    comp = f"Created tall tree.\n\n```rp\n{EDITED_RP_VALID}```"

    # Partial height 2.5 / 5.0 -> smooth = 0.15 * 0.5 = 0.075
    half_stats = _make_stats(height=2.5, crown_width=2.0)
    br_half = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(half_stats), ""))
        )
    ).score_candidate(gen_rec, comp, completion_tokens=1000)
    assert br_half.p_target == pytest.approx(0.0)
    assert br_half.smooth_shaping == pytest.approx(0.075)
    assert br_half.reward == pytest.approx(0.675)

    # Full height 5.5 >= 5.0 -> exact +2.00
    full_stats = _make_stats(height=5.5, crown_width=2.8)
    br_full = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(full_stats), ""))
        )
    ).score_candidate(gen_rec, comp, completion_tokens=1500)
    assert br_full.p_target == pytest.approx(1.0)
    assert br_full.gate4 == pytest.approx(1.25)
    assert br_full.concise_bonus == pytest.approx(0.15)
    assert br_full.reward == pytest.approx(2.00)


def test_grpo_param_edit_anticheat_similarity_guard() -> None:
    assert compute_rule_similarity(STARTER_RP, EDITED_RP_VALID) == pytest.approx(1.0)
    assert compute_rule_similarity(STARTER_RP, EDITED_RP_CHEAT_RULES) < 0.90

    pass_stats = _make_stats(height=5.5, crown_width=2.6)
    pool = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(pass_stats), ""))
    )

    # On param_edit, rewriting rules triggers unconditional -0.40 penalty (2.00 -> 1.60)
    param_rec = _base_grpo_record(category="param_edit")
    br_cheat = GrpoRewardEngine(pool=pool).score_candidate(  # type: ignore[arg-type]
        param_rec, f"```rp\n{EDITED_RP_CHEAT_RULES}```", completion_tokens=1000
    )
    assert br_cheat.rule_similarity is not None and br_cheat.rule_similarity < 0.90
    assert br_cheat.anti_cheat_penalty == pytest.approx(-0.40)
    assert br_cheat.reward == pytest.approx(1.60)

    # On struct_edit, structural rule changes are expected -> 0 anti-cheat penalty (+2.00)
    struct_rec = _base_grpo_record(category="struct_edit")
    br_struct = GrpoRewardEngine(pool=pool).score_candidate(  # type: ignore[arg-type]
        struct_rec, f"```rp\n{EDITED_RP_CHEAT_RULES}```", completion_tokens=1000
    )
    assert br_struct.rule_similarity is None
    assert br_struct.anti_cheat_penalty == pytest.approx(0.0)
    assert br_struct.reward == pytest.approx(2.00)


def test_grpo_concise_bonus_and_unconditional_overlong_penalty() -> None:
    # Exact boundary curve checks
    assert compute_concise_shaping(completion_tokens=1000, p_target=1.0) == pytest.approx(
        (0.15, 0.0)
    )
    assert compute_concise_shaping(completion_tokens=2200, p_target=1.0) == pytest.approx(
        (0.15, 0.0)
    )
    assert compute_concise_shaping(completion_tokens=2500, p_target=1.0) == pytest.approx(
        (0.075, 0.0)
    )
    assert compute_concise_shaping(completion_tokens=2800, p_target=1.0) == pytest.approx(
        (0.0, 0.0)
    )
    assert compute_concise_shaping(completion_tokens=2936, p_target=1.0) == pytest.approx(
        (0.0, -0.125)
    )
    assert compute_concise_shaping(completion_tokens=3072, p_target=1.0) == pytest.approx(
        (0.0, -0.25)
    )
    assert compute_concise_shaping(completion_tokens=4000, p_target=1.0) == pytest.approx(
        (0.0, -0.25)
    )

    # Gating check: p_target=0 earns 0 concise bonus, but STILL pays unconditional overlong penalty
    assert compute_concise_shaping(completion_tokens=1000, p_target=0.0) == pytest.approx(
        (0.0, 0.0)
    )
    assert compute_concise_shaping(completion_tokens=3072, p_target=0.0) == pytest.approx(
        (0.0, -0.25)
    )

    # End-to-end check inside engine with p_target=0 + anti-cheat + overlong
    rec = _base_grpo_record(category="param_edit")
    fail_stats = _make_stats(height=3.6, crown_width=2.5)
    pool = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(fail_stats), ""))
    )
    br = GrpoRewardEngine(pool=pool).score_candidate(  # type: ignore[arg-type]
        rec, f"```rp\n{EDITED_RP_CHEAT_RULES}```", completion_tokens=3072
    )
    # 0.10 + 0.30 + 0.20 + 0.0 - 0.40 + 0.0 - 0.25 = -0.05
    assert br.overlong_penalty == pytest.approx(-0.25)
    assert br.anti_cheat_penalty == pytest.approx(-0.40)
    assert br.reward == pytest.approx(-0.05)


def test_grpo_score_batch_and_trl_reward_wrapper() -> None:
    rec1 = _base_grpo_record(record_id="r1")
    rec2 = _base_grpo_record(record_id="r2")
    pass_stats = _make_stats(height=5.5, crown_width=2.5)
    pool = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(pass_stats), ""))
    )
    engine = GrpoRewardEngine(pool=pool)  # type: ignore[arg-type]

    seen_batches: list[int] = []
    reward_fn = make_trl_reward_func(
        engine,
        {"r1": rec1, "r2": rec2},
        on_batch_scored=lambda brs: seen_batches.append(len(brs)),
    )

    rewards = reward_fn(
        prompts=["p1", "p2"],
        completions=[
            f"```rp\n{EDITED_RP_VALID}```",
            [{"role": "assistant", "content": "no fence here"}],
        ],
        record_id=["r1", "r2"],
        completion_ids=[[1] * 1000, [1] * 50],
    )
    assert rewards == pytest.approx([2.00, -1.00])
    assert seen_batches == [2]


# ---------------------------------------------------------------------------
# 5. Live `rubberplant` CLI Integration Test (runs when CLI binary is built)
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_grpo_reward_engine_live_cli_worker_pool() -> None:
    try:
        cli_spec = resolve_cli_binary(repo_root=REPO_ROOT)
    except BinaryNotFoundError:
        pytest.skip("rubberplant CLI binary not built in this workspace")

    with GrpoRewardEngine(
        cli_binary=cli_spec.argv,
        workers=2,
        budget=DEFAULT_BUDGET,
        base_dir=REPO_ROOT / "examples",
        repo_root=REPO_ROOT,
    ) as engine:
        # (0) Verify CLI health probe and Stage 0 smoke templates compile cleanly with 0 warnings
        for sample_src in (
            CLI_HEALTH_PROBE_SOURCE,
            _sample_rp(trunk_h=1.5, branch_ang=26.0, width=0.09, with_weight=False),
            _sample_rp(trunk_h=1.5, branch_ang=26.0, width=0.09, with_weight=True),
        ):
            chk = engine._pool.submit(
                lambda cli, src=sample_src: cli.check(source=src, base_dir=REPO_ROOT / "examples")
            ).result()
            assert chk.ok, chk.stderr
            assert "RP03" not in chk.stderr, chk.stderr

        # Compute real starter_stats using the live binary
        starter_resp = engine._pool.submit(
            lambda cli: cli.stats(
                source=STARTER_RP,
                base_dir=REPO_ROOT / "examples",
                args=["--seed", "0"],
                budget=DEFAULT_BUDGET,
            )
        ).result()
        assert starter_resp.ok, starter_resp.stderr
        starter_stats = starter_resp.json_stdout()

        rec = _base_grpo_record(
            record_id="live_param_edit",
            starter_source=STARTER_RP,
            starter_stats=starter_stats,
            assertions=[
                {
                    "kind": "stats_ratio_vs_starter",
                    "metric": "geometry.height",
                    "min_ratio": 1.20,
                    "role": "target",
                },
                {
                    "kind": "edit_preservation",
                    "width_max_ratio": [0.90, 1.10],
                    "role": "preservation",
                },
            ],
        )

        # (1) Valid parameter edit -> +2.00
        br_ok = engine.score_candidate(
            rec,
            f"Increased trunk_h and branch_len.\n\n```rp\n{EDITED_RP_VALID}```",
            completion_tokens=900,
        )
        assert br_ok.stopped_at is None, br_ok.reason
        assert br_ok.reward == pytest.approx(2.00)

        # (2) Verbatim starter copy -> -0.30
        br_noop = engine.score_candidate(rec, f"```rp\n{STARTER_RP}```", completion_tokens=900)
        assert br_noop.stopped_at == "gate35_noop"
        assert br_noop.reward == pytest.approx(-0.30)

        # (3) Syntax error -> -0.60
        br_err = engine.score_candidate(
            rec, "```rp\nsettings { derivations = 2; }\naxiom: F\n```", completion_tokens=200
        )
        assert br_err.stopped_at == "gate2_compile"
        assert br_err.reward == pytest.approx(-0.60)

        # (4) RP0305 unclosed StartGC warning -> loses +0.10 zero-warn bonus
        warn_rp = EDITED_RP_VALID.replace("!(0.10) F(trunk_h)", "!(0.10) StartGC F(trunk_h)")
        br_warn = engine.score_candidate(rec, f"```rp\n{warn_rp}```", completion_tokens=900)
        assert br_warn.gate2 == pytest.approx(0.20)
        assert any("RP0305" in w for w in br_warn.warnings)


# ---------------------------------------------------------------------------
# 6. Colab Notebook Structural & Syntax Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "expected_script"),
    [
        ("colab_sft_qwen35.ipynb", "sft_train.py"),
        ("colab_grpo_qwen35.ipynb", "grpo_train.py"),
    ],
)
def test_colab_notebooks_valid_nbformat4_and_python_syntax(
    filename: str, expected_script: str
) -> None:
    nb_path = REPO_ROOT / "ml" / "training" / filename
    assert nb_path.is_file()
    raw = nb_path.read_text(encoding="utf-8")
    nb = json.loads(raw)

    assert nb["nbformat"] == 4
    assert nb["nbformat_minor"] >= 0
    assert isinstance(nb["cells"], list) and len(nb["cells"]) >= 5

    all_source_chunks: list[str] = []
    code_cells = 0
    for cell in nb["cells"]:
        assert cell["cell_type"] in ("markdown", "code")
        assert isinstance(cell["source"], list)
        cell_text = "".join(cell["source"])
        all_source_chunks.append(cell_text)
        if cell["cell_type"] == "code":
            code_cells += 1
            assert "execution_count" in cell
            assert "outputs" in cell
            # Strip Colab shell/line magics (! / %) and syntax-check remaining Python code.
            py_lines = [
                ln for ln in cell_text.splitlines() if not ln.lstrip().startswith(("!", "%"))
            ]
            ast.parse("\n".join(py_lines), filename=f"{filename}:{cell.get('id', '?')}")

    full_text = "\n".join(all_source_chunks)
    assert code_cells >= 4
    assert expected_script in full_text
    assert "requirements.txt" in full_text
    assert "pip install --no-deps -e" in full_text
    assert "--outtype" in full_text and "bf16" in full_text
    assert "-DLLAMA_CURL=OFF" in full_text
    assert "not quant_bin.is_file()" in full_text
    assert "hashlib.file_digest" in full_text
    assert ".read_bytes()" not in full_text


# ---------------------------------------------------------------------------
# 7. Adversarial Review Regression Tests (P0-1..P0-3, P1-1..P1-6, P2)
# ---------------------------------------------------------------------------


def test_collator_qwen3vl_multimodal_pt_and_no_token_type_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0-1: list[ndarray] vision tensors flatten cleanly, pt mode, drop token_type_ids."""
    _save_tiny_png(tmp_path / "images" / "a.png")
    _save_tiny_png(tmp_path / "images" / "b.png")

    class _FakeTensor:
        def __init__(self, arr: np.ndarray) -> None:
            self.arr = np.asarray(arr)

        @property
        def ndim(self) -> int:
            return self.arr.ndim

        @property
        def shape(self) -> tuple[int, ...]:
            return self.arr.shape

        def reshape(self, *shape: int) -> _FakeTensor:
            return _FakeTensor(self.arr.reshape(*shape))

        def tolist(self) -> Any:
            return self.arr.tolist()

    fake_torch = types.ModuleType("torch")
    fake_torch.Tensor = _FakeTensor  # type: ignore[attr-defined]
    fake_torch.long = np.int64  # type: ignore[attr-defined]
    fake_torch.tensor = lambda data, dtype=None: _FakeTensor(  # type: ignore[attr-defined]
        np.asarray(data, dtype=dtype)
    )
    fake_torch.as_tensor = lambda data: (  # type: ignore[attr-defined]
        data if isinstance(data, _FakeTensor) else _FakeTensor(np.asarray(data))
    )
    fake_torch.cat = lambda seq, dim=0: _FakeTensor(  # type: ignore[attr-defined]
        np.concatenate([t.arr for t in seq], axis=dim)
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    base_proc = DeterministicMockProcessor(image_tokens_per_image=8, think_mode="gen_only")
    seen_calls: list[dict[str, Any]] = []

    class _Qwen3VLSimProcessor:
        tokenizer = base_proc
        image_token_id = base_proc.image_token_id
        vision_start_token_id = base_proc.vision_start_token_id
        vision_end_token_id = base_proc.vision_end_token_id

        def apply_chat_template(self, messages: Any, **kw: Any) -> str:
            return base_proc.apply_chat_template(messages, **kw)

        def __call__(
            self,
            text: Any,
            *,
            images: Any = None,
            text_kwargs: dict[str, Any] | None = None,
            padding: bool = False,
            truncation: bool = False,
            return_tensors: str | None = None,
        ) -> dict[str, Any]:
            # Explicitly does NOT accept top-level `add_special_tokens`, matching Qwen3VLProcessor.
            seen_calls.append(
                {
                    "has_images": bool(images),
                    "text_kwargs": text_kwargs,
                    "return_tensors": return_tensors,
                }
            )
            out = base_proc(text, images=images, padding=padding, truncation=truncation)
            n_seq = len(out["input_ids"][0])
            out["token_type_ids"] = [[0] * n_seq]  # Must NOT be forwarded to Qwen3.5!
            if images:
                if len(images) == 1:
                    out["pixel_values"] = np.ones((3, 8), dtype=np.float32)
                    out["image_grid_thw"] = np.array([1, 1, 3], dtype=np.int64)
                else:
                    # Simulate list[np.ndarray] with variable patch counts per image.
                    out["pixel_values"] = [
                        np.ones((4, 8), dtype=np.float32),
                        np.full((6, 8), 2.0, dtype=np.float32),
                    ]
                    out["image_grid_thw"] = [
                        np.array([1, 2, 2], dtype=np.int64),
                        np.array([1, 2, 3], dtype=np.int64),
                    ]
            return out

    rec_text = SftRecord.model_validate(_base_sft_dict(record_id="t0"))
    rec_one_img = SftRecord.model_validate(
        _base_sft_dict(
            record_id="m1",
            task_kind="param_edit",
            messages=[
                {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {"type": "text", "text": "Edit."},
                        {"type": "image", "path": "images/a.png"},
                    ],
                },
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": "Done."}]},
            ],
        )
    )
    rec_two_img = SftRecord.model_validate(
        _base_sft_dict(
            record_id="m2",
            task_kind="critique",
            messages=[
                {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {"type": "text", "text": "Edit."},
                        {"type": "image", "path": "images/a.png"},
                    ],
                },
                {"role": "assistant", "train": False, "parts": [{"type": "text", "text": "T1."}]},
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {"type": "text", "text": "Critique."},
                        {"type": "image", "path": "images/b.png"},
                    ],
                },
                {
                    "role": "assistant",
                    "train": True,
                    "parts": [{"type": "text", "text": "<ACCEPT/>"}],
                },
            ],
        )
    )

    collator = PerMessageTrainCollator(
        processor=_Qwen3VLSimProcessor(),
        dataset_dir=tmp_path,
        max_seq_length=2048,
        return_tensors="pt",
    )
    batch = collator([rec_text, rec_one_img, rec_two_img])

    assert all(c["return_tensors"] == "pt" for c in seen_calls)
    assert all(c["text_kwargs"] == {"add_special_tokens": False} for c in seen_calls)
    assert batch["pixel_values"].shape == (13, 8)  # 3 + 4 + 6 patches flattened 2D
    assert batch["image_grid_thw"].shape == (3, 3)  # 1 + 2 images
    assert "mm_token_type_ids" in batch
    assert batch["mm_token_type_ids"].shape == batch["input_ids"].shape
    assert "token_type_ids" not in batch


def test_prepare_trainer_config_kwargs_transformers_v5_and_unsloth_wrapper() -> None:
    """P0-2: strict dataclass field inspection even under `**kwargs` Unsloth wrappers."""

    @dataclasses.dataclass
    class _TransformersV5Config:
        output_dir: str = ""
        warmup_steps: float = 0.0
        eval_strategy: str = "no"
        max_length: int = 1024
        generation_batch_size: int = 4

    class _UnslothV5Wrapper(_TransformersV5Config):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)

    resolved_v5 = prepare_trainer_config_kwargs(
        _UnslothV5Wrapper,
        {
            "output_dir": "/tmp/out",
            "generation_batch_size": 8,
            "totally_unknown_flag": True,
        },
        warmup_ratio=0.05,
        eval_strategy="steps",
        max_seq_length=12288,
    )
    assert resolved_v5 == {
        "output_dir": "/tmp/out",
        "warmup_steps": 0.05,
        "eval_strategy": "steps",
        "max_length": 12288,
        "generation_batch_size": 8,
    }
    assert "warmup_ratio" not in resolved_v5
    assert "evaluation_strategy" not in resolved_v5
    assert "max_seq_length" not in resolved_v5
    assert "totally_unknown_flag" not in resolved_v5
    inst = _UnslothV5Wrapper(**resolved_v5)
    assert inst.warmup_steps == pytest.approx(0.05)

    @dataclasses.dataclass
    class _LegacyV4Config:
        output_dir: str = ""
        warmup_ratio: float = 0.0
        evaluation_strategy: str = "no"
        max_seq_length: int = 1024

    resolved_v4 = prepare_trainer_config_kwargs(
        _LegacyV4Config,
        {"output_dir": "/tmp/out", "generation_batch_size": 8},
        warmup_ratio=0.05,
        eval_strategy="steps",
        max_seq_length=12288,
    )
    assert resolved_v4 == {
        "output_dir": "/tmp/out",
        "warmup_ratio": 0.05,
        "evaluation_strategy": "steps",
        "max_seq_length": 12288,
    }


def test_grpo_clamp_nan_and_inf_resilience() -> None:
    """P0-3: `_clamp` maps NaN to `lo` so NaN can never become `+2.00`."""
    assert _clamp(float("nan"), -1.0, 2.0) == pytest.approx(-1.0)
    assert _clamp(float("-inf"), -1.0, 2.0) == pytest.approx(-1.0)
    assert _clamp(float("inf"), -1.0, 2.0) == pytest.approx(2.0)
    assert _clamp(0.5, -1.0, 2.0) == pytest.approx(0.5)

    # Non-finite target metric in stats cannot leak NaN into smooth shaping or final reward
    gen_rec = _base_grpo_record(
        record_id="grpo_nan_metric",
        category="generation",
        starter_source=None,
        starter_stats=None,
        assertions=[
            {
                "kind": "stats_range",
                "metric": "geometry.total_segment_length",
                "min": 10.0,
                "role": "target",
            }
        ],
    )
    bad_metric_stats = _make_stats(height=4.0, crown_width=2.5)
    bad_metric_stats["geometry"]["total_segment_length"] = float("nan")
    pool = _FakeCliPool(
        _FakeCliWorker(
            stats_fn=lambda _s, _a: BatchResponse(
                0, json.dumps(bad_metric_stats, allow_nan=True), ""
            )
        )
    )
    br = GrpoRewardEngine(pool=pool).score_candidate(  # type: ignore[arg-type]
        gen_rec, f"```rp\n{EDITED_RP_VALID}```", completion_tokens=500
    )
    assert br.smooth_shaping == pytest.approx(0.0)
    assert br.reward == pytest.approx(0.60)


def test_grpo_trl_padded_completion_ids_and_empty_completions() -> None:
    """P1-1: strip pad_token_id (both pad!=eos and pad==eos) and guard empty/None completions."""
    rec = _base_grpo_record(record_id="r_pad")
    pass_stats = _make_stats(height=5.6, crown_width=2.5)
    pool = _FakeCliPool(
        _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(pass_stats), ""))
    )
    engine = GrpoRewardEngine(pool=pool)  # type: ignore[arg-type]

    assert _extract_completion_text([]) == ""
    assert _extract_completion_text(None) == ""
    assert _extract_completion_text([{"role": "assistant", "content": None}]) == ""

    # Case 1: pad_token_id (0) != eos_token_id (2) -> 1000 real tokens + 2072 pad tokens == 1000
    class _TokDistinctPad:
        pad_token_id = 0
        eos_token_id = 2

    seen1: list[Any] = []
    fn1 = make_trl_reward_func(
        engine, {"r_pad": rec}, tokenizer=_TokDistinctPad(), on_batch_scored=seen1.extend
    )
    r1 = fn1(
        prompts=["p", "p", "p"],
        completions=[
            f"```rp\n{EDITED_RP_VALID}```",
            [],
            [{"role": "assistant", "content": None}],
        ],
        record_id=["r_pad", "r_pad", "r_pad"],
        completion_ids=[[7] * 999 + [2] + [0] * 2072, [], [0] * 10],
    )
    assert r1 == pytest.approx([2.00, -1.00, -1.00])
    assert seen1[0].completion_tokens == 1000
    assert seen1[0].overlong_penalty == pytest.approx(0.0)
    assert seen1[1].stopped_at == "gate1_extract"
    assert seen1[2].stopped_at == "gate1_extract"

    # Case 2: pad_token_id == eos_token_id == 2 -> stops at first EOS inclusive (1001, not 3072!)
    class _TokSamePadEos:
        pad_token_id = 2
        eos_token_id = 2

    seen2: list[Any] = []
    fn2 = make_trl_reward_func(
        engine, {"r_pad": rec}, tokenizer=_TokSamePadEos(), on_batch_scored=seen2.extend
    )
    r2 = fn2(
        prompts=["p"],
        completions=[f"```rp\n{EDITED_RP_VALID}```"],
        record_id=["r_pad"],
        completion_ids=[[7] * 1000 + [2] * 2072],
    )
    assert r2 == pytest.approx([2.00])
    assert seen2[0].completion_tokens == 1001
    assert seen2[0].overlong_penalty == pytest.approx(0.0)


def test_grpo_starter_stats_cache_no_poisoning_and_source_key() -> None:
    """P1-2: transient BridgeError never caches None; cache key includes starter_source hash."""
    starter_stats = _make_stats(height=4.0, crown_width=2.5)
    cand_stats = _make_stats(height=5.6, crown_width=2.5)
    starter_calls = [0]

    def _stats_fn(src: str, _args: Sequence[str]) -> BatchResponse:
        if "trunk_h = 1.5" in src or "trunk_h = 1.6" in src:
            starter_calls[0] += 1
            if starter_calls[0] == 1:
                raise WorkerTimeoutError("stats", 5.0)
            return BatchResponse(0, json.dumps(starter_stats), "")
        return BatchResponse(0, json.dumps(cand_stats), "")

    engine = GrpoRewardEngine(pool=_FakeCliPool(_FakeCliWorker(stats_fn=_stats_fn)))  # type: ignore[arg-type]
    rec = _base_grpo_record(record_id="retry_id", starter_source=STARTER_RP).model_copy(
        update={"starter_stats": None}
    )
    comp = f"```rp\n{EDITED_RP_VALID}```"

    # Call 1 hits transient WorkerTimeoutError on starter_stats -> fails assertions, NOT cached
    br1 = engine.score_candidate(rec, comp, completion_tokens=800)
    assert br1.p_target == pytest.approx(0.0)
    assert starter_calls[0] == 1

    # Call 2 retries starter_stats -> succeeds and caches (+2.00)
    br2 = engine.score_candidate(rec, comp, completion_tokens=800)
    assert br2.reward == pytest.approx(2.00)
    assert starter_calls[0] == 2

    # Call 3 reuses cached starter_stats (still 2 calls)
    br3 = engine.score_candidate(rec, comp, completion_tokens=800)
    assert br3.reward == pytest.approx(2.00)
    assert starter_calls[0] == 2

    # Different starter_source under same record.id misses cache
    rec_alt = _base_grpo_record(
        record_id="retry_id",
        starter_source=STARTER_RP.replace("trunk_h = 1.5", "trunk_h = 1.6"),
    ).model_copy(update={"starter_stats": None})
    br4 = engine.score_candidate(rec_alt, comp, completion_tokens=800)
    assert br4.reward == pytest.approx(2.00)
    assert starter_calls[0] == 3


def test_sft_dataset_wrapper_stratified_sanity_and_lora_guards() -> None:
    """P1-3, P1-6, P2 #11, P2 #12: SftRecordDataset, stratified sanity, vision/projector guards."""
    recs = [
        *(
            SftRecord.model_validate(_base_sft_dict(record_id=f"g{i}", task_kind="generation"))
            for i in range(10)
        ),
        *(
            SftRecord.model_validate(_base_sft_dict(record_id=f"r{i}", task_kind="repair"))
            for i in range(6)
        ),
        *(
            SftRecord.model_validate(_base_sft_dict(record_id=f"c{i}", task_kind="critique"))
            for i in range(6)
        ),
    ]
    ds = SftRecordDataset(recs)
    assert ds.column_names == ["id", "record"]
    assert len(ds) == 22
    sample0 = ds[0]
    assert isinstance(sample0, dict)
    assert set(sample0.keys()) == {"id", "record"}
    assert sample0["id"] == recs[0].id
    assert isinstance(sample0["record"], SftRecord)
    # Verify collator accepts mapping-wrapped SftRecordDataset items directly without re-validating
    collator = PerMessageTrainCollator(
        processor=DeterministicMockProcessor(), return_tensors="list"
    )
    batch = collator([sample0])
    assert len(batch["input_ids"]) == 1

    strat = select_stratified_sanity_sample(recs, max_per_kind=4)
    assert len(strat) == 12
    assert {r.task_kind for r in strat} == {"generation", "repair", "critique"}

    # P2 #12: extra forbidden vision segments & **kwargs fallback for multimodal projector flag
    for leaked in (
        "model.vision.blocks.0.lora_A",
        "model.embed_vision.weight",
        "model.image_proj.lora_B",
        "model.img_proj.lora_A",
    ):
        with pytest.raises(RuntimeError, match="vision/projector"):
            audit_language_only_lora(
                _FakeModel(
                    [
                        ("model.language_model.layers.0.q_proj.lora_A", _FakeParam(64, True)),
                        (leaked, _FakeParam(32, True)),
                    ]
                )
            )

    seen_attempts: list[dict[str, Any]] = []

    class _VarKwFvm:
        @staticmethod
        def get_peft_model(model: Any, **kwargs: Any) -> Any:
            seen_attempts.append(dict(kwargs))
            if "finetune_multimodal_projector" in kwargs:
                raise TypeError("unexpected keyword argument 'finetune_multimodal_projector'")
            return model

    clean_m = _FakeModel([("model.language_model.layers.0.q_proj.lora_A", _FakeParam(64, True))])
    apply_language_only_lora(_VarKwFvm, clean_m)
    assert len(seen_attempts) == 2
    assert seen_attempts[0]["finetune_multimodal_projector"] is False
    assert "finetune_multimodal_projector" not in seen_attempts[1]

    # P1-6: reloaded model with FROZEN vision LoRA weight is caught by audit_reloaded_lora_model
    reloaded_bad = _FakeModel(
        [
            ("model.language_model.layers.0.q_proj.lora_A", _FakeParam(64, False)),
            ("model.visual.blocks.0.attn.qkv.lora_A", _FakeParam(32, False)),
        ]
    )
    with pytest.raises(RuntimeError, match="vision/projector"):
        audit_reloaded_lora_model(reloaded_bad)


def test_grpo_stage2a_text_only_and_left_padding_guards() -> None:
    """P1-4: reject image parts in Stage 2A GRPO prompts and enforce left-padding tokenizer."""
    text_only_rec = _base_grpo_record(record_id="g_text")
    validate_grpo_text_only_prompts([text_only_rec])

    img_rec = GrpoRecord.model_validate(
        {
            **text_only_rec.model_dump(),
            "id": "g_with_img",
            "prompt_messages": [
                {"role": "system", "parts": [{"type": "text", "text": "SYS"}]},
                {
                    "role": "user",
                    "parts": [
                        {"type": "text", "text": "Edit."},
                        {"type": "image", "path": "images/starter.png"},
                    ],
                },
            ],
        }
    )
    with pytest.raises(ValueError, match="g_with_img"):
        validate_grpo_text_only_prompts([text_only_rec, img_rec])

    class _FakeTokNoPad:
        padding_side = "right"
        pad_token = None
        pad_token_id = None
        eos_token = "<|im_end|>"
        eos_token_id = 2

    class _FakeProc:
        tokenizer = _FakeTokNoPad()

    tok = configure_grpo_tokenizer(_FakeProc())
    assert tok.padding_side == "left"
    assert tok.pad_token == "<|im_end|>"
    assert tok.pad_token_id == 2


def test_loss_masking_prefilled_leading_newline_and_missing_eos() -> None:
    """P1-5: pre-prefilled assistant text, Qwen3.5 lstrip('\\n'), and missing EOS hard-fail."""
    # (A) Pre-prefilled assistant text with `<think>\n\n</think>\n\n` masks the prefill to -100
    proc_gen = DeterministicMockProcessor(think_mode="gen_only")
    prefilled_rec = SftRecord.model_validate(
        _base_sft_dict(
            record_id="prefilled_01",
            messages=[
                {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
                {"role": "user", "train": False, "parts": [{"type": "text", "text": "Gen."}]},
                {
                    "role": "assistant",
                    "train": True,
                    "parts": [{"type": "text", "text": "<think>\n\n</think>\n\nDone."}],
                },
            ],
        )
    )
    ex_pre = build_sft_labels(prefilled_rec, proc_gen)
    s0, e0 = ex_pre.report.trained_token_spans[0]
    assert proc_gen.decode(ex_pre.labels[s0:e0]) == "Done.<|im_end|>"
    assert all(lbl == IGNORE_INDEX for lbl in ex_pre.labels[:s0])

    # (B) Qwen3.5 template stripping leading `\n` from assistant content after `</think>\n\n`
    class _LstripNewlineProc(DeterministicMockProcessor):
        def apply_chat_template(self, messages: Any, **kw: Any) -> str:
            rendered = super().apply_chat_template(messages, **kw)
            return rendered.replace("<think>\n\n</think>\n\n\n", "<think>\n\n</think>\n\n")

    proc_lstrip = _LstripNewlineProc(think_mode="gen_only")
    nl_rec = SftRecord.model_validate(
        _base_sft_dict(
            record_id="leading_nl_01",
            messages=[
                {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
                {"role": "user", "train": False, "parts": [{"type": "text", "text": "Gen."}]},
                {
                    "role": "assistant",
                    "train": True,
                    "parts": [{"type": "text", "text": "\nHello."}],
                },
            ],
        )
    )
    ex_nl = build_sft_labels(nl_rec, proc_lstrip)
    s1, e1 = ex_nl.report.trained_token_spans[0]
    assert proc_lstrip.decode(ex_nl.labels[s1:e1]) == "Hello.<|im_end|>"

    # (C) Missing closing EOS delimiter on train=True turn raises LossMaskAlignmentError loudly
    class _NoEosProc(DeterministicMockProcessor):
        def apply_chat_template(
            self,
            messages: Any,
            *,
            tokenize: bool = False,
            add_generation_prompt: bool = False,
            enable_thinking: bool = False,
        ) -> str:
            del tokenize, add_generation_prompt, enable_thinking
            return "".join(
                f"[{m['role']}]:{self._render_content(m['content'])}\n" for m in messages
            )

    with pytest.raises(LossMaskAlignmentError, match="no recognized closing EOS"):
        build_sft_labels(
            SftRecord.model_validate(_base_sft_dict(record_id="no_eos")), _NoEosProc()
        )


def test_grpo_smooth_shaping_wrong_direction_and_diagnostics(tmp_path: Path) -> None:
    """P2 #10 & #15: zero wrong-direction credit, base_dir fallback, gate3_budget warnings."""
    starter_stats = _make_stats(height=4.0, crown_width=2.5)

    # (A) StatsDeltaVsStarterAssertion with max_delta=0.0: positive delta (+2.0) gets 0.0 shaping
    delta_rec = _base_grpo_record(
        record_id="delta_wrong_dir",
        starter_stats=starter_stats,
        assertions=[
            {
                "kind": "stats_delta_vs_starter",
                "metric": "geometry.height",
                "max_delta": 0.0,
                "role": "target",
            }
        ],
    )
    taller_stats = _make_stats(height=6.0, crown_width=2.5)
    br_d = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(taller_stats), ""))
        )
    ).score_candidate(delta_rec, f"```rp\n{EDITED_RP_VALID}```", completion_tokens=500)
    assert br_d.smooth_shaping == pytest.approx(0.0)

    # (B) StatsRangeAssertion with negative max (min_y <= -1.0): +0.5 -> 0.0, -0.5 -> 0.075
    neg_range_rec = _base_grpo_record(
        record_id="neg_max_range",
        category="generation",
        starter_source=None,
        starter_stats=None,
        assertions=[
            {
                "kind": "stats_range",
                "metric": "geometry.bbox.min[1]",
                "max": -1.0,
                "role": "target",
            }
        ],
    )
    pos_y = _make_stats(height=4.0, crown_width=2.5)
    pos_y["geometry"]["bbox"]["min"][1] = 0.5
    br_pos = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(pos_y), ""))
        )
    ).score_candidate(neg_range_rec, f"```rp\n{EDITED_RP_VALID}```", completion_tokens=500)
    assert br_pos.smooth_shaping == pytest.approx(0.0)

    half_neg_y = _make_stats(height=4.0, crown_width=2.5)
    half_neg_y["geometry"]["bbox"]["min"][1] = -0.5
    br_half = GrpoRewardEngine(
        pool=_FakeCliPool(  # type: ignore[arg-type]
            _FakeCliWorker(stats_fn=lambda _s, _a: BatchResponse(0, json.dumps(half_neg_y), ""))
        )
    ).score_candidate(neg_range_rec, f"```rp\n{EDITED_RP_VALID}```", completion_tokens=500)
    assert br_half.smooth_shaping == pytest.approx(0.075)

    # (C) P2 #15: nonexistent absolute base_dir falls back to default_base_dir
    nonexistent_abs = str((tmp_path / "does_not_exist_dir").resolve())
    assert _resolve_record_base_dir(nonexistent_abs, tmp_path) == tmp_path

    # (D) P2 #15: gate3_budget early-stop preserves check warnings and accurate gate2 score
    pool_b_warn = _FakeCliPool(
        _FakeCliWorker(
            check_fn=lambda _s: BatchResponse(0, "", "warning RP0301: shadowed rule"),
            stats_fn=lambda _s, _a: BatchResponse(1, "", "error RP0206: budget exceeded"),
        )
    )
    br_bw = GrpoRewardEngine(pool=pool_b_warn).score_candidate(  # type: ignore[arg-type]
        _base_grpo_record(), f"```rp\n{EDITED_RP_VALID}```", completion_tokens=500
    )
    assert br_bw.stopped_at == "gate3_budget"
    assert br_bw.reward == pytest.approx(-0.40)
    assert br_bw.gate2 == pytest.approx(0.20)
    assert len(br_bw.warnings) == 1

    pool_b_clean = _FakeCliPool(
        _FakeCliWorker(
            check_fn=lambda _s: BatchResponse(0, "", ""),
            stats_fn=lambda _s, _a: BatchResponse(1, "", "error RP0206: budget exceeded"),
        )
    )
    br_bc = GrpoRewardEngine(pool=pool_b_clean).score_candidate(  # type: ignore[arg-type]
        _base_grpo_record(), f"```rp\n{EDITED_RP_VALID}```", completion_tokens=500
    )
    assert br_bc.stopped_at == "gate3_budget"
    assert br_bc.gate2 == pytest.approx(0.30)
    assert br_bc.warnings == ()


def test_sft_record_dataset_is_trl_list_subclass_and_resume_helper(tmp_path: Path) -> None:
    """TRL >= 1.20 compatibility for SftRecordDataset plus Drive-backed resume resolution."""
    rec = SftRecord.model_validate(_base_sft_dict(record_id="trl_list_01"))
    ds = SftRecordDataset([rec])
    assert isinstance(ds, list)
    assert ds.column_names == ["id", "record"]
    assert len(ds) == 1
    assert isinstance(ds[0], dict)
    assert ds[0]["id"] == "trl_list_01"
    assert ds[0]["record"] is rec

    out_dir = tmp_path / "out"
    drive_dir = tmp_path / "drive"
    assert resolve_resume_checkpoint(None, output_dir=out_dir, drive_dir=drive_dir) is None
    assert resolve_resume_checkpoint("auto", output_dir=out_dir, drive_dir=drive_dir) is None

    with pytest.raises(FileNotFoundError, match="not found"):
        resolve_resume_checkpoint(str(tmp_path / "missing"), output_dir=out_dir)

    # Drive has intact checkpoint-200 + incomplete checkpoint-250 (no trainer_state.json)
    # and Unicode-digit checkpoint-² -> restores intact checkpoint-200 cleanly.
    (drive_dir / "checkpoint-200").mkdir(parents=True)
    (drive_dir / "checkpoint-200" / "trainer_state.json").write_text("{}", encoding="utf-8")
    (drive_dir / "checkpoint-250").mkdir(parents=True)  # partial save: no trainer_state.json
    (drive_dir / "checkpoint-\u00b2").mkdir(parents=True)  # non-ASCII digit
    (drive_dir / ".checkpoint-999.tmp").mkdir(parents=True)  # ignored tmp dir
    # Incomplete local checkpoint-200 must NOT block restoring intact Drive checkpoint-200!
    (out_dir / "checkpoint-200").mkdir(parents=True)
    restored = resolve_resume_checkpoint("auto", output_dir=out_dir, drive_dir=drive_dir)
    assert restored == (out_dir / "checkpoint-200").resolve()
    assert (restored / "trainer_state.json").is_file()

    # Local advances to intact checkpoint-300 + partial/truncated checkpoint-400 & checkpoint-450
    # -> prefers intact local checkpoint-300 over Drive-200 and invalid local saves.
    (out_dir / "checkpoint-300").mkdir(parents=True)
    (out_dir / "checkpoint-300" / "trainer_state.json").write_text("{}", encoding="utf-8")
    (out_dir / "checkpoint-400").mkdir(parents=True)
    (out_dir / "checkpoint-400" / "trainer_state.json").write_text("", encoding="utf-8")
    (out_dir / "checkpoint-450").mkdir(parents=True)
    (out_dir / "checkpoint-450" / "trainer_state.json").write_text("{truncated", encoding="utf-8")
    preferred = resolve_resume_checkpoint("auto", output_dir=out_dir, drive_dir=drive_dir)
    assert preferred == (out_dir / "checkpoint-300").resolve()

    # Explicit checkpoint path still wins when specified
    explicit = resolve_resume_checkpoint(
        str(out_dir / "checkpoint-200"), output_dir=out_dir, drive_dir=drive_dir
    )
    assert explicit == (out_dir / "checkpoint-200").resolve()

    # Per-instance column_names (no shared mutable class list)
    ds2 = SftRecordDataset([rec])
    ds.column_names.append("mutated")
    assert ds2.column_names == ["id", "record"]


def test_sft_trainer_construction_contract_and_optional_live_trl(tmp_path: Path) -> None:
    """PR #73 Codex P1 integration test: exercise TRL SFTTrainer construction & dataloader."""
    import importlib.util
    import inspect

    recs = [
        SftRecord.model_validate(_base_sft_dict(record_id=f"trl_int_{i:02d}")) for i in range(4)
    ]
    ds, records_by_key = build_trl_sft_dataset(recs, split_prefix="train")
    eval_ds, eval_lookup = build_trl_sft_dataset(recs[:2], split_prefix="dev")
    records_by_key.update(eval_lookup)

    proc = DeterministicMockProcessor(image_tokens_per_image=16, think_mode="gen_only")
    list_collator = PerMessageTrainCollator(
        processor=proc,
        max_seq_length=4096,
        enable_thinking=False,
        return_tensors="list",
        records_by_key=records_by_key,
    )

    # Verify mapping-shaped samples and O(1) lookup collation cleanly in offline CI:
    sample = ds[0]
    assert isinstance(sample, dict)
    sample_keys = set(sample.keys())
    assert "id" in sample_keys
    assert "messages" not in sample_keys
    assert "prompt" not in sample_keys
    batch = list_collator([ds[0], eval_ds[1]])
    assert len(batch["input_ids"]) == 2
    assert len(batch["labels"]) == 2

    # When real `trl` + `torch` + `transformers` + `tokenizers` + `datasets` are installed
    # (GPU/training venv), construct actual vanilla `trl.SFTTrainer` with a real offline
    # `PreTrainedTokenizerFast` and pull a real PyTorch tensor batch through `get_train_dataloader`.
    for mod_name in ("trl", "torch", "transformers", "tokenizers", "datasets"):
        if importlib.util.find_spec(mod_name) is None:
            return

    import torch  # type: ignore[import-not-found]
    from tokenizers import Tokenizer  # type: ignore[import-not-found]
    from tokenizers.models import WordLevel  # type: ignore[import-not-found]
    from tokenizers.pre_tokenizers import Whitespace  # type: ignore[import-not-found]
    from transformers import (  # type: ignore[import-not-found]
        AutoConfig,
        AutoModelForCausalLM,
        PreTrainedTokenizerFast,
    )
    from trl import SFTConfig, SFTTrainer  # type: ignore[import-not-found]

    vocab = {"<|endoftext|>": 0, "<|im_start|>": 1, "<|im_end|>": 2, "hello": 3}
    tok_backend = Tokenizer(WordLevel(vocab=vocab, unk_token="<|endoftext|>"))
    tok_backend.pre_tokenizer = Whitespace()
    real_tok = PreTrainedTokenizerFast(
        tokenizer_object=tok_backend,
        eos_token="<|im_end|>",
        pad_token="<|endoftext|>",
    )

    tiny_cfg = AutoConfig.for_model(
        "gpt2",
        vocab_size=256,
        n_positions=128,
        n_embd=32,
        n_layer=1,
        n_head=2,
        bos_token_id=None,
        eos_token_id=2,
        pad_token_id=0,
    )
    tiny_model = AutoModelForCausalLM.from_config(tiny_cfg)
    pt_collator = PerMessageTrainCollator(
        processor=proc,
        max_seq_length=4096,
        enable_thinking=False,
        return_tensors="pt",
        records_by_key=records_by_key,
    )
    sft_args = SFTConfig(
        **prepare_trainer_config_kwargs(
            SFTConfig,
            {
                "output_dir": str(tmp_path / "trl_out"),
                "per_device_train_batch_size": 2,
                "max_steps": 1,
                "bf16": False,
                "fp16": False,
                "use_cpu": True,
                "remove_unused_columns": False,
                "packing": False,
                "dataset_text_field": "",
                "dataset_kwargs": {"skip_prepare_dataset": True},
                "report_to": "none",
            },
            max_seq_length=4096,
        )
    )
    trainer_kwargs: dict[str, Any] = {
        "model": tiny_model,
        "args": sft_args,
        "train_dataset": ds,
        "eval_dataset": eval_ds,
        "data_collator": pt_collator,
    }
    if "processing_class" in inspect.signature(SFTTrainer.__init__).parameters:
        trainer_kwargs["processing_class"] = real_tok
    else:
        trainer_kwargs["tokenizer"] = real_tok
    trainer = SFTTrainer(**trainer_kwargs)
    pt_batch = next(iter(trainer.get_train_dataloader()))
    assert isinstance(pt_batch["input_ids"], torch.Tensor)
    assert isinstance(pt_batch["labels"], torch.Tensor)
    assert pt_batch["input_ids"].shape[0] == 2


def test_verify_zero_truncation_fast_path_and_nonadditive_fallback(tmp_path: Path) -> None:
    """Fast `(w, h)` image-delta audit matches exact lengths and falls back when non-additive."""
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(img_dir / "a.png")
    Image.new("RGB", (96, 64), (40, 50, 60)).save(img_dir / "b.png")

    recs = [
        SftRecord.model_validate(
            _base_sft_dict(
                record_id="fast_1img",
                messages=[
                    {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
                    {
                        "role": "user",
                        "train": False,
                        "parts": [
                            {"type": "text", "text": "Edit plant."},
                            {"type": "image", "path": "images/a.png"},
                        ],
                    },
                    {
                        "role": "assistant",
                        "train": True,
                        "parts": [{"type": "text", "text": "OK."}],
                    },
                ],
            )
        ),
        SftRecord.model_validate(
            _base_sft_dict(
                record_id="fast_2img",
                messages=[
                    {"role": "system", "train": False, "parts": [{"type": "text", "text": "SYS"}]},
                    {
                        "role": "user",
                        "train": False,
                        "parts": [
                            {"type": "text", "text": "Compare two renders."},
                            {"type": "image", "path": "images/a.png"},
                            {"type": "image", "path": "images/b.png"},
                        ],
                    },
                    {
                        "role": "assistant",
                        "train": True,
                        "parts": [{"type": "text", "text": "OK."}],
                    },
                ],
            )
        ),
    ]

    proc = DeterministicMockProcessor(image_tokens_per_image=24, think_mode="gen_only")
    summary = verify_zero_truncation(recs, proc, dataset_dir=tmp_path, max_seq_length=4096)
    assert summary.count == 2
    assert summary.max_record_id == "fast_2img"
    assert summary.max_tokens > summary.min_tokens

    # Non-additive processor (second image adds +5 extra tokens) triggers automatic exact fallback.
    class _NonAdditiveProc(DeterministicMockProcessor):
        def __call__(
            self,
            text: str | Sequence[str],
            *,
            images: Sequence[Any] | None = None,
            add_special_tokens: bool = False,
            padding: bool = False,
            truncation: bool = False,
            return_tensors: str | None = None,
        ) -> dict[str, Any]:
            out = super().__call__(
                text,
                images=images,
                add_special_tokens=add_special_tokens,
                padding=padding,
                truncation=truncation,
                return_tensors=return_tensors,
            )
            if images and len(images) >= 2:
                ids = out["input_ids"]
                if ids and isinstance(ids[0], list):
                    ids[0] = list(ids[0]) + [self.image_token_id] * 5
                else:
                    out["input_ids"] = list(ids) + [self.image_token_id] * 5
            return out

    na_proc = _NonAdditiveProc(image_tokens_per_image=24, think_mode="gen_only")
    na_summary = verify_zero_truncation(recs, na_proc, dataset_dir=tmp_path, max_seq_length=4096)
    assert na_summary.max_tokens == summary.max_tokens + 5

    # Text-only processor whose `__call__` appends +2 BOS/EOS tokens not in `tokenizer(...)`
    # must still trigger cross-check fallback on 0-image GRPO / SFT datasets!
    class _TextOnlyBosProc(DeterministicMockProcessor):
        def __init__(self) -> None:
            super().__init__(image_tokens_per_image=16, think_mode="gen_only")
            self.tokenizer = DeterministicMockProcessor(
                image_tokens_per_image=16, think_mode="gen_only"
            )

        def __call__(
            self,
            text: str | Sequence[str],
            *,
            images: Sequence[Any] | None = None,
            add_special_tokens: bool = False,
            padding: bool = False,
            truncation: bool = False,
            return_tensors: str | None = None,
        ) -> dict[str, Any]:
            out = super().__call__(
                text,
                images=images,
                add_special_tokens=add_special_tokens,
                padding=padding,
                truncation=truncation,
                return_tensors=return_tensors,
            )
            ids = out["input_ids"]
            if ids and isinstance(ids[0], list):
                ids[0] = [1] + list(ids[0]) + [2]
            else:
                out["input_ids"] = [1] + list(ids) + [2]
            return out

    grpo_rec = _base_grpo_record(record_id="grpo_bos_01")
    plain_grpo = verify_grpo_prompt_lengths([grpo_rec], proc, max_prompt_length=4096)
    bos_grpo = verify_grpo_prompt_lengths([grpo_rec], _TextOnlyBosProc(), max_prompt_length=4096)
    assert bos_grpo.max_tokens == plain_grpo.max_tokens + 2

    # Verify Colab notebooks parse cleanly, compile all code cells, preserve restart-safe ordering,
    # satisfy per-cell symbol closure from `*-config` onward, and execute `run_streaming` safely.
    import builtins
    import os
    import subprocess

    def _defined_and_loaded(tree: ast.AST) -> tuple[set[str], set[str]]:
        defined: set[str] = set()
        loaded: set[str] = set()

        def _visit(node: ast.AST, local_scope: set[str]) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defined.add(node.name)
                local_scope.add(node.name)
                fn_locals = set(local_scope) | {
                    a.arg
                    for a in (
                        *node.args.posonlyargs,
                        *node.args.args,
                        *node.args.kwonlyargs,
                    )
                }
                if node.args.vararg:
                    fn_locals.add(node.args.vararg.arg)
                if node.args.kwarg:
                    fn_locals.add(node.args.kwarg.arg)
                for stmt in node.body:
                    _visit(stmt, fn_locals)
                return
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    local_scope.add(alias.asname or alias.name.split(".")[0])
                return
            if isinstance(node, ast.ExceptHandler) and node.name:
                local_scope.add(node.name)
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                comp_locals = set(local_scope)
                for gen in node.generators:
                    for sub in ast.walk(gen.target):
                        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                            comp_locals.add(sub.id)
                for child in ast.iter_child_nodes(node):
                    _visit(child, comp_locals)
                return
            if isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Store):
                    local_scope.add(node.id)
                elif isinstance(node.ctx, ast.Load) and node.id not in local_scope:
                    loaded.add(node.id)
                return
            for child in ast.iter_child_nodes(node):
                _visit(child, local_scope)

        top_locals: set[str] = set()
        _visit(tree, top_locals)
        return defined | top_locals, loaded

    builtin_names = set(dir(builtins))
    for nb_name, expected_order in (
        (
            "colab_sft_qwen35.ipynb",
            [
                "sft-install",
                "sft-config",
                "sft-stage-repo-data",
                "sft-train",
                "sft-gguf-export",
                "sft-copy-drive",
            ],
        ),
        (
            "colab_grpo_qwen35.ipynb",
            ["grpo-install", "grpo-config", "grpo-stage", "grpo-train", "grpo-gguf-export"],
        ),
    ):
        raw = (REPO_ROOT / "ml/training" / nb_name).read_text(encoding="utf-8")
        nb = json.loads(raw)
        cells_by_id = {c.get("id"): c for c in nb["cells"]}
        cell_ids = [c.get("id") for c in nb["cells"]]
        trees_by_id: dict[str, ast.Module] = {}
        for cell in nb["cells"]:
            if cell.get("cell_type") == "code":
                src_lines = [
                    ln for ln in cell.get("source", []) if not ln.lstrip().startswith("!")
                ]
                trees_by_id[cell["id"]] = ast.parse("".join(src_lines))

        # Full execution ordering: install precedes config so a Colab pip restart wipes no config.
        order_positions = [cell_ids.index(cid) for cid in expected_order]
        assert order_positions == sorted(order_positions), f"bad cell order in {nb_name}"

        cfg_id = expected_order[1]
        cfg_src = "".join(cells_by_id[cfg_id]["source"])
        assert "def run_streaming(" in cfg_src
        assert 'encoding="utf-8"' in cfg_src
        assert 'errors="replace"' in cfg_src
        assert "subprocess.Popen" in cfg_src
        assert "PYTHONUNBUFFERED" in cfg_src

        # Every cell after `*-config` must resolve all symbols from `*-config` alone (re-run safe!).
        cfg_defs, cfg_loads = _defined_and_loaded(trees_by_id[cfg_id])
        assert not (cfg_loads - builtin_names), f"undef in {nb_name}:{cfg_id}: {cfg_loads}"
        for cid in expected_order[2:]:
            _, cell_loads = _defined_and_loaded(trees_by_id[cid])
            missing = cell_loads - cfg_defs - builtin_names
            assert not missing, f"{nb_name}:{cid} missing symbols after {cfg_id}: {missing}"

        # Runtime check of `run_streaming` extracted from `*-config` (non-UTF8, non-zero rc, env).
        fn_node = next(
            n
            for n in trees_by_id[cfg_id].body
            if isinstance(n, ast.FunctionDef) and n.name == "run_streaming"
        )
        ns: dict[str, Any] = {"os": os, "subprocess": subprocess}
        exec(compile(ast.Module(body=[fn_node], type_ignores=[]), nb_name, "exec"), ns)
        run_streaming_fn = ns["run_streaming"]
        env_before = dict(os.environ)
        run_streaming_fn(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok \\xff\\xfe\\n')"],
            env={"RP_TEST_FLAG": "1"},
        )
        assert dict(os.environ) == env_before
        with pytest.raises(subprocess.CalledProcessError) as exc_rc:
            run_streaming_fn([sys.executable, "-c", "import sys; sys.exit(3)"])
        assert exc_rc.value.returncode == 3

        joined = "\n".join("".join(c.get("source", [])) for c in nb["cells"])
        assert "<your-org>" not in joined
        assert "https://github.com/joce/RubberPlant.git" in joined
        assert "--resume-from-checkpoint" in joined
    assert "--kv-unified" in build_gguf_commands(merge_bf16_dir="/m", run_name="r")[3]


def test_grpo_preflight_helpers_and_colab_auto_aot(tmp_path: Path) -> None:
    """Verify TRL/Unsloth kwarg detection, SFT cache safety, starter filter, reward, and Colab."""
    from training.grpo_train import (
        MERGE_MARKER_FILENAME,
        compute_adapter_fingerprint,
        filter_grpo_records_by_starter_length,
        is_valid_merged_sft_cache,
        resolve_final_adapter_drive_parent,
        resolve_grpo_trainer_tokenizer_kwarg,
        resolve_reward_log_drive_path,
        restore_reward_log_on_resume,
        validate_grpo_paths,
        validate_merged_model_shards,
        verify_resume_adapter_config,
    )
    from training.sft_train import audit_reloaded_lora_model

    # 1. MRO-aware GRPOTrainer tokenizer kwarg detection
    class _ModernTrainer:
        def __init__(self, model: Any, processing_class: Any = None) -> None:
            del model, processing_class

    class _UnslothWrappedModern(_ModernTrainer):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            del args, kwargs

    class _LegacyWithKwargs:
        def __init__(self, model: Any, tokenizer: Any = None, **kwargs: Any) -> None:
            del model, tokenizer, kwargs

    class _GenericVarKwOnly:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            del args, kwargs

    assert resolve_grpo_trainer_tokenizer_kwarg(_ModernTrainer) == "processing_class"
    assert resolve_grpo_trainer_tokenizer_kwarg(_UnslothWrappedModern) == "processing_class"
    assert resolve_grpo_trainer_tokenizer_kwarg(_LegacyWithKwargs) == "tokenizer"
    assert resolve_grpo_trainer_tokenizer_kwarg(_GenericVarKwOnly) == "processing_class"

    # 2. filter_grpo_records_by_starter_length edge cases (NaN, bool, empty, exact boundary, None)
    proc = DeterministicMockProcessor()
    short_edit = _base_grpo_record(record_id="grpo_short_edit")
    long_edit = _base_grpo_record(
        record_id="grpo_long_edit",
        starter_source=("let x = 1;\n" * 600),
    )
    gen_rec = _base_grpo_record(
        record_id="grpo_gen_none",
        category="generation",
        starter_source=None,
    )
    from types import SimpleNamespace

    empty_starter = SimpleNamespace(id="grpo_empty_starter", starter_source="")
    kept, dropped = filter_grpo_records_by_starter_length(
        [short_edit, long_edit, gen_rec, empty_starter],
        proc,
        max_completion_length=1200,
        safety_margin=400,
    )
    assert [r.id for r in kept] == ["grpo_short_edit", "grpo_gen_none", "grpo_empty_starter"]
    assert dropped == ["grpo_long_edit"]

    # Exact boundary: `tokens == max_starter_tokens` kept, `max_starter_tokens + 1` dropped
    exact_ok = SimpleNamespace(id="exact_ok", starter_source=" ".join(["w"] * 800))
    exact_over = SimpleNamespace(id="exact_over", starter_source=" ".join(["w"] * 801))

    class _WordProc:
        tokenizer = None

        def encode(self, text: str, add_special_tokens: bool = False) -> list[int]:
            del add_special_tokens
            return [1] * len(text.split())

    kept_b, dropped_b = filter_grpo_records_by_starter_length(
        [exact_ok, exact_over], _WordProc(), max_completion_length=1200, safety_margin=400
    )
    assert [r.id for r in kept_b] == ["exact_ok"]
    assert dropped_b == ["exact_over"]

    # Handles processor with `.tokenizer = None` and Mapping/2D-tensor tokenizer output
    class _NullTokAttrProc:
        tokenizer = None

        def __call__(self, text: str, add_special_tokens: bool = False) -> dict[str, Any]:
            del add_special_tokens
            return {"input_ids": [[1] * len(text.split())]}

    kept2, dropped2 = filter_grpo_records_by_starter_length(
        [short_edit, long_edit], _NullTokAttrProc(), max_completion_length=1200, safety_margin=400
    )
    assert [r.id for r in kept2] == ["grpo_short_edit"]
    assert dropped2 == ["grpo_long_edit"]

    with pytest.raises(ValueError, match="non-empty"):
        filter_grpo_records_by_starter_length([], proc, max_completion_length=1200)
    with pytest.raises(ValueError, match="must be an int"):
        filter_grpo_records_by_starter_length(
            [short_edit], proc, max_completion_length=1200, safety_margin=float("nan")  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="must be an int"):
        filter_grpo_records_by_starter_length(
            [short_edit], proc, max_completion_length=True  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="safety_margin must be >= 0"):
        filter_grpo_records_by_starter_length(
            [short_edit], proc, max_completion_length=1200, safety_margin=-1
        )
    with pytest.raises(ValueError, match="must exceed"):
        filter_grpo_records_by_starter_length(
            [short_edit], proc, max_completion_length=400, safety_margin=400
        )
    with pytest.raises(ValueError, match="exceeded starter token limit"):
        filter_grpo_records_by_starter_length(
            [long_edit], proc, max_completion_length=1200, safety_margin=400
        )

    # 3. Fingerprinted merged SFT cache validation + path collision checks
    sft_dir = tmp_path / "sft_v1c"
    sft_dir.mkdir()
    (sft_dir / "adapter_config.json").write_text('{"r": 32, "lora_alpha": 64}\n', encoding="utf-8")
    (sft_dir / "adapter_model.safetensors").write_bytes(b"weights_v1c")

    merged_dir = tmp_path / "merged_sft"
    merged_dir.mkdir()
    (merged_dir / "config.json").write_text("{}\n", encoding="utf-8")
    (merged_dir / "model.safetensors.index.json").write_text(
        json.dumps(
            {"weight_map": {"a": "model-00001.safetensors", "b": "model-00002.safetensors"}}
        ),
        encoding="utf-8",
    )
    (merged_dir / "model-00001.safetensors").write_bytes(b"shard1")
    # Missing shard 2 -> invalid!
    assert validate_merged_model_shards(merged_dir) is False
    assert is_valid_merged_sft_cache(merged_dir, sft_dir) is False

    (merged_dir / "model-00002.safetensors").write_bytes(b"shard2")
    assert validate_merged_model_shards(merged_dir) is True
    # Still invalid without matching marker!
    assert is_valid_merged_sft_cache(merged_dir, sft_dir) is False

    marker = {"adapter_fingerprint": compute_adapter_fingerprint(sft_dir)}
    (merged_dir / MERGE_MARKER_FILENAME).write_text(json.dumps(marker), encoding="utf-8")
    assert is_valid_merged_sft_cache(merged_dir, sft_dir) is True

    # Mutating SFT adapter invalidates cache immediately
    (sft_dir / "adapter_model.safetensors").write_bytes(b"weights_v1d_different")
    assert is_valid_merged_sft_cache(merged_dir, sft_dir) is False

    with pytest.raises(ValueError, match="must not equal or overlap --sft-adapter"):
        validate_grpo_paths(sft_adapter=sft_dir, merged_sft_dir=sft_dir, merge_bf16_dir=None)
    # Ancestor / descendant overlap must also be rejected so rmtree never deletes --sft-adapter!
    with pytest.raises(ValueError, match="must not equal or overlap --sft-adapter"):
        validate_grpo_paths(sft_adapter=sft_dir, merged_sft_dir=tmp_path, merge_bf16_dir=None)
    with pytest.raises(ValueError, match="must not equal or overlap --sft-adapter"):
        validate_grpo_paths(
            sft_adapter=sft_dir, merged_sft_dir=sft_dir / "nested", merge_bf16_dir=None
        )
    with pytest.raises(ValueError, match="must not equal or overlap --merge-bf16-dir"):
        validate_grpo_paths(
            sft_adapter=sft_dir, merged_sft_dir=merged_dir, merge_bf16_dir=merged_dir / "sub"
        )
    # Default `<output_dir>/_sft_merged_bf16` is allowed, but ancestor `--merged-sft-dir` is not
    out_dir = tmp_path / "grpo_out"
    validate_grpo_paths(
        sft_adapter=sft_dir,
        merged_sft_dir=out_dir / "_sft_merged_bf16",
        merge_bf16_dir=tmp_path / "final_merged",
        output_dir=out_dir,
    )
    with pytest.raises(ValueError, match="must not equal or contain --output-dir"):
        validate_grpo_paths(
            sft_adapter=sft_dir,
            merged_sft_dir=tmp_path / "grpo_parent",
            merge_bf16_dir=None,
            output_dir=tmp_path / "grpo_parent/run",
        )

    # 4. Reloaded Stage 1 LoRA audit (catches frozen vision/projector LoRA tensors)
    class _FakeParam:
        def __init__(self, size: int, requires_grad: bool = False) -> None:
            self.size = size
            self.requires_grad = requires_grad

    clean_reloaded = [
        ("model.language_model.layers.0.q_proj.lora_A.default.weight", _FakeParam(100, False)),
        ("model.visual.blocks.0.attn.weight", _FakeParam(500, False)),
    ]
    rep_ok = audit_reloaded_lora_model(clean_reloaded, strict=True)
    assert rep_ok.trainable_params == 100 and not rep_ok.offending_params

    leaked_reloaded = [
        *clean_reloaded,
        ("model.visual.blocks.0.attn.lora_A.default.weight", _FakeParam(64, False)),
    ]
    with pytest.raises(RuntimeError, match="vision/projector LoRA"):
        audit_reloaded_lora_model(leaked_reloaded, strict=True)

    # 5. Drive reward-log path resolution, resume restore, and resume LoRA rank check
    assert resolve_reward_log_drive_path(tmp_path / "run/checkpoints") == (
        tmp_path / "run/grpo_reward_log.jsonl"
    )
    assert resolve_reward_log_drive_path(tmp_path / "run") == (
        tmp_path / "run/grpo_reward_log.jsonl"
    )
    assert resolve_final_adapter_drive_parent(tmp_path / "run/checkpoints") == tmp_path / "run"

    drive_log = tmp_path / "drive_log.jsonl"
    drive_log.write_text('{"batch": 1}\n{"batch": 42}\n', encoding="utf-8")
    local_log = tmp_path / "local_log.jsonl"
    assert restore_reward_log_on_resume(local_log, drive_log) == 42
    assert local_log.read_text(encoding="utf-8") == drive_log.read_text(encoding="utf-8")

    verify_resume_adapter_config(sft_dir, lora_r=32, lora_alpha=64)
    with pytest.raises(ValueError, match="lora r=32"):
        verify_resume_adapter_config(sft_dir, lora_r=16, lora_alpha=64)

    # 6. Starter-aware concise shaping at max_completion_length=4096
    bonus_lg, pen_lg = compute_concise_shaping(
        completion_tokens=3350,
        p_target=1.0,
        max_completion_length=4096,
        starter_tokens=3200,
    )
    assert bonus_lg == pytest.approx(0.15)
    assert pen_lg == pytest.approx(0.0)
    bonus_ov, pen_ov = compute_concise_shaping(
        completion_tokens=3950,
        p_target=1.0,
        max_completion_length=4096,
        starter_tokens=3200,
    )
    assert bonus_ov == pytest.approx(0.0)
    assert pen_ov < -0.10

    # 7. Programmatic parity check on BP.6 Colab notebooks (`colab_sft_qwen35`, `colab_grpo_qwen35`)
    sft_nb = json.loads(
        (REPO_ROOT / "ml/training/colab_sft_qwen35.ipynb").read_text(encoding="utf-8")
    )
    sft_nb_text = "\n".join("".join(c.get("source", [])) for c in sft_nb["cells"])
    assert 'RUN_VARIANT = "sft_v2_9b"' in sft_nb_text
    assert 'DATASET_NAME = "bp6_v2_9b"' in sft_nb_text
    assert 'BASE_MODEL = "unsloth/Qwen3.5-9B"' in sft_nb_text
    assert "ENABLE_THINKING = True" in sft_nb_text
    assert "SAVE_TOTAL_LIMIT = 6" in sft_nb_text
    assert "--enable-thinking" in sft_nb_text
    assert "--save-total-limit" in sft_nb_text
    assert "GPU_VRAM_GB < 36.0" in sft_nb_text
    assert '"Q4_K_M"' in sft_nb_text

    grpo_nb = json.loads(
        (REPO_ROOT / "ml/training/colab_grpo_qwen35.ipynb").read_text(encoding="utf-8")
    )
    grpo_nb_text = "\n".join("".join(c.get("source", [])) for c in grpo_nb["cells"])
    assert 'RUN_NAME = "grpo_v2_9b"' in grpo_nb_text
    assert 'SFT_SOURCE_RUN = "sft_v2_9b"' in grpo_nb_text
    assert 'DATASET_NAME = "bp6_v2_9b"' in grpo_nb_text
    assert "ENABLE_THINKING = True" in grpo_nb_text
    assert "MAX_COMPLETION_LENGTH = 4608" in grpo_nb_text
    assert "STARTER_TOKEN_MARGIN = 900" in grpo_nb_text
    assert "MAX_STEPS = 150" in grpo_nb_text
    assert "SAVE_STEPS = 25" in grpo_nb_text
    assert "SAVE_TOTAL_LIMIT = 6" in grpo_nb_text
    assert "GPU_VRAM_GB < 36.0" in grpo_nb_text
    assert "NUM_GENERATIONS, GRAD_ACCUM, CLI_WORKERS = 8, 8, 8" in grpo_nb_text
    assert "NUM_GENERATIONS, GRAD_ACCUM, CLI_WORKERS = 4, 8, 4" in grpo_nb_text
    assert "--enable-thinking" in grpo_nb_text
    assert "--export-checkpoint" in grpo_nb_text
    assert "--grad-accum" in grpo_nb_text
    assert "--save-total-limit" in grpo_nb_text
    assert "--starter-token-margin" in grpo_nb_text
    assert "--merged-sft-dir" in grpo_nb_text
    assert "dotnet-install.sh" in grpo_nb_text
    assert "libicu-dev" in grpo_nb_text
    assert "-p:NuGetAudit=false" in grpo_nb_text
    assert "derivations = 1;" in grpo_nb_text
    assert '"exit"' in grpo_nb_text
    assert "exitCode" not in grpo_nb_text
    parsed_nb = build_grpo_parser().parse_args(
        [
            "--sft-adapter", "sft",
            "--merged-sft-dir", "merged_sft",
            "--grpo-jsonl", "grpo.jsonl",
            "--cli-binary", "bin/rubberplant",
            "--base-dir", "examples",
            "--cli-workers", "8",
            "--output-dir", "out",
            "--save-to-drive-dir", "drive/checkpoints",
            "--max-prompt-length", "14336",
            "--max-completion-length", "4608",
            "--starter-token-margin", "900",
            "--num-generations", "8",
            "--grad-accum", "8",
            "--beta", "0.04",
            "--lr", "5e-6",
            "--max-steps", "150",
            "--save-steps", "25",
            "--save-total-limit", "6",
            "--seed", "42",
            "--run-name", "grpo_v2_9b",
            "--verify-prompt-pack",
            "--resume-from-checkpoint", "auto",
            "--merge-bf16-dir", "merged",
            "--enable-thinking",
        ]
    )
    assert parsed_nb.max_completion_length == 4608
    assert parsed_nb.merged_sft_dir == "merged_sft"
    assert parsed_nb.starter_token_margin == 900
    assert parsed_nb.enable_thinking is True
    assert parsed_nb.grad_accum == 8
    assert parsed_nb.save_total_limit == 6


def test_bp6_thinking_loss_masking_and_prefill_parity(tmp_path: Path) -> None:
    """Verify BP.6 §3.1 paired-sentinel Qwen3.5 thinking loss masking and strict validation."""
    from training.dataset import (
        SftMessage,
        TextPartSpec,
        _detect_think_open_prefill,
    )
    from training.smoke_test_local import synthesize_smoke_dataset

    def _msg_text(msg: SftMessage) -> str:
        return "".join(p.text for p in msg.parts if isinstance(p, TextPartSpec))

    qwen35_proc = DeterministicMockProcessor(image_tokens_per_image=8, think_mode="qwen35")
    plain_proc = DeterministicMockProcessor(image_tokens_per_image=8, think_mode="none")
    assert _detect_think_open_prefill(qwen35_proc) == "<think>\n"
    assert _detect_think_open_prefill(plain_proc) == ""

    # 1. Synthesize thinking smoke dataset and verify all 5 slices pass loss masking & dry run
    smoke_dir = tmp_path / "thinking_smoke"
    train_jsonl = synthesize_smoke_dataset(
        smoke_dir, count=15, image_size=64, seed=11, repo_root=REPO_ROOT, enable_thinking=True
    )
    manifest = json.loads((smoke_dir / "build_manifest.json").read_text(encoding="utf-8"))
    assert manifest["thinking_mode"] is True

    records = load_sft_jsonl(train_jsonl, verify_prompt_pack=True)
    critique_recs = [r for r in records if r.task_kind == "critique"]
    assert critique_recs
    for rec in critique_recs:
        asst_msgs = [m for m in rec.messages if m.role == "assistant"]
        assert len(asst_msgs) == 2
        # BP.6 §3.1: Turn 1 of ALL critique records (including <ACCEPT/>) is train=False, 0 <think>
        assert asst_msgs[0].train is False
        assert "<think>" not in _msg_text(asst_msgs[0])
        assert "</think>" not in _msg_text(asst_msgs[0])
        assert asst_msgs[1].train is True
        assert _msg_text(asst_msgs[1]).startswith("<think>\n")

    for proc in (qwen35_proc, plain_proc):
        reports = verify_loss_masking(records, proc, dataset_dir=smoke_dir, enable_thinking=True)
        assert len(reports) == len(records)
        for rec, rep in zip(records, reports, strict=True):
            assert rep.unmasked_tokens > 0
            assert rep.masked_tokens > 0
            # Verify `<think>\n` prefill is masked on qwen35, while body + closing tag is unmasked.
            enc = build_sft_labels(rec, proc, dataset_dir=smoke_dir, enable_thinking=True)
            unmasked_ids = [
                tid
                for tid, lbl in zip(enc.input_ids, enc.labels, strict=True)
                if lbl != IGNORE_INDEX
            ]
            unmasked_text = proc.decode(unmasked_ids, skip_special_tokens=False)
            assert "</think>\n\n" in unmasked_text
            assert unmasked_text.endswith("<|im_end|>")
            if proc is qwen35_proc:
                # Opening `<think>\n` was prompt-injected by Qwen3.5 Jinja -> masked to -100!
                assert not unmasked_text.startswith("<think>")
            else:
                # Non-prefilling processor trains `<think>\n` too.
                assert unmasked_text.startswith("<think>\n")

    collator = PerMessageTrainCollator(
        processor=qwen35_proc,
        dataset_dir=smoke_dir,
        max_seq_length=12288,
        enable_thinking=True,
        return_tensors="list",
    )
    batch = collator(records[:3])
    assert len(batch["input_ids"]) == 3
    assert len(batch["labels"]) == 3

    # 2. Strict BP.6 §3.1 pre-condition failures raise LossMaskAlignmentError
    def _mk_rec(msgs: list[SftMessage]) -> SftRecord:
        return SftRecord(
            id="bad_think",
            schema_version=1,
            task_kind="critique",
            prompt_pack_version="v2",
            prompt_pack_sha256="a" * 64,
            messages=msgs,
            provenance={
                "origin": "synth_corpus",
                "source_family_ids": ["fam_01"],
                "mutation_ops": [],
                "seed": 1,
            },
            estimated_tokens={"total": 100, "vision": 0, "assistant_trained": 20},
        )

    valid_think = "<think>\nChecked height +35%.\n</think>\n\n<ACCEPT/>"
    # (a) Non-final assistant turn marked train=True
    rec_trained_hist = _mk_rec(
        [
            SftMessage(role="system", train=False, parts=[TextPartSpec(text="sys")]),
            SftMessage(role="user", train=False, parts=[TextPartSpec(text="u1")]),
            SftMessage(role="assistant", train=True, parts=[TextPartSpec(text="draft")]),
            SftMessage(role="user", train=False, parts=[TextPartSpec(text="u2")]),
            SftMessage(role="assistant", train=True, parts=[TextPartSpec(text=valid_think)]),
        ]
    )
    with pytest.raises(LossMaskAlignmentError, match="non-final assistant"):
        build_sft_labels(rec_trained_hist, qwen35_proc, enable_thinking=True)

    # (b) Historical assistant turn contains <think>
    rec_hist_think = _mk_rec(
        [
            SftMessage(role="system", train=False, parts=[TextPartSpec(text="sys")]),
            SftMessage(role="user", train=False, parts=[TextPartSpec(text="u1")]),
            SftMessage(
                role="assistant",
                train=False,
                parts=[TextPartSpec(text="<think>\nold\n</think>\n\ndraft")],
            ),
            SftMessage(role="user", train=False, parts=[TextPartSpec(text="u2")]),
            SftMessage(role="assistant", train=True, parts=[TextPartSpec(text=valid_think)]),
        ]
    )
    with pytest.raises(LossMaskAlignmentError, match="forbids <think>"):
        build_sft_labels(rec_hist_think, qwen35_proc, enable_thinking=True)

    # (c) Final assistant turn missing </think>
    rec_unclosed = _mk_rec(
        [
            SftMessage(role="system", train=False, parts=[TextPartSpec(text="sys")]),
            SftMessage(role="user", train=False, parts=[TextPartSpec(text="u1")]),
            SftMessage(
                role="assistant",
                train=True,
                parts=[TextPartSpec(text="<think>\nmissing close tag")],
            ),
        ]
    )
    with pytest.raises(LossMaskAlignmentError, match="invalid thinking message"):
        build_sft_labels(rec_unclosed, qwen35_proc, enable_thinking=True)

    # (d) Trailing user message after final assistant turn
    rec_trailing_user = _mk_rec(
        [
            SftMessage(role="system", train=False, parts=[TextPartSpec(text="sys")]),
            SftMessage(role="user", train=False, parts=[TextPartSpec(text="u1")]),
            SftMessage(role="assistant", train=True, parts=[TextPartSpec(text=valid_think)]),
            SftMessage(role="user", train=False, parts=[TextPartSpec(text="extra")]),
        ]
    )
    with pytest.raises(LossMaskAlignmentError, match="final message"):
        build_sft_labels(rec_trailing_user, qwen35_proc, enable_thinking=True)

    # (e) Adversarial thinking edge case: user prompt contains literal `<think>`/`</think>`,
    # non-final assistant has trailing `\n` (trimmed by real Qwen3.5 Jinja `|trim`), and Unicode.
    rec_unicode_trim = _mk_rec(
        [
            SftMessage(role="system", train=False, parts=[TextPartSpec(text="sys")]),
            SftMessage(
                role="user",
                train=False,
                parts=[TextPartSpec(text="Prompt quoting <think> and </think> — pine 🌲")],
            ),
            SftMessage(
                role="assistant",
                train=False,
                parts=[TextPartSpec(text="Draft turn with trailing newline.\n")],
            ),
            SftMessage(role="user", train=False, parts=[TextPartSpec(text="Refine it.")]),
            SftMessage(
                role="assistant",
                train=True,
                parts=[TextPartSpec(text="<think>\nChecked 🌲 crown +35%.\n</think>\n\n<ACCEPT/>")],
            ),
        ]
    )
    enc_ut = build_sft_labels(rec_unicode_trim, qwen35_proc, enable_thinking=True)
    unmasked_ut = qwen35_proc.decode(
        [t for t, lbl in zip(enc_ut.input_ids, enc_ut.labels, strict=True) if lbl != IGNORE_INDEX],
        skip_special_tokens=False,
    )
    assert unmasked_ut.startswith("Checked")
    assert "</think>\n\n<ACCEPT/><|im_end|>" in unmasked_ut

    # 3. End-to-end offline dry-run of smoke_test_local.py --enable-thinking
    from training.smoke_test_local import check_smoke_loss_convergence

    ls, le = check_smoke_loss_convergence(
        [
            0.49, 0.48, 0.25, 0.35, 0.39, 0.14, 0.34, 0.45, 0.23, 0.47,
            0.44, 0.46, 0.20, 0.34, 0.14, 0.12, 0.15, 0.11, 0.21, 0.57,
        ]
    )
    assert le < 0.7 * ls
    with pytest.raises(RuntimeError, match="did not drop"):
        check_smoke_loss_convergence([0.50, 0.48, 0.49, 0.47, 0.46, 0.45, 0.44, 0.45])

    dry_args = build_smoke_parser().parse_args(
        [
            "--work-dir",
            str(tmp_path / "smoke_work"),
            "--count",
            "10",
            "--image-size",
            "64",
            "--max-seq-length",
            "22528",
            "--dry-run-schema-only",
            "--enable-thinking",
        ]
    )
    dry_report = run_smoke_test(dry_args)
    assert dry_report["mode"] == "dry_run_schema_only"
    assert dry_report["enable_thinking"] is True
    assert dry_report["check1_loss_masking"]["passed"] is True
    assert dry_report["check2_zero_truncation"]["passed"] is True


def test_bp6_sft_9b_vram_guard_and_gguf_commands() -> None:
    """Verify 9B VRAM fail-fast guard, Q4_K_M + reasoning-budget GGUF cmds, and SFT flag."""
    from training.sft_train import (
        check_gpu_vram_for_model,
        is_9b_model_name,
    )

    assert is_9b_model_name("unsloth/Qwen3.5-9B") is True
    assert is_9b_model_name("sft_v2_9b") is True
    assert is_9b_model_name("unsloth/Qwen3.5-4B") is False
    assert is_9b_model_name("unsloth/Qwen3.5-0.8B") is False

    gib = 1024**3
    with pytest.raises(RuntimeError, match="Colab A100"):
        check_gpu_vram_for_model("unsloth/Qwen3.5-9B", 24 * gib)
    assert check_gpu_vram_for_model("unsloth/Qwen3.5-9B", 40 * gib) == pytest.approx(40.0)
    assert check_gpu_vram_for_model("unsloth/Qwen3.5-9B", 80 * gib) == pytest.approx(80.0)
    assert check_gpu_vram_for_model("unsloth/Qwen3.5-4B", 24 * gib) == pytest.approx(24.0)

    cmds_9b = build_gguf_commands(
        merge_bf16_dir="/m",
        run_name="sft_v2_9b",
        model_name="unsloth/Qwen3.5-9B",
        enable_thinking=True,
    )
    assert len(cmds_9b) == 3  # convert + Q4_K_M + llama-server
    assert "Q4_K_M" in cmds_9b[1]
    assert "--mmproj mmproj-BF16.gguf" in cmds_9b[2]
    assert "-c 32768 -ctk q8_0 -ctv q8_0 -fa on -np 1" in cmds_9b[2]
    assert "--reasoning-budget 512" in cmds_9b[2]

    sft_args = build_sft_parser().parse_args(
        [
            "--train-jsonl",
            "t.jsonl",
            "--output-dir",
            "out",
            "--model",
            "unsloth/Qwen3.5-9B",
            "--enable-thinking",
        ]
    )
    assert sft_args.enable_thinking is True
    assert sft_args.model == "unsloth/Qwen3.5-9B"


def test_bp6_thinking_grpo_reward_decoupled_shaping() -> None:
    """Verify BP.6 §5.3 `<think>` parsing, decoupled answer/think shaping, and early-exit tok."""
    from training.grpo_reward import (
        GATE1_FAIL_REWARD,
        compute_thinking_budget_penalty,
        compute_total_pretrunc_penalty,
        parse_thinking_completion,
    )

    from rubberplant_ai.bench.schema import StatsRatioVsStarterAssertion

    # 1. parse_thinking_completion: prompt-prefilled, standalone, and malformed inputs
    t1, a1, e1 = parse_thinking_completion(
        "Compute trunk_h = 2.0.\n</think>\n\nDone.\n```rp\nF\n```"
    )
    assert e1 is None and t1 == "Compute trunk_h = 2.0." and a1 == "Done.\n```rp\nF\n```"

    t2, a2, e2 = parse_thinking_completion(
        "<think>\nCheck crown ratio.\n</think>\n\nUpdated.\n```rp\nF\n```"
    )
    assert e2 is None and t2 == "Check crown ratio." and a2 == "Updated.\n```rp\nF\n```"

    for bad, expected_err in (
        ("", "empty"),
        ("no closing tag at all\n```rp\nF\n```", "missing closing"),
        ("<think>\n   \n</think>\n\n```rp\nF\n```", "empty <think>"),
        ("<think>\nplan\n</think>\n   ", "empty post-</think>"),
        ("<think>\na <think> b\n</think>\n\nans", "duplicate"),
        ("<think>\nplan\n</think>\n\nans </think>", "stray"),
        ("<think>\nplan\n</think>\n\n<think>again</think>", "stray"),
    ):
        tb, ab, err = parse_thinking_completion(bad)
        assert tb is None and ab is None and err is not None and expected_err in err

    # 2. Thinking budget penalty & total pre-truncation ramp
    assert compute_thinking_budget_penalty(0) == pytest.approx(0.0)
    assert compute_thinking_budget_penalty(512) == pytest.approx(0.0)
    assert compute_thinking_budget_penalty(768) == pytest.approx(-0.10)
    assert compute_thinking_budget_penalty(1024) == pytest.approx(-0.20)
    assert compute_thinking_budget_penalty(2000) == pytest.approx(-0.20)

    assert compute_total_pretrunc_penalty(4224, max_completion_length=4608) == pytest.approx(0.0)
    assert compute_total_pretrunc_penalty(4416, max_completion_length=4608) == pytest.approx(-0.125)
    assert compute_total_pretrunc_penalty(4608, max_completion_length=4608) == pytest.approx(-0.25)

    # 3. End-to-end GrpoRewardEngine(enable_thinking=True) decoupled shaping
    starter = "settings { derivations = 2; }\nlet h = 1.0;\naxiom: F(h);\n"
    edited = "settings { derivations = 2; }\nlet h = 1.5;\naxiom: F(h);\n"
    starter_stats = _make_stats(height=2.0, crown_width=1.0, segments=40)
    good_stats = _make_stats(height=3.0, crown_width=1.0, segments=40)
    rec = _base_grpo_record(
        record_id="grpo_think_decoupled",
        category="param_edit",
        starter_source=starter,
        starter_stats=starter_stats,
        assertions=[
            StatsRatioVsStarterAssertion(
                kind="stats_ratio_vs_starter",
                metric="geometry.height",
                min_ratio=1.3,
                role="target",
            ),
            StatsRatioVsStarterAssertion(
                kind="stats_ratio_vs_starter",
                metric="geometry.crown_width",
                min_ratio=0.85,
                max_ratio=1.15,
                role="preservation",
            ),
        ],
    )

    class _StubWorker:
        def check(self, source: str, **_: Any) -> Any:
            ok = "BROKEN" not in source
            return types.SimpleNamespace(
                ok=ok, stderr=("" if ok else "error RP0001: syntax error")
            )

        def stats(self, source: str, **_: Any) -> Any:
            del source
            return types.SimpleNamespace(ok=True, stderr="", json_stdout=lambda: good_stats)

    class _StubPool:
        def close(self) -> None:
            pass

    def _word_counter(txt: str) -> int:
        return len(txt.split())

    engine = GrpoRewardEngine(
        pool=_StubPool(),  # type: ignore[arg-type]
        max_completion_length=4608,
        token_counter=_word_counter,
        enable_thinking=True,
    )
    worker = _StubWorker()

    # (a) Healthy 500-word <think> + 2,100-word answer (total 2,600): NO thinking-collapse penalty!
    think_500 = " ".join(["plan"] * 500)
    prose_2080 = " ".join(["note"] * 2080)
    comp_good = f"{think_500}\n</think>\n\n{prose_2080}\n```rp\n{edited}```"
    bd_good = engine.score_with_worker(worker, rec, comp_good)  # type: ignore[arg-type]
    assert bd_good.stopped_at is None
    assert bd_good.think_tokens == 500
    assert bd_good.answer_tokens <= 2200
    assert bd_good.think_penalty == pytest.approx(0.0)
    assert bd_good.concise_bonus == pytest.approx(0.15)
    assert bd_good.overlong_penalty == pytest.approx(0.0)
    assert bd_good.reward == pytest.approx(2.00)

    # (b) Bloated 768-word <think> + short answer -> -0.10 think_penalty, keeps +0.15 answer bonus
    think_768 = " ".join(["plan"] * 768)
    comp_long_think = f"{think_768}\n</think>\n\nRaised h.\n```rp\n{edited}```"
    bd_lt = engine.score_with_worker(worker, rec, comp_long_think)  # type: ignore[arg-type]
    assert bd_lt.think_tokens == 768
    assert bd_lt.think_penalty == pytest.approx(-0.10)
    assert bd_lt.concise_bonus == pytest.approx(0.15)
    assert bd_lt.reward == pytest.approx(1.90)

    # (c) Code fence ONLY inside <think>, none after </think> -> Gate 1 FAIL (-1.00)
    comp_fence_in_think = f"Draft:\n```rp\n{edited}```\n</think>\n\nLooks done."
    bd_fit = engine.score_with_worker(worker, rec, comp_fence_in_think)  # type: ignore[arg-type]
    assert bd_fit.stopped_at == "gate1_extract"
    assert bd_fit.reward == pytest.approx(GATE1_FAIL_REWARD)
    assert bd_fit.think_tokens > 0 and bd_fit.answer_tokens > 0

    # (d) Missing </think> -> Gate 1 FAIL (-1.00) AND attributes full tok to think_tokens!
    unclosed_comp = " ".join(["ramble"] * 120)
    bd_noclose = engine.score_with_worker(
        worker, rec, unclosed_comp  # type: ignore[arg-type]
    )
    assert bd_noclose.stopped_at == "gate1_extract"
    assert bd_noclose.reward == pytest.approx(GATE1_FAIL_REWARD)
    assert bd_noclose.think_tokens == 120
    assert bd_noclose.answer_tokens == 0

    # (e) Large starter_tokens (3600) + crisp 450-word <think> + 3700-word answer at 4608 ceiling
    long_starter = " ".join(["let x = 1;"] * 1200)  # 3600 words
    rec_big = _base_grpo_record(
        record_id="grpo_think_large_starter",
        category="param_edit",
        starter_source=starter,
        starter_stats=starter_stats,
        assertions=rec.assertions,
    )
    # Count starter as 3600 words via a custom counter to exercise starter-aware eff_full
    def _big_counter(txt: str) -> int:
        if txt == starter:
            return 3600
        return len(txt.split())

    engine_big = GrpoRewardEngine(
        pool=_StubPool(),  # type: ignore[arg-type]
        max_completion_length=4608,
        token_counter=_big_counter,
        enable_thinking=True,
    )
    think_450 = " ".join(["plan"] * 450)
    prose_3680 = " ".join(["note"] * 3680)
    comp_big = f"{think_450}\n</think>\n\n{prose_3680}\n```rp\n{edited}```"
    bd_big = engine_big.score_with_worker(worker, rec_big, comp_big)  # type: ignore[arg-type]
    assert bd_big.stopped_at is None
    assert bd_big.think_tokens == 450
    assert bd_big.think_penalty == pytest.approx(0.0)
    assert bd_big.concise_bonus == pytest.approx(0.15)
    assert bd_big.overlong_penalty == pytest.approx(0.0)
    assert bd_big.reward == pytest.approx(2.00)
    del long_starter

    # (f) Compile failure at Gate 2 still preserves think_tokens and answer_tokens for logging!
    comp_broken = f"{' '.join(['t'] * 40)}\n</think>\n\nFix.\n```rp\nBROKEN\n```"
    bd_g2 = engine.score_with_worker(worker, rec, comp_broken)  # type: ignore[arg-type]
    assert bd_g2.stopped_at == "gate2_compile"
    assert bd_g2.think_tokens == 40
    assert bd_g2.answer_tokens > 0


def test_bp6_grpo_step_alignment_peak_selection_and_checkpoint_staging(tmp_path: Path) -> None:
    """Verify BP.6 §5.3 step alignment, hardware presets, 25-step peak selection, and staging."""
    from training.grpo_train import (
        MERGE_MARKER_FILENAME,
        compute_optimizer_step,
        infer_sft_base_model_name,
        prepare_checkpoint_for_base_load,
        read_checkpoint_global_step,
        restore_reward_log_on_resume,
        run_grpo,
        select_grpo_hardware_preset,
        summarize_reward_log_windows,
        validate_grpo_paths,
    )

    # 1. compute_optimizer_step: A100-80GB (G=8, ga=8 -> 1) & A100-40GB (G=4, ga=8 -> 2)
    assert compute_optimizer_step(1, grad_accum=8, num_generations=8) == 1
    assert compute_optimizer_step(25, grad_accum=8, num_generations=8) == 25
    assert compute_optimizer_step(150, grad_accum=8, num_generations=8) == 150

    assert compute_optimizer_step(1, grad_accum=8, num_generations=4) == 1
    assert compute_optimizer_step(2, grad_accum=8, num_generations=4) == 1
    assert compute_optimizer_step(3, grad_accum=8, num_generations=4) == 2
    assert compute_optimizer_step(50, grad_accum=8, num_generations=4) == 25
    assert compute_optimizer_step(51, grad_accum=8, num_generations=4) == 26
    assert compute_optimizer_step(300, grad_accum=8, num_generations=4) == 150

    # 2. select_grpo_hardware_preset (including realistic reported GiB values)
    gib = 1024**3
    with pytest.raises(RuntimeError, match="A100"):
        select_grpo_hardware_preset(int(22.5 * gib), is_9b=True)
    p4_l4 = select_grpo_hardware_preset(int(22.5 * gib), is_9b=False)
    assert (p4_l4["num_generations"], p4_l4["grad_accum"], p4_l4["cli_workers"]) == (4, 4, 4)
    p9_40 = select_grpo_hardware_preset(int(39.56 * gib), is_9b=True)
    assert (p9_40["num_generations"], p9_40["grad_accum"], p9_40["cli_workers"]) == (4, 8, 4)
    p9_80 = select_grpo_hardware_preset(int(79.15 * gib), is_9b=True)
    assert (p9_80["num_generations"], p9_80["grad_accum"], p9_80["cli_workers"]) == (8, 8, 8)

    # 3. infer_sft_base_model_name (and hex temp path must NOT false-positive as 9B!)
    d1 = tmp_path / "sft_adapter_dir"
    d1.mkdir()
    (d1 / "adapter_config.json").write_text(
        json.dumps({"base_model_name_or_path": "unsloth/Qwen3.5-9B"}), encoding="utf-8"
    )
    assert infer_sft_base_model_name(d1) == "unsloth/Qwen3.5-9B"

    d2 = tmp_path / "merged_marker_dir"
    d2.mkdir()
    (d2 / MERGE_MARKER_FILENAME).write_text(
        json.dumps({"base_model_name_or_path": "unsloth/Qwen3.5-9B"}), encoding="utf-8"
    )
    assert infer_sft_base_model_name(d2) == "unsloth/Qwen3.5-9B"

    d3 = tmp_path / "sft_v2_9b" / "final"
    d3.mkdir(parents=True)
    assert infer_sft_base_model_name(d3) == "unsloth/Qwen3.5-9B"

    d_hex = tmp_path / "tmp_09b3a" / "final"
    d_hex.mkdir(parents=True)
    assert infer_sft_base_model_name(d_hex) == "unsloth/Qwen3.5-4B"

    # 4. summarize_reward_log_windows on G=4, ga=8 (300 batches -> 6 exact 25-step windows)
    log_path = tmp_path / "grpo_reward_log.jsonl"
    rows: list[str] = []
    # Peak at steps 51..75 (window 3 -> checkpoint-75)
    window_rewards = [0.85, 1.05, 1.32, 1.18, 0.95, 0.88]
    for batch_num in range(1, 301):
        step = compute_optimizer_step(batch_num, grad_accum=8, num_generations=4)
        win = (step - 1) // 25
        rows.append(
            json.dumps(
                {
                    "batch": batch_num,
                    "step": step,
                    "count": 4,
                    "mean_reward": window_rewards[win],
                    "mean_p_target": 0.4 + 0.05 * win,
                    "mean_tokens": 1800.0,
                    "mean_think_tokens": 220.0 + 10.0 * win,
                    "anti_cheat_hits": 0,
                    "gate_outcomes": {"passed_all_gates": 3, "gate2_compile": 1},
                }
            )
        )
    log_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    wins, peak = summarize_reward_log_windows(log_path, window_steps=25)
    assert len(wins) == 6
    assert [w["checkpoint_name"] for w in wins] == [
        "checkpoint-25",
        "checkpoint-50",
        "checkpoint-75",
        "checkpoint-100",
        "checkpoint-125",
        "checkpoint-150",
    ]
    assert all(w["rollouts"] == 200 and w["complete"] for w in wins)
    assert wins[2]["mean_reward"] == pytest.approx(1.32)
    assert wins[2]["mean_think_tokens"] == pytest.approx(240.0)
    assert wins[2]["pass_rate"] == pytest.approx(0.75)
    assert peak == "checkpoint-75"

    # Restricting available_checkpoints picks best available checkpoint (checkpoint-100)
    _, peak_avail = summarize_reward_log_windows(
        log_path, window_steps=25, available_checkpoints=["checkpoint-100", "checkpoint-150"]
    )
    assert peak_avail == "checkpoint-100"

    # 4b. Resume pruning after mid-window crash (step 63 -> resume checkpoint-50) & deduplication
    crash_log = tmp_path / "crash_reward_log.jsonl"
    crash_rows = [
        json.dumps({"batch": i, "step": i, "count": 8, "mean_reward": 0.9, "mean_p_target": 0.5})
        for i in range(1, 64)
    ]
    crash_log.write_text("\n".join(crash_rows) + "\n", encoding="utf-8")
    pruned_last = restore_reward_log_on_resume(crash_log, None, max_step=50)
    assert pruned_last == 50
    remaining = [json.loads(ln) for ln in crash_log.read_text(encoding="utf-8").splitlines() if ln]
    assert len(remaining) == 50 and remaining[-1]["step"] == 50

    # Regression deduplication: simulate stale rows 51..60 overwritten on resume at step 51
    dup_log = tmp_path / "dup_log.jsonl"
    dup_rows = [
        json.dumps(
            {"batch": i, "step": i, "count": 8, "mean_reward": 0.5, "mean_think_tokens": 100.0}
        )
        for i in range(1, 61)
    ] + [
        json.dumps(
            {
                "batch": 60 + k,
                "step": 50 + k,
                "count": 4,
                "mean_reward": 1.5,
                "mean_think_tokens": 200.0,
            }
        )
        for k in range(1, 26)
    ]
    dup_log.write_text("\n".join(dup_rows) + "\n", encoding="utf-8")
    dup_wins, dup_peak = summarize_reward_log_windows(dup_log, window_steps=25)
    assert len(dup_wins) == 3
    assert dup_wins[2]["rollouts"] == 100  # 25 steps * 4 rollouts (stale 51..60 dropped!)
    assert dup_wins[2]["mean_reward"] == pytest.approx(1.5)
    assert dup_wins[2]["mean_think_tokens"] == pytest.approx(200.0)
    assert dup_peak == "checkpoint-75"

    # Legacy BP.5 log (no "step" field) + non-finite values ignored safely
    legacy_log = tmp_path / "legacy_log.jsonl"
    legacy_log.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "batch": i,
                        "count": 4,
                        "mean_reward": (1.1 if i > 25 else 0.7),
                        "mean_p_target": 0.5,
                    }
                )
                for i in range(1, 51)
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    leg_wins, leg_peak = summarize_reward_log_windows(legacy_log, window_steps=25)
    assert len(leg_wins) == 2 and leg_peak == "checkpoint-50"
    assert leg_wins[0]["mean_think_tokens"] is None

    # 5. prepare_checkpoint_for_base_load copies ONLY adapter files (omits text-only tokenizer
    #    config & optimizer states so merged_sft_base_dir's full multimodal processor is kept!)
    merged_base = tmp_path / "merged_sft_base"
    merged_base.mkdir()
    (merged_base / "config.json").write_text("{}\n", encoding="utf-8")
    (merged_base / "model.safetensors").write_bytes(b"bf16_weights")

    ckpt_src = tmp_path / "checkpoint-75"
    ckpt_src.mkdir()
    (ckpt_src / "adapter_config.json").write_text(
        json.dumps({"r": 32, "lora_alpha": 64, "base_model_name_or_path": "/content/stale_path"}),
        encoding="utf-8",
    )
    (ckpt_src / "adapter_model.safetensors").write_bytes(b"lora_75")
    (ckpt_src / "tokenizer_config.json").write_text('{"padding_side": "left"}\n', encoding="utf-8")
    (ckpt_src / "trainer_state.json").write_text('{"global_step": 75}\n', encoding="utf-8")
    (ckpt_src / "optimizer.pt").write_bytes(b"huge_optimizer_state")
    (ckpt_src / "scheduler.pt").write_bytes(b"sched")

    assert read_checkpoint_global_step(ckpt_src) == 75
    staged = prepare_checkpoint_for_base_load(
        ckpt_src, merged_sft_base_dir=merged_base, staging_dir=tmp_path / "staging"
    )
    staged_cfg = json.loads((staged / "adapter_config.json").read_text(encoding="utf-8"))
    assert staged_cfg["base_model_name_or_path"] == str(merged_base.resolve())
    assert (staged / "adapter_model.safetensors").is_file()
    assert not (staged / "tokenizer_config.json").exists()
    assert not (staged / "optimizer.pt").exists()
    assert not (staged / "scheduler.pt").exists()
    # Original checkpoint untouched!
    orig_cfg = json.loads((ckpt_src / "adapter_config.json").read_text(encoding="utf-8"))
    assert orig_cfg["base_model_name_or_path"] == "/content/stale_path"

    # validate_grpo_paths rejects merge_bf16_dir overlapping output_dir
    with pytest.raises(ValueError, match="must not equal or overlap --output-dir"):
        validate_grpo_paths(
            sft_adapter=d1,
            merged_sft_dir=None,
            merge_bf16_dir=tmp_path / "grpo_out" / "merged",
            output_dir=tmp_path / "grpo_out",
        )

    # 6. Parser / validation checks for --export-checkpoint vs --grpo-jsonl
    missing_both = build_grpo_parser().parse_args(["--sft-adapter", str(d1), "--output-dir", "out"])
    with pytest.raises(ValueError, match="--grpo-jsonl is required"):
        run_grpo(missing_both)

    exp_no_merge = build_grpo_parser().parse_args(
        [
            "--sft-adapter",
            str(d1),
            "--output-dir",
            "out",
            "--export-checkpoint",
            str(ckpt_src),
        ]
    )
    with pytest.raises(ValueError, match="--export-checkpoint requires --merge-bf16-dir"):
        run_grpo(exp_no_merge)
