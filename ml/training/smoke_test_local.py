"""Stage 0 local 8 GB RTX 4070 `Qwen3.5-0.8B` smoke-test harness (BP.5 §6.1).

Validates all 4 pre-Colab gates at $0 compute cost:
1. Per-message `train` loss-masking assertion (100% of `train=False` masked `-100`,
   100% of `train=True` assistant turns including EOS unmasked).
2. Zero-truncation check against `max_seq_length`.
3. 20-step bf16 language-only LoRA training check with images -> 0 NaN loss/grads,
   0 trainable vision/projector params, and `loss_end < 0.7 * loss_start`.
4. Save LoRA adapter -> reload -> merge to bf16 -> print exact GGUF conversion commands
   paired with untouched base `mmproj-BF16.gguf` (plus optional `--live-server-url` edit check).

Also supports `--dry-run-schema-only` for pure CPU/CI verification without GPU/Unsloth.
"""

from __future__ import annotations

import argparse
import inspect
import json
import math
import random
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

DEFAULT_SMOKE_MODEL = "unsloth/Qwen3.5-0.8B"
DEFAULT_SMOKE_COUNT = 64
DEFAULT_SMOKE_STEPS = 20
DEFAULT_SMOKE_IMAGE_SIZE = 768
DEFAULT_SMOKE_MAX_SEQ_LENGTH = 12288


def _ensure_import_paths() -> None:
    ml_dir = Path(__file__).resolve().parent.parent
    for path in (str(ml_dir), str(ml_dir / "src")):
        if path not in sys.path:
            sys.path.insert(0, path)


class DeterministicMockProcessor:
    """Offline ChatML + multimodal `<|image_pad|>` processor for `--dry-run-schema-only` & tests."""

    def __init__(
        self,
        *,
        image_tokens_per_image: int = 16,
        think_mode: str = "none",
    ) -> None:
        if think_mode not in ("none", "inline_all", "gen_only", "qwen35"):
            raise ValueError(f"unsupported think_mode {think_mode!r}")
        self.image_tokens_per_image = image_tokens_per_image
        self.think_mode = think_mode
        self.eos_token = "<|im_end|>"
        self.pad_token = "<|endoftext|>"
        self.image_token = "<|image_pad|>"
        self._vocab: dict[str, int] = {
            "<|endoftext|>": 0,
            "<|im_start|>": 1,
            "<|im_end|>": 2,
            "<|vision_start|>": 3,
            "<|image_pad|>": 4,
            "<|vision_end|>": 5,
            "<think>": 6,
            "</think>": 7,
        }
        self._inv_vocab: dict[int, str] = {v: k for k, v in self._vocab.items()}
        self.pad_token_id = 0
        self.eos_token_id = 2
        self.vision_start_token_id = 3
        self.image_token_id = 4
        self.vision_end_token_id = 5
        self.tokenizer = self
        self._token_re = re.compile(
            r"<\|im_start\|>|<\|im_end\|>|<\|vision_start\|>|<\|image_pad\|>|<\|vision_end\|>"
            r"|<think>|</think>|\r?\n|[A-Za-z0-9_]+|[^\sA-Za-z0-9_]|[ \t]+"
        )

    def _id_for(self, piece: str) -> int:
        tid = self._vocab.get(piece)
        if tid is None:
            tid = len(self._vocab)
            self._vocab[piece] = tid
            self._inv_vocab[tid] = piece
        return tid

    def convert_tokens_to_ids(self, token: str) -> int:
        return self._vocab.get(token, -1)

    def decode(self, ids: Sequence[int], *, skip_special_tokens: bool = False) -> str:
        specials = {0, 1, 2, 3, 4, 5}
        parts = [
            self._inv_vocab.get(int(i), "")
            for i in ids
            if not (skip_special_tokens and int(i) in specials)
        ]
        return "".join(parts)

    def _render_content(self, content: Any) -> str:
        if isinstance(content, str):
            return content
        chunks: list[str] = []
        for part in content:
            if isinstance(part, Mapping):
                ptype = part.get("type")
                if ptype == "text":
                    chunks.append(str(part.get("text", "")))
                elif ptype == "image":
                    chunks.append("<|vision_start|><|image_pad|><|vision_end|>")
        return "".join(chunks)

    def apply_chat_template(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tokenize: bool = False,
        add_generation_prompt: bool = False,
        enable_thinking: bool = False,
    ) -> str:
        if tokenize:
            raise ValueError("DeterministicMockProcessor expects tokenize=False")
        last_user_idx = -1
        for idx, msg in enumerate(messages):
            if msg.get("role") == "user":
                last_user_idx = idx

        parts: list[str] = []
        for idx, msg in enumerate(messages):
            role = str(msg["role"])
            body = self._render_content(msg["content"])
            if role == "assistant":
                if self.think_mode == "qwen35":
                    # Mirror real Qwen3.5 Jinja chat_template:
                    # - Historical turns (idx <= last_user_idx) strip `<think>...</think>`.
                    # - Final turn (idx > last_user_idx) checks `</think>` in content:
                    #   when present & enable_thinking, emits trimmed `<think>...` + answer;
                    #   when absent, unconditionally injects `<think>\n\n</think>\n\n`.
                    if idx <= last_user_idx:
                        body = re.sub(r"^<think>.*?</think>\s*", "", body, flags=re.DOTALL).strip()
                    elif enable_thinking:
                        close_idx = body.find("</think>")
                        if close_idx >= 0:
                            think_part = body[:close_idx]
                            if think_part.lstrip().startswith("<think>"):
                                think_part = think_part.lstrip()[len("<think>") :]
                            ans_part = body[close_idx + len("</think>") :]
                            body = f"<think>\n{think_part.strip()}\n</think>\n\n{ans_part.strip()}"
                        else:
                            body = f"<think>\n\n</think>\n\n{body.strip()}"
                    else:
                        if not body.startswith("<think>\n\n</think>\n\n"):
                            body = f"<think>\n\n</think>\n\n{body}"
                elif self.think_mode == "inline_all" and not enable_thinking:
                    if not body.startswith("<think>\n\n</think>\n\n"):
                        body = f"<think>\n\n</think>\n\n{body}"
                elif self.think_mode == "gen_only" and idx < last_user_idx:
                    # Simulate Qwen3 stripping <think>...</think> on historical turns.
                    body = re.sub(r"^<think>.*?</think>\s*", "", body, flags=re.DOTALL)
            parts.append(f"<|im_start|>{role}\n{body}<|im_end|>\n")

        if add_generation_prompt:
            if self.think_mode == "qwen35":
                if enable_thinking:
                    parts.append("<|im_start|>assistant\n<think>\n")
                else:
                    parts.append("<|im_start|>assistant\n<think>\n\n</think>\n\n")
            elif self.think_mode in ("inline_all", "gen_only") and not enable_thinking:
                parts.append("<|im_start|>assistant\n<think>\n\n</think>\n\n")
            else:
                parts.append("<|im_start|>assistant\n")
        return "".join(parts)

    def _encode_str(self, text: str) -> list[int]:
        return [self._id_for(tok) for tok in self._token_re.findall(text)]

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
        del add_special_tokens, padding, truncation, return_tensors
        single = isinstance(text, str)
        texts = [text] if single else list(text)
        encoded_batch: list[list[int]] = []
        img_cursor = 0
        imgs = list(images) if images is not None else []

        for item_text in texts:
            ids = self._encode_str(item_text)
            if imgs:
                expanded: list[int] = []
                for tid in ids:
                    if tid == self.image_token_id and img_cursor < len(imgs):
                        expanded.extend([self.image_token_id] * self.image_tokens_per_image)
                        img_cursor += 1
                    else:
                        expanded.append(tid)
                ids = expanded
            encoded_batch.append(ids)

        mm_types = [
            [1 if tid == self.image_token_id else 0 for tid in seq] for seq in encoded_batch
        ]
        if single:
            return {
                "input_ids": encoded_batch[0],
                "attention_mask": [1] * len(encoded_batch[0]),
                "mm_token_type_ids": mm_types[0],
            }
        return {
            "input_ids": encoded_batch,
            "attention_mask": [[1] * len(seq) for seq in encoded_batch],
            "mm_token_type_ids": mm_types,
        }


