"""Bounded 3-call agentic `.rp` editor and generator loop (BP.4 §4.3)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ..bridge import DEFAULT_BUDGET, ExecutionBudget, find_repo_root
from ..clients import ImagePart, Message, ModelClient, TextPart, Usage
from .extractor import ExtractionResult, TurnKind, extract_response
from .prompts import (
    PromptPack,
    build_critique_user_prompt,
    build_edit_user_prompt,
    build_generate_user_prompt,
    build_repair_user_prompt,
    load_prompt_pack,
)
from .stats_summary import format_stats_summary
from .trace import (
    AgentResult,
    FinalStatus,
    TurnRecord,
    append_trajectory_jsonl,
    save_png_artifact,
    serialize_messages,
)
from .verify import VerificationBackend, VerificationResult


@dataclass(frozen=True, slots=True)
class AgentConfig:
    """Configuration for `AgentRunner` execution and budgets."""

    temperature: float = 0.2
    max_tokens: int = 4096
    seed: int = 0
    model_seed: int | None = None
    thinking_level: str | None = None
    budget: ExecutionBudget = DEFAULT_BUDGET
    contact_sheet_size: int = 768
    attach_starter_image: bool = True

    def __post_init__(self) -> None:
        if self.contact_sheet_size < 128 or self.contact_sheet_size % 2 != 0:
            raise ValueError(
                f"contact_sheet_size must be an even integer >= 128, got {self.contact_sheet_size}"
            )
        if self.max_tokens < 1:
            raise ValueError(f"max_tokens must be >= 1, got {self.max_tokens}")


def _sum_usage(turns: list[TurnRecord]) -> Usage:
    return Usage(
        input_tokens=sum(t.usage.input_tokens for t in turns),
        output_tokens=sum(t.usage.output_tokens for t in turns),
        cached_tokens=sum(t.usage.cached_tokens for t in turns),
    )


class AgentRunner:
    """Executes the bounded 3-turn Draft -> Repair/Critique -> Final Repair/Critique loop."""

    def __init__(
        self,
        client: ModelClient,
        verifier: VerificationBackend,
        *,
        prompt_pack: PromptPack | None = None,
        config: AgentConfig | None = None,
        repo_root: Path | None = None,
    ) -> None:
        self._client = client
        self._verifier = verifier
        self._repo_root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
        self._pack = (
            load_prompt_pack(self._repo_root) if prompt_pack is None else prompt_pack
        )
        self._config = AgentConfig() if config is None else config

    @property
    def prompt_pack(self) -> PromptPack:
        return self._pack

    @property
    def config(self) -> AgentConfig:
        return self._config

    def run_generate(
        self,
        instruction: str,
        *,
        task_id: str = "generate",
        base_dir: Path | None = None,
        artifacts_dir: Path | None = None,
        trace_jsonl: Path | None = None,
    ) -> AgentResult:
        """Generate a new `.rp` L-system from scratch in at most 3 LLM calls."""
        eff_base_dir = (self._repo_root / "examples") if base_dir is None else base_dir
        run_id = uuid.uuid4().hex[:12]
        turn1_msg = Message.text("user", build_generate_user_prompt(instruction))
        return self._run_loop(
            task_id=task_id,
            run_id=run_id,
            mode="generate",
            instruction=instruction,
            starter_source=None,
            starter_stats=None,
            base_dir=eff_base_dir,
            turn1_message=turn1_msg,
            turn1_image_paths=[],
            artifacts_dir=artifacts_dir,
            trace_jsonl=trace_jsonl,
        )

    def run_edit(
        self,
        starter_source: str,
        instruction: str,
        *,
        task_id: str = "edit",
        base_dir: Path | None = None,
        artifacts_dir: Path | None = None,
        trace_jsonl: Path | None = None,
        reference_images: Sequence[ImagePart] = (),
    ) -> AgentResult:
        """Edit an existing `.rp` L-system in at most 3 LLM calls."""
        run_id = uuid.uuid4().hex[:12]
        starter_verif = self._verifier.verify(
            starter_source,
            base_dir=base_dir,
            seed=self._config.seed,
            budget=self._config.budget,
            contact_sheet_size=self._config.contact_sheet_size,
        )
        starter_stats = starter_verif.stats if starter_verif.ok else None
        starter_stats_summary = (
            format_stats_summary(starter_verif.stats) if starter_verif.stats is not None else None
        )
        starter_diag = (
            "\n".join(starter_verif.diagnostics)
            if not starter_verif.ok and starter_verif.diagnostics
            else None
        )

        attach_img = (
            self._client.profile.supports_vision
            and self._config.attach_starter_image
            and starter_verif.ok
            and starter_verif.contact_sheet_png is not None
        )
        starter_png_path: str | None = None
        if attach_img and artifacts_dir is not None and starter_verif.contact_sheet_png is not None:
            saved = save_png_artifact(
                artifacts_dir,
                task_id,
                "starter.png",
                starter_verif.contact_sheet_png,
                run_id=run_id,
            )
            starter_png_path = str(saved)

        turn1_prompt = build_edit_user_prompt(
            starter_source,
            instruction,
            starter_stats_summary=starter_stats_summary,
            starter_diagnostics=starter_diag,
            has_starter_image=attach_img,
        )
        parts: list[TextPart | ImagePart] = [TextPart(turn1_prompt)]
        turn1_image_paths: list[str | None] = []
        if attach_img and starter_verif.contact_sheet_png is not None:
            parts.append(ImagePart(starter_verif.contact_sheet_png, "image/png"))
            turn1_image_paths.append(starter_png_path)
        if self._client.profile.supports_vision and reference_images:
            for idx, ref_img in enumerate(reference_images):
                ref_path: str | None = None
                if artifacts_dir is not None:
                    saved_ref = save_png_artifact(
                        artifacts_dir,
                        task_id,
                        f"reference_{idx}.png",
                        ref_img.data,
                        run_id=run_id,
                    )
                    ref_path = str(saved_ref)
                parts.append(ref_img)
                turn1_image_paths.append(ref_path)

        return self._run_loop(
            task_id=task_id,
            run_id=run_id,
            mode="edit",
            instruction=instruction,
            starter_source=starter_source,
            starter_stats=starter_stats,
            base_dir=base_dir,
            turn1_message=Message(role="user", parts=parts),
            turn1_image_paths=turn1_image_paths,
            artifacts_dir=artifacts_dir,
            trace_jsonl=trace_jsonl,
        )

    def _invoke_turn(
        self,
        *,
        turn_num: int,
        turn_kind: TurnKind,
        history: list[Message],
        user_msg: Message,
        user_image_paths: list[str | None],
        all_image_paths: list[str | None],
        base_dir: Path | None,
        task_id: str,
        run_id: str,
        artifacts_dir: Path | None,
    ) -> tuple[TurnRecord, ExtractionResult, VerificationResult | None]:
        history.append(user_msg)
        all_image_paths.extend(user_image_paths)

        completion = self._client.complete(
            list(history),
            temperature=self._config.temperature,
            max_tokens=self._config.max_tokens,
            seed=self._config.model_seed,
            thinking_level=self._config.thinking_level,
        )
        history.append(Message.text("assistant", completion.text))

        extract = extract_response(completion.text, turn_kind=turn_kind)
        verif: VerificationResult | None = None
        png_path: str | None = None

        if extract.kind == "code":
            assert extract.source is not None
            verif = self._verifier.verify(
                extract.source,
                base_dir=base_dir,
                seed=self._config.seed,
                budget=self._config.budget,
                contact_sheet_size=self._config.contact_sheet_size,
            )
            if artifacts_dir is not None and verif.contact_sheet_png is not None:
                saved = save_png_artifact(
                    artifacts_dir,
                    task_id,
                    f"turn{turn_num}.png",
                    verif.contact_sheet_png,
                    run_id=run_id,
                )
                png_path = str(saved)

        record = TurnRecord(
            turn=turn_num,
            kind=turn_kind,
            messages=serialize_messages(history, image_paths=all_image_paths),
            raw_output=completion.text,
            thinking=completion.thinking,
            extract_kind=extract.kind,
            extracted_rp=extract.source,
            extract_error=extract.error,
            verification_status=verif.status if verif is not None else None,
            warnings=list(verif.warnings) if verif is not None else [],
            diagnostics=list(verif.diagnostics) if verif is not None else [],
            stats=verif.stats if verif is not None else None,
            png_path=png_path,
            foreground_pixels=verif.foreground_pixels if verif is not None else None,
            usage=completion.usage,
            latency_ms=completion.latency_ms,
            check_ok=verif.check_ok if verif is not None else False,
            stats_ok=verif.stats_ok if verif is not None else False,
            render_ok=verif.render_ok if verif is not None else False,
        )
        return record, extract, verif

    def _build_critique_message(
        self,
        *,
        instruction: str,
        current_source: str,
        verif: VerificationResult,
        starter_stats: dict[str, Any] | None,
        png_path: str | None,
        is_first_visual_critique: bool,
    ) -> tuple[Message, list[str | None]]:
        assert verif.stats is not None
        summary = format_stats_summary(verif.stats, starter_stats=starter_stats)
        attach_img = (
            self._client.profile.supports_vision and verif.contact_sheet_png is not None
        )
        text = build_critique_user_prompt(
            instruction=instruction,
            current_source=current_source,
            stats_summary=summary,
            has_image=attach_img,
            is_first_visual_critique=is_first_visual_critique,
        )
        parts: list[TextPart | ImagePart] = [TextPart(text)]
        img_paths: list[str | None] = []
        if attach_img and verif.contact_sheet_png is not None:
            parts.append(ImagePart(verif.contact_sheet_png, "image/png"))
            img_paths.append(png_path)
        return Message(role="user", parts=parts), img_paths

    def _run_loop(
        self,
        *,
        task_id: str,
        run_id: str,
        mode: Literal["edit", "generate"],
        instruction: str,
        starter_source: str | None,
        starter_stats: dict[str, Any] | None,
        base_dir: Path | None,
        turn1_message: Message,
        turn1_image_paths: list[str | None],
        artifacts_dir: Path | None,
        trace_jsonl: Path | None,
    ) -> AgentResult:
        history: list[Message] = [Message.text("system", self._pack.system_prompt)]
        all_image_paths: list[str | None] = []
        turns: list[TurnRecord] = []

        best_valid_rp: str | None = None
        best_valid_turn: int | None = None
        best_valid_stats: dict[str, Any] | None = None

        final_rp: str | None = None
        final_stats: dict[str, Any] | None = None
        final_status: FinalStatus = "failed"
        final_ok = False

        # --- Turn 1 (Draft) ---
        rec1, ext1, ver1 = self._invoke_turn(
            turn_num=1,
            turn_kind="draft",
            history=history,
            user_msg=turn1_message,
            user_image_paths=turn1_image_paths,
            all_image_paths=all_image_paths,
            base_dir=base_dir,
            task_id=task_id,
            run_id=run_id,
            artifacts_dir=artifacts_dir,
        )
        turns.append(rec1)

        if ext1.kind == "code" and ver1 is not None and ver1.ok:
            assert ext1.source is not None
            best_valid_rp = ext1.source
            best_valid_turn = 1
            best_valid_stats = ver1.stats

            # --- Turn 2 (Critique) ---
            crit_msg2, crit_imgs2 = self._build_critique_message(
                instruction=instruction,
                current_source=ext1.source,
                verif=ver1,
                starter_stats=starter_stats,
                png_path=rec1.png_path,
                is_first_visual_critique=False,
            )
            rec2, ext2, ver2 = self._invoke_turn(
                turn_num=2,
                turn_kind="critique",
                history=history,
                user_msg=crit_msg2,
                user_image_paths=crit_imgs2,
                all_image_paths=all_image_paths,
                base_dir=base_dir,
                task_id=task_id,
                run_id=run_id,
                artifacts_dir=artifacts_dir,
            )
            turns.append(rec2)

            if ext2.kind == "accept":
                final_rp = ext1.source
                final_stats = ver1.stats
                final_status = "accepted"
                final_ok = True
            elif ext2.kind == "code" and ver2 is not None and ver2.ok:
                assert ext2.source is not None
                best_valid_rp = ext2.source
                best_valid_turn = 2
                best_valid_stats = ver2.stats
                final_rp = ext2.source
                final_stats = ver2.stats
                final_status = "refined"
                final_ok = True
            else:
                # --- Turn 3 (Final Repair after Critique regression/extract_error) ---
                repair_msg3 = Message.text(
                    "user",
                    build_repair_user_prompt(
                        attempt_source=ext2.source if ext2.kind == "code" else ext1.source,
                        status="extract_error" if ext2.kind != "code" else ver2.status,  # type: ignore[union-attr]
                        diagnostics=() if ext2.kind != "code" else ver2.diagnostics,  # type: ignore[union-attr]
                        extract_error=ext2.error,
                        is_final_repair=True,
                    ),
                )
                rec3, ext3, ver3 = self._invoke_turn(
                    turn_num=3,
                    turn_kind="final_repair",
                    history=history,
                    user_msg=repair_msg3,
                    user_image_paths=[],
                    all_image_paths=all_image_paths,
                    base_dir=base_dir,
                    task_id=task_id,
                    run_id=run_id,
                    artifacts_dir=artifacts_dir,
                )
                turns.append(rec3)
                if ext3.kind == "code" and ver3 is not None and ver3.ok:
                    assert ext3.source is not None
                    best_valid_rp = ext3.source
                    best_valid_turn = 3
                    best_valid_stats = ver3.stats
                    final_rp = ext3.source
                    final_stats = ver3.stats
                    final_status = "repaired"
                    final_ok = True
                else:
                    final_rp = ext3.source if ext3.kind == "code" else None
                    final_stats = ver3.stats if ver3 is not None else None
                    final_status = "failed"
                    final_ok = False
        else:
            # --- Turn 2 (Repair after Draft failure/extract_error) ---
            repair_msg2 = Message.text(
                "user",
                build_repair_user_prompt(
                    attempt_source=ext1.source if ext1.kind == "code" else None,
                    status="extract_error" if ext1.kind != "code" else ver1.status,  # type: ignore[union-attr]
                    diagnostics=() if ext1.kind != "code" else ver1.diagnostics,  # type: ignore[union-attr]
                    extract_error=ext1.error,
                    is_final_repair=False,
                ),
            )
            rec2, ext2, ver2 = self._invoke_turn(
                turn_num=2,
                turn_kind="repair",
                history=history,
                user_msg=repair_msg2,
                user_image_paths=[],
                all_image_paths=all_image_paths,
                base_dir=base_dir,
                task_id=task_id,
                run_id=run_id,
                artifacts_dir=artifacts_dir,
            )
            turns.append(rec2)

            if ext2.kind == "code" and ver2 is not None and ver2.ok:
                assert ext2.source is not None
                best_valid_rp = ext2.source
                best_valid_turn = 2
                best_valid_stats = ver2.stats

                # --- Turn 3 (First Visual Critique) ---
                crit_msg3, crit_imgs3 = self._build_critique_message(
                    instruction=instruction,
                    current_source=ext2.source,
                    verif=ver2,
                    starter_stats=starter_stats,
                    png_path=rec2.png_path,
                    is_first_visual_critique=True,
                )
                rec3, ext3, ver3 = self._invoke_turn(
                    turn_num=3,
                    turn_kind="critique",
                    history=history,
                    user_msg=crit_msg3,
                    user_image_paths=crit_imgs3,
                    all_image_paths=all_image_paths,
                    base_dir=base_dir,
                    task_id=task_id,
                    run_id=run_id,
                    artifacts_dir=artifacts_dir,
                )
                turns.append(rec3)

                if ext3.kind == "accept":
                    final_rp = ext2.source
                    final_stats = ver2.stats
                    final_status = "accepted"
                    final_ok = True
                elif ext3.kind == "code" and ver3 is not None and ver3.ok:
                    assert ext3.source is not None
                    best_valid_rp = ext3.source
                    best_valid_turn = 3
                    best_valid_stats = ver3.stats
                    final_rp = ext3.source
                    final_stats = ver3.stats
                    final_status = "refined"
                    final_ok = True
                else:
                    # Honest final scoring: broken Turn 3 keeps final_ok=False (best_valid=Turn 2)
                    final_rp = ext3.source if ext3.kind == "code" else None
                    final_stats = ver3.stats if ver3 is not None else None
                    final_status = "failed"
                    final_ok = False
            else:
                # --- Turn 3 (Final Repair after Turn 2 failure) ---
                prev_src = ext2.source if ext2.kind == "code" else ext1.source
                repair_msg3 = Message.text(
                    "user",
                    build_repair_user_prompt(
                        attempt_source=prev_src,
                        status="extract_error" if ext2.kind != "code" else ver2.status,  # type: ignore[union-attr]
                        diagnostics=() if ext2.kind != "code" else ver2.diagnostics,  # type: ignore[union-attr]
                        extract_error=ext2.error,
                        is_final_repair=True,
                    ),
                )
                rec3, ext3, ver3 = self._invoke_turn(
                    turn_num=3,
                    turn_kind="final_repair",
                    history=history,
                    user_msg=repair_msg3,
                    user_image_paths=[],
                    all_image_paths=all_image_paths,
                    base_dir=base_dir,
                    task_id=task_id,
                    run_id=run_id,
                    artifacts_dir=artifacts_dir,
                )
                turns.append(rec3)

                if ext3.kind == "code" and ver3 is not None and ver3.ok:
                    assert ext3.source is not None
                    best_valid_rp = ext3.source
                    best_valid_turn = 3
                    best_valid_stats = ver3.stats
                    final_rp = ext3.source
                    final_stats = ver3.stats
                    final_status = "repaired"
                    final_ok = True
                else:
                    final_rp = ext3.source if ext3.kind == "code" else None
                    final_stats = ver3.stats if ver3 is not None else None
                    final_status = "failed"
                    final_ok = False

        total_usage = _sum_usage(turns)
        total_latency_ms = sum(t.latency_ms for t in turns)
        pricing = self._client.profile.pricing
        estimated_usd = pricing.estimate_usd(total_usage) if pricing is not None else None

        result = AgentResult(
            task_id=task_id,
            mode=mode,
            model=self._client.profile.model,
            provider=self._client.profile.provider,
            supports_vision=self._client.profile.supports_vision,
            instruction=instruction,
            starter_source=starter_source,
            starter_stats=starter_stats,
            turns=turns,
            final_rp=final_rp,
            final_stats=final_stats,
            final_status=final_status,
            final_ok=final_ok,
            best_valid_rp=best_valid_rp,
            best_valid_turn=best_valid_turn,
            best_valid_stats=best_valid_stats,
            total_usage=total_usage,
            total_latency_ms=total_latency_ms,
            estimated_usd=estimated_usd,
            engine_seed=self._config.seed,
            model_seed=self._config.model_seed,
            temperature=self._config.temperature,
            max_tokens=self._config.max_tokens,
            thinking_level=self._config.thinking_level,
            budget=self._config.budget,
            contact_sheet_size=self._config.contact_sheet_size,
            prompt_pack_hash=self._pack.sha256,
        )
        if trace_jsonl is not None:
            append_trajectory_jsonl(trace_jsonl, result)
        return result


__all__ = [
    "AgentConfig",
    "AgentRunner",
]
