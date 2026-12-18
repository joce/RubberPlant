"""Offline tests for Prompt Pack v1 & v2, token budgets, and comment stripper."""

from __future__ import annotations

from pathlib import Path

import pytest

from rubberplant_ai.agent.prompts import (
    DEFAULT_PROMPT_PACK_VERSION,
    EXEMPLAR_SPECS,
    EXEMPLAR_SPECS_V2,
    MAX_PROMPT_PACK_TOKENS,
    build_critique_user_prompt,
    build_edit_user_prompt,
    build_generate_user_prompt,
    build_repair_user_prompt,
    compute_prompt_pack_hash,
    estimate_tokens,
    load_prompt_pack,
    strip_rp_comments,
)
from rubberplant_ai.bridge import find_repo_root


def test_prompt_pack_v1_preserves_frozen_historical_hash_and_budget() -> None:
    repo_root = find_repo_root()
    pack = load_prompt_pack(repo_root, version="v1")

    expected_files = (
        "fig2-6a.rp",
        "fig2-8a.rp",
        "stochastic.rp",
        "fig3-5-capsella.rp",
        "fig4-4-sunflower.rp",
        "organ-berry-cluster.rp",
        "query-crown-tree.rp",
        "query-weeping-tree.rp",
    )
    assert pack.version == "v1"
    assert tuple(e.filename for e in pack.exemplars) == expected_files
    assert tuple(name for name, _ in EXEMPLAR_SPECS) == expected_files
    assert len(pack.exemplars) == 8

    # Verify strict sourcing from examples/ and zero corpus/ leakage
    assert "corpus/" not in pack.system_prompt
    for ex in pack.exemplars:
        assert ex.origin == "examples"
        assert (repo_root / "examples" / ex.filename).is_file()
        assert "(*" not in ex.source
        assert "*)" not in ex.source
        assert ex.source.strip()

    sunflower = next(e for e in pack.exemplars if e.filename == "fig4-4-sunflower.rp")
    assert '"surfaces/floret.s"' in sunflower.source
    assert '"surfaces/petal.s"' in sunflower.source

    assert pack.digest_tokens <= 2100
    assert pack.exemplars_tokens <= 2200
    assert pack.total_tokens <= MAX_PROMPT_PACK_TOKENS
    assert estimate_tokens(pack.system_prompt) == pack.total_tokens

    # Historical v1 baseline SHA-256 continuity
    assert pack.sha256 == "e25ad2e8cae5ca852a9a1c002969b7b54f17b4570e965cc833b3b761dbabfd00"
    assert compute_prompt_pack_hash(pack.system_prompt.replace("\n", "\r\n")) == pack.sha256


def test_prompt_pack_v2_default_budget_idioms_and_zero_corpus_leakage() -> None:
    repo_root = find_repo_root()
    assert DEFAULT_PROMPT_PACK_VERSION == "v2"
    pack = load_prompt_pack(repo_root)

    assert pack.version == "v2"
    assert len(pack.exemplars) == 8
    assert tuple((e.origin, e.filename) for e in pack.exemplars) == tuple(
        (origin, fname) for origin, fname, _ in EXEMPLAR_SPECS_V2
    )
    assert sum(1 for e in pack.exemplars if e.origin == "examples") == 6
    assert sum(1 for e in pack.exemplars if e.origin == "idioms") == 2

    assert "corpus/" not in pack.system_prompt
    for ex in pack.exemplars:
        assert "(*" not in ex.source
        assert "*)" not in ex.source
        assert ex.source.strip()

    assert pack.total_tokens <= MAX_PROMPT_PACK_TOKENS
    assert estimate_tokens(pack.system_prompt) == pack.total_tokens
    assert pack.sha256 == load_prompt_pack(repo_root, version="v2").sha256
    assert pack.sha256 != load_prompt_pack(repo_root, version="v1").sha256

    with pytest.raises(ValueError, match="unsupported prompt pack version"):
        load_prompt_pack(repo_root, version="v99")  # type: ignore[arg-type]


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_language_digest_covers_all_required_traps(version: str) -> None:
    pack = load_prompt_pack(version=version)  # type: ignore[arg-type]
    d = pack.digest

    required_markers = (
        "(* ... *)",
        "//",
        "#",
        "FF",
        "F F",
        "settings",
        "ignore",
        "consider",
        "axiom",
        "empty",
        "==",
        "&&",
        "||",
        "degrees",
        "clamp",
        "lerp",
        "smoothstep",
        "fn",
        "non-recursive",
        "StartGC",
        "EndGC",
        "ContourCircle",
        "ScaleContour",
        "ContourSides",
        "surfaces/",
        "?P(x, y, z)",
        "?H(hx, hy, hz)",
        "<ACCEPT/>",
    )
    for marker in required_markers:
        assert marker in d, f"Language Digest ({version}) missing required marker: {marker!r}"

    if version == "v2":
        assert "Surgical edits:" in d
        assert "137.508" in d
        assert "Cross-check printed stats" in d


def test_strip_rp_comments_nested_and_string_safe() -> None:
    raw = (
        "\ufeff(* outer (* nested *) still comment *)\r\n"
        'include S = "surfaces/(*not-a-comment*).s"; (* trailing *)\r\n'
        "\r\n\r\n"
        "axiom: F;\r\n"
    )
    cleaned = strip_rp_comments(raw)
    assert cleaned == 'include S = "surfaces/(*not-a-comment*).s";\n\naxiom: F;'


def test_load_prompt_pack_rejects_missing_examples_dir(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_prompt_pack(tmp_path)


def test_turn_prompt_builders_enforce_contract() -> None:
    gen = build_generate_user_prompt("Build a weeping birch.")
    assert "Do NOT emit `<ACCEPT/>`" in gen
    assert '"surfaces/<name>.s"' in gen

    edit = build_edit_user_prompt(
        "axiom: F;\n",
        "Make it taller.",
        starter_stats_summary="- Geometry: height=1",
        has_starter_image=True,
    )
    assert "COMPLETE edited `.rp` file" in edit
    assert "Starter morphology stats:" in edit
    assert "2x2 contact sheet" in edit

    rep = build_repair_user_prompt(
        attempt_source="axiom: F\n",
        status="compile_error",
        diagnostics=["<inline>(1,9): error RP0002: missing ';'"],
        is_final_repair=True,
    )
    assert "Final Repair required" in rep
    assert "FORBIDDEN" in rep
    assert "RP0002" in rep

    crit = build_critique_user_prompt(
        instruction="Make a tree.",
        current_source="axiom: F;\n",
        stats_summary="- Unexercised productions in this run (count == 0): 0",
        has_image=False,
        is_first_visual_critique=True,
    )
    assert "First Visual Critique" in crit
    assert "Vision is unavailable" in crit
    assert "unexercised productions" in crit
    assert "informational" in crit
    assert "?P" in crit
    assert "conditional behavior" in crit
    assert "absence of dead rules" not in crit
    assert "<ACCEPT/>" in crit