def _make_dummy_contact_sheet(path: Path, *, size: int, seed: int) -> None:
    """Create a deterministic 2x2 botanical silhouette contact-sheet PNG."""
    rng = random.Random(seed)
    img = Image.new("RGB", (size, size), color=(244, 246, 244))
    draw = ImageDraw.Draw(img)
    half = size // 2
    draw.line([(half, 0), (half, size)], fill=(200, 205, 200), width=2)
    draw.line([(0, half), (size, half)], fill=(200, 205, 200), width=2)

    trunk_color = (92, 66, 44)
    canopy_color = (
        rng.randint(36, 76),
        rng.randint(104, 152),
        rng.randint(44, 82),
    )
    for qx in (0, half):
        for qy in (0, half):
            cx = qx + half // 2
            base_y = qy + int(half * 0.85)
            top_y = qy + int(half * (0.28 + rng.uniform(-0.06, 0.06)))
            spread = int(half * rng.uniform(0.18, 0.30))
            draw.line([(cx, base_y), (cx, top_y)], fill=trunk_color, width=max(2, size // 96))
            draw.ellipse(
                [(cx - spread, top_y - spread // 2), (cx + spread, top_y + spread)],
                fill=canopy_color,
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


def _sample_rp(
    *,
    trunk_h: float,
    branch_ang: float,
    width: float,
    derivs: int = 4,
    with_weight: bool = False,
    broken: bool = False,
) -> str:
    if broken:
        return (
            f"settings {{ derivations = {derivs}; angle = {branch_ang:.1f}; }}\n"
            f"let trunk_h = {trunk_h:.2f};\n"
            "axiom: !(0.12) F(trunk_h) Apex(3)\n"  # missing semicolon (RP00xx)
            "Apex(n) : when n > 0 -> [ +(25) F(0.6) Apex(n - 1) ];\n"
        )
    if with_weight:
        return (
            f"settings {{ derivations = {derivs}; angle = {branch_ang:.1f}; }}\n"
            f"let trunk_h = {trunk_h:.2f};\n"
            f"let base_w = {width:.3f};\n"
            "axiom: !(base_w) F(trunk_h) Apex(3);\n"
            "Apex(n) :\n"
            "  when n > 0 weight 0.6 -> F(0.55) [ +(28) F(0.45) Apex(n - 1) ] "
            "[ -(26) /(137.5) F(0.45) Apex(n - 1) ]\n"
            "  when n > 0 weight 0.4 -> F(0.50) [ +(34) /(90) F(0.42) Apex(n - 1) ] "
            "[ -(32) /(225) F(0.42) Apex(n - 1) ]\n"
            "  else -> { . +(20) f(0.25) . -(40) f(0.25) . };\n"
        )
    return (
        f"settings {{ derivations = {derivs}; angle = {branch_ang:.1f}; }}\n"
        f"let trunk_h = {trunk_h:.2f};\n"
        f"let base_w = {width:.3f};\n"
        "axiom: !(base_w) F(trunk_h) Apex(3);\n"
        "Apex(n) :\n"
        "  when n > 0 -> F(0.55) [ +(28) F(0.45) Apex(n - 1) ] "
        "[ -(28) /(137.5) F(0.45) Apex(n - 1) ]\n"
        "  else -> { . +(20) f(0.25) . -(40) f(0.25) . };\n"
    )


def _sample_stats(
    *, height: float, crown_width: float, segments: int, width_max: float
) -> dict[str, Any]:
    aspect = (height / crown_width) if crown_width > 0 else 1.0
    half_w = crown_width * 0.5
    return {
        "derivation": {
            "steps": 4,
            "derived_modules": segments * 3,
            "drawing_modules": segments * 2,
            "max_bracket_depth": 3,
            "total_rule_firings": segments,
            "rule_firings": [{"line": 5, "predecessor": "Apex", "arity": 1, "count": segments}],
        },
        "geometry": {
            "height": round(height, 3),
            "crown_width": round(crown_width, 3),
            "aspect_ratio": round(aspect, 3),
            "segment_count": segments,
            "polygon_count": max(8, segments // 2),
            "gc_count": 0,
            "surface_count": 0,
            "total_segment_length": round(height * 4.2, 3),
            "width_min": round(width_max * 0.25, 4),
            "width_max": round(width_max, 4),
            "center_of_mass": [0.0, round(height * 0.52, 3), 0.0],
            "lean": [0.02, -0.01],
            "bbox": {
                "min": [-round(half_w, 3), 0.0, -round(half_w, 3)],
                "max": [round(half_w, 3), round(height, 3), round(half_w, 3)],
                "extent": [round(crown_width, 3), round(height, 3), round(crown_width, 3)],
            },
            "branch_order": [
                {
                    "order": 0,
                    "segment_count": 4,
                    "polygon_count": 0,
                    "total_length": round(height, 3),
                },
                {
                    "order": 1,
                    "segment_count": max(8, segments - 4),
                    "polygon_count": max(8, segments // 2),
                    "total_length": round(height * 3.2, 3),
                },
            ],
        },
    }


def synthesize_smoke_dataset(
    output_dir: Path,
    *,
    count: int = DEFAULT_SMOKE_COUNT,
    image_size: int = DEFAULT_SMOKE_IMAGE_SIZE,
    seed: int = 42,
    repo_root: Path | None = None,
    enable_thinking: bool = False,
) -> Path:
    """Create a deterministic multimodal §5.3 mini-dataset covering all 5 `task_kind`s."""
    _ensure_import_paths()

    from rubberplant_ai.agent.prompts import (
        build_critique_user_prompt,
        build_edit_user_prompt,
        build_generate_user_prompt,
        build_repair_user_prompt,
        estimate_tokens,
        load_prompt_pack,
    )
    from rubberplant_ai.agent.stats_summary import format_stats_summary
    from rubberplant_ai.synth.tokens import format_thinking_response

    if count < 5:
        raise ValueError(f"smoke dataset count must be >= 5 to cover all 5 task kinds, got {count}")

    output_dir.mkdir(parents=True, exist_ok=True)
    images_dir = output_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)

    pack = load_prompt_pack(repo_root=repo_root, version="v2")
    task_kinds = ("param_edit", "struct_edit", "generation", "repair", "critique")

    # Pre-generate 8 distinct synthetic contact-sheet PNGs and reuse across records for speed.
    shared_pngs: list[str] = []
    for img_idx in range(8):
        rel = f"images/smoke_sheet_{img_idx:02d}.png"
        _make_dummy_contact_sheet(output_dir / rel, size=image_size, seed=seed + img_idx * 17)
        shared_pngs.append(rel)

    jsonl_path = output_dir / "train.jsonl"
    lines: list[str] = []

    for i in range(count):
        kind = task_kinds[i % len(task_kinds)]
        rid = f"smoke_{kind}_{i:04d}"
        png_rel = shared_pngs[i % len(shared_pngs)]
        png_rel_alt = shared_pngs[(i + 3) % len(shared_pngs)]

        base_h = 1.4 + (i % 7) * 0.15
        base_ang = 24.0 + (i % 5) * 2.0
        base_w = 0.08 + (i % 4) * 0.015
        starter_rp = _sample_rp(trunk_h=base_h, branch_ang=base_ang, width=base_w)
        starter_stats = _sample_stats(
            height=base_h * 2.2, crown_width=base_h * 1.4, segments=36, width_max=base_w
        )
        starter_summary = format_stats_summary(starter_stats)

        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "train": False,
                "parts": [{"type": "text", "text": pack.system_prompt}],
            }
        ]
        vision_count = 0

        if kind == "param_edit":
            target_h = base_h * 1.35
            edited_rp = _sample_rp(trunk_h=target_h, branch_ang=base_ang + 8.0, width=base_w)
            instruction = (
                f"Increase trunk height by ~35% (adjust `trunk_h` from {base_h:.2f} to "
                f"{target_h:.2f}) and widen branching angle while preserving `base_w`."
            )
            attach_img = (i % 4) != 0
            user_parts: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": build_edit_user_prompt(
                        starter_rp,
                        instruction,
                        starter_stats_summary=starter_summary,
                        has_starter_image=attach_img,
                    ),
                }
            ]
            if attach_img:
                user_parts.append({"type": "image", "path": png_rel})
                vision_count += 1
            messages.append({"role": "user", "train": False, "parts": user_parts})
            asst_text = (
                f"I increased `trunk_h` from {base_h:.2f} to {target_h:.2f} and widened `angle` "
                f"from {base_ang:.1f} to {base_ang + 8.0:.1f} while keeping "
                f"`base_w = {base_w:.3f}` unchanged.\n\n```rp\n{edited_rp.rstrip()}\n```"
            )
            if enable_thinking:
                think_body = (
                    f"Target: +35% height via `trunk_h` ({base_h:.2f} -> {target_h:.2f}) and "
                    f"wider `angle` ({base_ang:.1f} -> {base_ang + 8.0:.1f}).\n"
                    f"Preservation: keep `base_w = {base_w:.3f}` and `Apex` topology unchanged.\n"
                    "Budget check: derivations=4 stays far below 200k modules with 0 warnings."
                )
                asst_text = format_thinking_response(think_body, asst_text)
            messages.append(
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": asst_text}]}
            )
            mut_ops = ["ParamLetSingle"]

        elif kind == "struct_edit":
            edited_rp = _sample_rp(
                trunk_h=base_h, branch_ang=base_ang, width=base_w, with_weight=True
            )
            instruction = (
                "Convert the deterministic `Apex` branching rule into a stochastic `weight` "
                "production with two distinct weighted branching alternatives."
            )
            attach_img = (i % 4) != 0
            user_parts = [
                {
                    "type": "text",
                    "text": build_edit_user_prompt(
                        starter_rp,
                        instruction,
                        starter_stats_summary=starter_summary,
                        has_starter_image=attach_img,
                    ),
                }
            ]
            if attach_img:
                user_parts.append({"type": "image", "path": png_rel})
                vision_count += 1
            messages.append({"role": "user", "train": False, "parts": user_parts})
            asst_text = (
                "I replaced the deterministic `Apex(n)` clause with two `weight` branches "
                "(0.6 and 0.4) using distinct pitch/roll angles while keeping trunk dimensions.\n\n"
                f"```rp\n{edited_rp.rstrip()}\n```"
            )
            if enable_thinking:
                think_body = (
                    "Plan: convert `Apex(n)` into two stochastic `weight` clauses (0.6 and 0.4) "
                    "after `:` and `when n > 0`, keeping `else` leaf polygon clause intact.\n"
                    f"Preservation: retain `trunk_h = {base_h:.2f}` and `base_w = {base_w:.3f}`.\n"
                    "Safety check: balanced brackets, explicit `weight` syntax, 0 warnings."
                )
                asst_text = format_thinking_response(think_body, asst_text)
            messages.append(
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": asst_text}]}
            )
            mut_ops = ["StructAddWeight"]

        elif kind == "generation":
            gen_rp = _sample_rp(
                trunk_h=base_h + 0.3, branch_ang=base_ang + 4.0, width=base_w, with_weight=True
            )
            instruction = (
                f"Create a compact woody sapling (~{base_h * 2.4:.1f} units tall) with "
                "stochastic `weight` 3D branching and polygonal leaf clusters at branch tips."
            )
            messages.append(
                {
                    "role": "user",
                    "train": False,
                    "parts": [{"type": "text", "text": build_generate_user_prompt(instruction)}],
                }
            )
            asst_text = (
                f"I constructed a 4-derivation sapling with `trunk_h = {base_h + 0.3:.2f}`, "
                "weighted 3D lateral forks, and terminal polygon leaves.\n\n"
                f"```rp\n{gen_rp.rstrip()}\n```"
            )
            if enable_thinking:
                think_body = (
                    f"Blueprint: compact sapling (~{base_h * 2.4:.1f} tall) with `trunk_h = "
                    f"{base_h + 0.3:.2f}`, `base_w = {base_w:.3f}`, and 3D roll angles.\n"
                    "Structure: 4 derivations of weighted `Apex(n)` forks ending in "
                    "`{ . ... . }` polygon leaf clusters.\n"
                    "Budget check: 2^4 = 16 tips << 200k module limit, balanced brackets."
                )
                asst_text = format_thinking_response(think_body, asst_text)
            messages.append(
                {"role": "assistant", "train": True, "parts": [{"type": "text", "text": asst_text}]}
            )
            mut_ops = ["AlphaRename"]

        elif kind == "repair":
            broken_rp = _sample_rp(
                trunk_h=base_h * 1.25, branch_ang=base_ang, width=base_w, broken=True
            )
            fixed_rp = _sample_rp(trunk_h=base_h * 1.25, branch_ang=base_ang, width=base_w)
            instruction = f"Increase `trunk_h` to {base_h * 1.25:.2f} with zero compile warnings."
            messages.append(
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {
                            "type": "text",
                            "text": build_edit_user_prompt(
                                starter_rp,
                                instruction,
                                starter_stats_summary=starter_summary,
                                has_starter_image=True,
                            ),
                        },
                        {"type": "image", "path": png_rel},
                    ],
                }
            )
            vision_count += 1
            messages.append(
                {
                    "role": "assistant",
                    "train": False,
                    "parts": [
                        {
                            "type": "text",
                            "text": (
                                "Attempting trunk height increase.\n\n"
                                f"```rp\n{broken_rp.rstrip()}\n```"
                            ),
                        }
                    ],
                }
            )
            messages.append(
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {
                            "type": "text",
                            "text": build_repair_user_prompt(
                                attempt_source=broken_rp,
                                status="compile_error",
                                diagnostics=["error RP0001: line 3: expected ';' after axiom"],
                            ),
                        }
                    ],
                }
            )
            fixed_text = (
                "Added the missing `;` terminator on the `axiom:` declaration and restored the "
                "complete `Apex(n)` production rule.\n\n"
                f"```rp\n{fixed_rp.rstrip()}\n```"
            )
            if enable_thinking:
                think_body = (
                    "Diagnostic triage: `RP0001` at line 3 indicates missing `;` after `axiom:`.\n"
                    f"Fix: terminate `axiom:` with `;`, keep `trunk_h = {base_h * 1.25:.2f}` and "
                    f"`base_w = {base_w:.3f}`, and restore the full `Apex(n)` rule with `else`."
                )
                fixed_text = format_thinking_response(think_body, fixed_text)
            messages.append(
                {
                    "role": "assistant",
                    "train": True,
                    "parts": [{"type": "text", "text": fixed_text}],
                }
            )
            mut_ops = ["FaultSyntax"]

        else:  # critique (BP.5: Accept [T, T]; BP.6 --enable-thinking: Turn 1 always train=False)
            is_accept = (i // len(task_kinds)) % 2 == 0
            target_h = base_h * 1.35
            undershot_rp = _sample_rp(trunk_h=base_h * 1.05, branch_ang=base_ang, width=base_w)
            good_rp = _sample_rp(trunk_h=target_h, branch_ang=base_ang + 6.0, width=base_w)
            instruction = f"Grow canopy height by ~35% via `trunk_h = {target_h:.2f}`."
            messages.append(
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {
                            "type": "text",
                            "text": build_edit_user_prompt(
                                starter_rp,
                                instruction,
                                starter_stats_summary=starter_summary,
                                has_starter_image=True,
                            ),
                        },
                        {"type": "image", "path": png_rel},
                    ],
                }
            )
            vision_count += 1

            turn1_rp = good_rp if is_accept else undershot_rp
            turn1_stats = _sample_stats(
                height=(target_h if is_accept else base_h * 1.05) * 2.2,
                crown_width=base_h * 1.5,
                segments=38,
                width_max=base_w,
            )
            messages.append(
                {
                    "role": "assistant",
                    "train": (False if enable_thinking else is_accept),
                    "parts": [
                        {
                            "type": "text",
                            "text": (
                                f"Adjusted `trunk_h` to "
                                f"{(target_h if is_accept else base_h * 1.05):.2f} "
                                "to increase height.\n\n"
                                f"```rp\n{turn1_rp.rstrip()}\n```"
                            ),
                        }
                    ],
                }
            )
            critique_summary = format_stats_summary(turn1_stats, starter_stats=starter_stats)
            messages.append(
                {
                    "role": "user",
                    "train": False,
                    "parts": [
                        {
                            "type": "text",
                            "text": build_critique_user_prompt(
                                instruction=instruction,
                                current_source=turn1_rp,
                                stats_summary=critique_summary,
                                has_image=True,
                            ),
                        },
                        {"type": "image", "path": png_rel_alt},
                    ],
                }
            )
            vision_count += 1

            if is_accept:
                h_start = starter_stats["geometry"]["height"]
                h_turn1 = turn1_stats["geometry"]["height"]
                if enable_thinking:
                    think_body = (
                        f"Requested: grow canopy height by ~35% via `trunk_h = {target_h:.2f}`.\n"
                        f"Telemetry check: height moved {h_start} -> {h_turn1} (+35.0%), "
                        "0 warnings, balanced 3D crown across all four contact-sheet views.\n"
                        "All targets satisfied -> accept."
                    )
                    turn2_text = format_thinking_response(think_body, "<ACCEPT/>")
                else:
                    turn2_text = (
                        f"The contact sheet and deltas confirm height increased ~35% "
                        f"({h_start} -> {h_turn1}) "
                        "with clean 3D crown spread and zero warnings.\n<ACCEPT/>"
                    )
            else:
                turn2_text = (
                    f"Turn 1 only increased height by ~5%; raising `trunk_h` to {target_h:.2f} "
                    f"and `angle` to {base_ang + 6.0:.1f} reaches the requested +35% target.\n\n"
                    f"```rp\n{good_rp.rstrip()}\n```"
                )
                if enable_thinking:
                    h_start = starter_stats["geometry"]["height"]
                    h_turn1 = turn1_stats["geometry"]["height"]
                    think_body = (
                        f"Requested: grow canopy height by ~35% via `trunk_h = {target_h:.2f}`.\n"
                        f"Telemetry check: height only moved {h_start} -> {h_turn1} (+5.0%), "
                        "far short of +35%. Do NOT accept.\n"
                        f"Fix: raise `trunk_h` from {base_h * 1.05:.2f} to {target_h:.2f} and "
                        f"`angle` to {base_ang + 6.0:.1f} while preserving `base_w = {base_w:.3f}`."
                    )
                    turn2_text = format_thinking_response(think_body, turn2_text)
            messages.append(
                {
                    "role": "assistant",
                    "train": True,
                    "parts": [{"type": "text", "text": turn2_text}],
                }
            )
            mut_ops = ["ParamLetSingle", "CritiqueAccept" if is_accept else "CritiqueRefine"]

        total_text_toks = sum(
            estimate_tokens(part["text"])
            for m in messages
            for part in m["parts"]
            if part["type"] == "text"
        )
        asst_trained_toks = sum(
            estimate_tokens(part["text"])
            for m in messages
            if m["role"] == "assistant" and m["train"]
            for part in m["parts"]
            if part["type"] == "text"
        )
        record = {
            "id": rid,
            "schema_version": 1,
            "task_kind": kind,
            "prompt_pack_version": "v2",
            "prompt_pack_sha256": pack.sha256,
            "messages": messages,
            "provenance": {
                "origin": "synth_corpus",
                "source_family_ids": [f"smoke_archetype_{i % 8:02d}"],
                "mutation_ops": mut_ops,
                "seed": seed + i,
            },
            "estimated_tokens": {
                "total": total_text_toks + vision_count * 1000,
                "vision": vision_count * 1000,
                "assistant_trained": asst_trained_toks,
            },
        }
        lines.append(json.dumps(record, ensure_ascii=False))

    jsonl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (output_dir / "build_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "thinking_mode": bool(enable_thinking),
                "count": count,
                "seed": seed,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return jsonl_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoke_test_local.py",
        description="Stage 0 local RTX 4070 (8 GB) Qwen3.5-0.8B multimodal smoke test (BP.5 §6.1).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_SMOKE_MODEL,
        help=f"Smoke-test model ID (default: {DEFAULT_SMOKE_MODEL}).",
    )
    parser.add_argument(
        "--dataset-dir",
        default=None,
        help="Optional existing §5.3 dataset directory containing train.jsonl + images/.",
    )
    parser.add_argument(
        "--work-dir",
        default="ml/runs/stage0_smoke",
        help="Working directory for synthetic data, adapter, and merged bf16 output.",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=DEFAULT_SMOKE_COUNT,
        help=(
            "Number of synthetic records when --dataset-dir is omitted "
            f"(default: {DEFAULT_SMOKE_COUNT})."
        ),
    )
    parser.add_argument(
        "--image-size",
        type=int,
        default=DEFAULT_SMOKE_IMAGE_SIZE,
        help=f"Synthetic contact-sheet square size in px (default: {DEFAULT_SMOKE_IMAGE_SIZE}).",
    )
    parser.add_argument(
        "--max-seq-length",
        type=int,
        default=DEFAULT_SMOKE_MAX_SEQ_LENGTH,
        help=f"Zero-truncation max sequence length (default: {DEFAULT_SMOKE_MAX_SEQ_LENGTH}).",
    )
    parser.add_argument(
        "--steps",
        type=int,
        default=DEFAULT_SMOKE_STEPS,
        help=f"Optimizer steps for Check 3 loss-reduction test (default: {DEFAULT_SMOKE_STEPS}).",
    )
    parser.add_argument("--lr", type=float, default=2e-4, help="Learning rate (default: 2e-4).")
    parser.add_argument("--lora-r", type=int, default=16, help="Smoke LoRA rank (default: 16).")
    parser.add_argument(
        "--lora-alpha", type=int, default=32, help="Smoke LoRA alpha (default: 32)."
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42).")
    parser.add_argument(
        "--dry-run-schema-only",
        action="store_true",
        help="Run offline CPU/CI validation (schema, loss masking, zero truncation) without GPU.",
    )
    parser.add_argument(
        "--live-server-url",
        default=None,
        help=(
            "Optional running llama-server OpenAI URL (e.g. http://localhost:8080/v1) "
            "for 1 live `rp-ai edit` check."
        ),
    )
    parser.add_argument(
        "--enable-thinking",
        action="store_true",
        help=(
            "Run BP.6 §5.1 Stage 0 smoke test in bounded-thinking mode "
            "(enable_thinking=True with paired-sentinel loss masking)."
        ),
    )
    return parser


