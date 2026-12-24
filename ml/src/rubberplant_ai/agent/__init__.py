"""Agentic `.rp` editor and generator loop, prompt pack, extractor, and traces."""

from __future__ import annotations

from .extractor import ExtractionResult, ExtractKind, TurnKind, extract_response
from .loop import (
    DEFAULT_DRAFT_RETRY_TEMPERATURE,
    MAX_DRAFT_CANDIDATES,
    AgentConfig,
    AgentRunner,
)
from .prompts import (
    DEFAULT_PROMPT_PACK_VERSION,
    EXEMPLAR_SPECS,
    EXEMPLAR_SPECS_V2,
    MAX_PROMPT_PACK_TOKENS,
    Exemplar,
    PromptPack,
    PromptPackVersion,
    compute_prompt_pack_hash,
    estimate_tokens,
    load_prompt_pack,
    strip_rp_comments,
)
from .stats_summary import find_dead_rules, find_unexercised_rules, format_stats_summary
from .trace import (
    AgentResult,
    FinalStatus,
    TurnRecord,
    append_trajectory_jsonl,
    sanitize_task_id,
    save_png_artifact,
    serialize_messages,
)
from .verify import (
    BatchVerificationBackend,
    VerificationBackend,
    VerificationResult,
    VerificationStatus,
)

__all__ = [
    "DEFAULT_DRAFT_RETRY_TEMPERATURE",
    "DEFAULT_PROMPT_PACK_VERSION",
    "EXEMPLAR_SPECS",
    "EXEMPLAR_SPECS_V2",
    "MAX_DRAFT_CANDIDATES",
    "MAX_PROMPT_PACK_TOKENS",
    "AgentConfig",
    "AgentResult",
    "AgentRunner",
    "BatchVerificationBackend",
    "Exemplar",
    "ExtractKind",
    "ExtractionResult",
    "FinalStatus",
    "PromptPack",
    "PromptPackVersion",
    "TurnKind",
    "TurnRecord",
    "VerificationBackend",
    "VerificationResult",
    "VerificationStatus",
    "append_trajectory_jsonl",
    "compute_prompt_pack_hash",
    "estimate_tokens",
    "extract_response",
    "find_dead_rules",
    "find_unexercised_rules",
    "format_stats_summary",
    "load_prompt_pack",
    "sanitize_task_id",
    "save_png_artifact",
    "serialize_messages",
    "strip_rp_comments",
]
