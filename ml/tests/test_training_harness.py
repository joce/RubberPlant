"""Offline unit tests (and optional live CLI integration test) for `ml/training/` (BP.5 PR 8).

Runs completely without `torch`, `unsloth`, or `trl` installed.
"""

from __future__ import annotations

import ast
import json
import sys
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import Any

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
    PerMessageTrainCollator,
    SftRecord,
    TruncationError,
    build_sft_labels,
    load_grpo_jsonl,
    load_sft_jsonl,
    verify_grpo_prompt_lengths,
    verify_loss_masking,
    verify_zero_truncation,
)
from training.grpo_reward import (  # noqa: E402
    GrpoRewardEngine,
    compute_concise_shaping,
    compute_rule_similarity,
    make_trl_reward_func,
)
from training.grpo_train import CLI_HEALTH_PROBE_SOURCE, resolve_grpo_grad_accum  # noqa: E402
from training.grpo_train import build_parser as build_grpo_parser  # noqa: E402
from training.sft_train import (  # noqa: E402
    apply_language_only_lora,
    audit_language_only_lora,
    build_gguf_commands,
    sync_checkpoint_to_drive,
)
from training.sft_train import build_parser as build_sft_parser  # noqa: E402
from training.smoke_test_local import (  # noqa: E402
    DeterministicMockProcessor,
    _sample_rp,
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