def audit_reloaded_lora_model(model: Any) -> list[str]:
    """Assert ZERO `lora_` weights or trainable vision/projector params exist on reloaded model."""
    _ensure_import_paths()
    from training.sft_train import audit_language_only_lora, is_vision_or_projector_param

    audit = audit_language_only_lora(model, strict=False)
    offending: list[str] = list(audit.offending_params)
    for name, _param in model.named_parameters():
        if "lora_" in name and is_vision_or_projector_param(name) and name not in offending:
            offending.append(name)
    if offending:
        preview = ", ".join(offending[:10])
        more = f" (+{len(offending) - 10} more)" if len(offending) > 10 else ""
        raise RuntimeError(
            f"reloaded LoRA adapter contains vision/projector parameter(s): {preview}{more}"
        )
    return offending


def check_smoke_loss_convergence(
    step_losses: Sequence[float],
    *,
    max_ratio: float = 0.7,
) -> tuple[float, float]:
    """Compare smoothed early vs late loss windows (`loss_end < max_ratio * loss_start`).

    Using a small window (`k = min(5, max(1, len // 4))`) suppresses single-mini-batch task-mix
    variance on heterogeneous 5-slice datasets while still requiring a >=30% overall drop.
    """
    if not step_losses:
        raise RuntimeError("smoke training produced 0 logged loss values")
    if any(not math.isfinite(x) for x in step_losses):
        raise RuntimeError(f"smoke training hit NaN/Inf loss: {list(step_losses)}")
    k = min(5, max(1, len(step_losses) // 4))
    loss_start = sum(step_losses[:k]) / float(k)
    loss_end = sum(step_losses[-k:]) / float(k)
    if not (loss_end < max_ratio * loss_start):
        raise RuntimeError(
            f"smoke training loss did not drop below {max_ratio} * loss_start: "
            f"loss_start={loss_start:.4f} (first {k}), loss_end={loss_end:.4f} (last {k}), "
            f"threshold={max_ratio * loss_start:.4f}"
        )
    return loss_start, loss_end


def run_smoke_test(args: argparse.Namespace) -> dict[str, Any]:
    """Execute Stage 0 local smoke test (or `--dry-run-schema-only` offline verification)."""
    _ensure_import_paths()

    from training.dataset import (
        IGNORE_INDEX,
        PerMessageTrainCollator,
        _detect_think_open_prefill,
        build_sft_labels,
        build_trl_sft_dataset,
        load_sft_jsonl,
        verify_loss_masking,
        verify_zero_truncation,
    )
    from training.sft_train import (
        apply_language_only_lora,
        build_gguf_commands,
        prepare_trainer_config_kwargs,
    )

    work_dir = Path(args.work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    enable_thinking = bool(getattr(args, "enable_thinking", False))

    if args.dataset_dir is not None:
        dataset_dir = Path(args.dataset_dir).resolve()
        train_jsonl = dataset_dir / "train.jsonl"
    else:
        dataset_dir = work_dir / "dataset"
        train_jsonl = synthesize_smoke_dataset(
            dataset_dir,
            count=args.count,
            image_size=args.image_size,
            seed=args.seed,
            enable_thinking=enable_thinking,
        )

    records = load_sft_jsonl(
        train_jsonl,
        verify_prompt_pack=True,
        max_records=args.count,
    )
    kinds_present = sorted({r.task_kind for r in records})
    if len(kinds_present) < 5:
        raise RuntimeError(
            f"smoke dataset must cover all 5 task_kinds, found only {kinds_present}"
        )

    if args.dry_run_schema_only:
        mock_proc = DeterministicMockProcessor(
            image_tokens_per_image=32,
            think_mode=("qwen35" if enable_thinking else "gen_only"),
        )
        mask_reports = verify_loss_masking(
            records, mock_proc, dataset_dir=dataset_dir, enable_thinking=enable_thinking
        )
        len_audit = verify_zero_truncation(
            records,
            mock_proc,
            dataset_dir=dataset_dir,
            max_seq_length=args.max_seq_length,
            enable_thinking=enable_thinking,
        )
        collator = PerMessageTrainCollator(
            processor=mock_proc,
            dataset_dir=dataset_dir,
            max_seq_length=args.max_seq_length,
            enable_thinking=enable_thinking,
            return_tensors="list",
        )
        sample_batch = collator(records[:4])
        report = {
            "mode": "dry_run_schema_only",
            "enable_thinking": enable_thinking,
            "records": len(records),
            "task_kinds": kinds_present,
            "check1_loss_masking": {
                "passed": True,
                "total_unmasked_tokens": sum(r.unmasked_tokens for r in mask_reports),
                "total_masked_tokens": sum(r.masked_tokens for r in mask_reports),
                "total_masked_vision_tokens": sum(r.vision_token_count for r in mask_reports),
                "masked_assistant_turns": sum(
                    len(r.masked_assistant_turn_indices) for r in mask_reports
                ),
            },
            "check2_zero_truncation": {
                "passed": True,
                "max_tokens": len_audit.max_tokens,
                "max_allowed": len_audit.max_allowed,
            },
            "sample_batch_shape": [
                len(sample_batch["input_ids"]),
                len(sample_batch["input_ids"][0]),
            ],
        }
        print(json.dumps(report, indent=2), flush=True)
        return report

    # --- GPU Stage 0 Smoke Test (RTX 4070 8 GB, Qwen3.5-0.8B) ---
    from unsloth import FastVisionModel  # type: ignore[import-not-found]

    print(f"[smoke] Loading {args.model} (bf16, load_in_4bit=False)...", flush=True)
    import torch  # type: ignore[import-not-found]
    from transformers import TrainerCallback  # type: ignore[import-not-found]
    from trl import SFTConfig, SFTTrainer  # type: ignore[import-not-found]

    if not torch.cuda.is_available():
        raise RuntimeError(
            "CUDA GPU not available; pass --dry-run-schema-only for CPU/CI verification"
        )

    model, processor = FastVisionModel.from_pretrained(
        model_name=args.model,
        max_seq_length=args.max_seq_length,
        load_in_4bit=False,
        use_gradient_checkpointing="unsloth",
    )

    # Check 1: Per-message loss masking across all smoke examples
    print(
        f"[smoke] Check 1/4: Verifying per-message loss masking on {len(records)} records "
        f"(enable_thinking={enable_thinking})...",
        flush=True,
    )
    mask_reports = verify_loss_masking(
        records, processor, dataset_dir=dataset_dir, enable_thinking=enable_thinking
    )
    think_open_prefill = _detect_think_open_prefill(processor) if enable_thinking else ""
    if enable_thinking:
        # Verify Gate 1 BP.6 §5.1 directly on the real tokenizer: `<think>\n` prefill masked
        # to `-100`, while `{think}\n</think>\n\n{answer}<|im_end|>` has active loss.
        sample_enc = build_sft_labels(
            records[0], processor, dataset_dir=dataset_dir, enable_thinking=True
        )
        unmasked_ids = [
            tid
            for tid, lbl in zip(sample_enc.input_ids, sample_enc.labels, strict=True)
            if lbl != IGNORE_INDEX
        ]
        tok_obj = getattr(processor, "tokenizer", processor)
        decoded_unmasked = tok_obj.decode(unmasked_ids, skip_special_tokens=False)
        if "</think>" not in decoded_unmasked:
            raise RuntimeError(
                "Stage 0 Gate 1 failed: decoded unmasked thinking span does not contain </think>"
            )
        if think_open_prefill and decoded_unmasked.startswith("<think>"):
            raise RuntimeError(
                "Stage 0 Gate 1 failed: prompt-injected `<think>` prefill was not masked to -100"
            )
        print(
            f"[smoke] Gate 1 thinking prefill audit passed: "
            f"think_open_prefill={think_open_prefill!r}, unmasked_starts={decoded_unmasked[:40]!r}",
            flush=True,
        )

    # Check 2: Zero-truncation gate across all smoke examples
    print(
        f"[smoke] Check 2/4: Verifying zero truncation (max_seq_length={args.max_seq_length}, "
        f"enable_thinking={enable_thinking})...",
        flush=True,
    )
    len_audit = verify_zero_truncation(
        records,
        processor,
        dataset_dir=dataset_dir,
        max_seq_length=args.max_seq_length,
        enable_thinking=enable_thinking,
    )

    # Check 3: 20-step bf16 language-only LoRA training check
    print(
        f"[smoke] Check 3/4: Running {args.steps}-step bf16 language-only LoRA check...",
        flush=True,
    )
    model, lora_audit = apply_language_only_lora(
        FastVisionModel,
        model,
        lora_r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.0,
        seed=args.seed,
    )
    FastVisionModel.for_training(model)

    step_losses: list[float] = []
    nan_grad_params: list[str] = []

    class _SmokeMonitorCallback(TrainerCallback):  # type: ignore[misc]
        def on_pre_optimizer_step(
            self, _args: Any, _state: Any, _control: Any, model: Any = None, **_: Any
        ) -> None:
            if model is None:
                return
            for pname, p in model.named_parameters():
                if p.requires_grad and p.grad is not None and not torch.isfinite(p.grad).all():
                    nan_grad_params.append(pname)

        def on_log(
            self,
            _args: Any,
            _state: Any,
            _control: Any,
            logs: Mapping[str, Any] | None = None,
            **_: Any,
        ) -> None:
            if logs and "loss" in logs:
                step_losses.append(float(logs["loss"]))

    train_dataset, records_by_key = build_trl_sft_dataset(records, split_prefix="smoke")
    collator = PerMessageTrainCollator(
        processor=processor,
        dataset_dir=dataset_dir,
        max_seq_length=args.max_seq_length,
        enable_thinking=enable_thinking,
        return_tensors="pt",
        records_by_key=records_by_key,
    )

    train_out = work_dir / "trainer_out"
    sft_cfg_kwargs: dict[str, Any] = {
        "output_dir": str(train_out),
        "max_steps": args.steps,
        "per_device_train_batch_size": 1,
        "gradient_accumulation_steps": 4,
        "learning_rate": args.lr,
        "warmup_steps": 2,
        "lr_scheduler_type": "cosine",
        "optim": "adamw_8bit",
        "bf16": True,
        "fp16": False,
        "logging_steps": 1,
        "save_strategy": "no",
        "seed": args.seed,
        "data_seed": args.seed,
        "remove_unused_columns": False,
        "packing": False,
        "dataset_text_field": "",
        "dataset_kwargs": {"skip_prepare_dataset": True},
        "report_to": "none",
    }
    sft_args = SFTConfig(
        **prepare_trainer_config_kwargs(
            SFTConfig,
            sft_cfg_kwargs,
            max_seq_length=args.max_seq_length,
        )
    )
    trainer_kwargs: dict[str, Any] = {
        "model": model,
        "args": sft_args,
        "train_dataset": train_dataset,
        "data_collator": collator,
        "callbacks": [_SmokeMonitorCallback()],
    }
    if "processing_class" in inspect.signature(SFTTrainer.__init__).parameters:
        trainer_kwargs["processing_class"] = processor
    else:
        trainer_kwargs["tokenizer"] = processor

    trainer = SFTTrainer(**trainer_kwargs)
    trainer.train()

    if nan_grad_params:
        raise RuntimeError(
            f"smoke training hit NaN/Inf gradients in {len(nan_grad_params)} tensor(s): "
            f"{nan_grad_params[:5]}"
        )
    loss_start, loss_end = check_smoke_loss_convergence(step_losses, max_ratio=0.7)

    # Check 4: Save LoRA adapter -> reload -> merge bf16 -> GGUF commands (+ optional live server)
    print("[smoke] Check 4/4: Adapter save -> reload -> bf16 merge round-trip...", flush=True)
    adapter_dir = work_dir / "lora_adapter"
    merged_dir = work_dir / "merged_bf16"
    model.save_pretrained(str(adapter_dir))
    processor.save_pretrained(str(adapter_dir))

    del trainer, model
    torch.cuda.empty_cache()

    reloaded_model, reloaded_proc = FastVisionModel.from_pretrained(
        model_name=str(adapter_dir),
        max_seq_length=args.max_seq_length,
        load_in_4bit=False,
    )
    audit_reloaded_lora_model(reloaded_model)
    merged_dir.mkdir(parents=True, exist_ok=True)
    reloaded_model.save_pretrained_merged(
        str(merged_dir), reloaded_proc, save_method="merged_16bit"
    )

    gguf_cmds = build_gguf_commands(
        merge_bf16_dir=merged_dir,
        run_name="Qwen3.5-0.8B-smoke",
        base_mmproj="mmproj-Qwen3.5-0.8B-BF16.gguf",
        model_name=args.model,
        enable_thinking=enable_thinking,
    )
    print(
        "[smoke] GGUF conversion & local llama-server commands (paired with base mmproj):",
        flush=True,
    )
    for cmd in gguf_cmds:
        print(f"  {cmd}", flush=True)

    live_check_exit: int | None = None
    if args.live_server_url:
        starter_rp_path = work_dir / "smoke_starter.rp"
        starter_rp_path.write_text(
            _sample_rp(trunk_h=1.5, branch_ang=26.0, width=0.09), encoding="utf-8"
        )
        repo_root = Path(__file__).resolve().parents[2]
        live_cmd = [
            "uv",
            "run",
            "--project",
            "ml",
            "rp-ai",
            "edit",
            str(starter_rp_path),
            "Increase trunk_h by 25% while preserving base_w.",
            "--model",
            f"llamacpp:qwen3.5-0.8b-smoke@{args.live_server_url}",
            "--json",
        ]
        if enable_thinking:
            live_cmd.extend(["--thinking-level", "low"])
        print(f"[smoke] Running live server check: {' '.join(live_cmd)}", flush=True)
        proc = subprocess.run(live_cmd, cwd=str(repo_root), check=False)
        live_check_exit = proc.returncode
        if proc.returncode != 0:
            raise RuntimeError(f"live `rp-ai edit` smoke check failed with exit {proc.returncode}")

    peak_vram_mb = round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1)
    report = {
        "mode": "gpu_smoke",
        "model": args.model,
        "enable_thinking": enable_thinking,
        "think_open_prefill": think_open_prefill,
        "records": len(records),
        "task_kinds": kinds_present,
        "check1_loss_masking_passed": True,
        "check1_unmasked_tokens": sum(r.unmasked_tokens for r in mask_reports),
        "check2_zero_truncation_passed": True,
        "check2_max_tokens": len_audit.max_tokens,
        "check3_lora_audit": lora_audit.to_dict(),
        "check3_loss_start": round(loss_start, 5),
        "check3_loss_end": round(loss_end, 5),
        "check3_peak_vram_mb": peak_vram_mb,
        "check4_adapter_dir": str(adapter_dir),
        "check4_merged_bf16_dir": str(merged_dir),
        "check4_gguf_commands": gguf_cmds,
        "check4_live_server_exit": live_check_exit,
    }
    (work_dir / "smoke_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, indent=2), flush=True)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    run_smoke_test(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
