"""Offline unit tests for fenced `.rp` and `<ACCEPT/>` output extractor."""

from __future__ import annotations

import pytest

from rubberplant_ai.agent.extractor import extract_response


def test_extractor_strips_bom_and_normalizes_crlf() -> None:
    raw = "\ufeffReasoning first.\r\n```rp\r\n\ufeffaxiom: F;\r\nF -> F F;\r\n```\r\n"
    res = extract_response(raw, turn_kind="draft")
    assert res.kind == "code"
    assert res.error is None
    assert res.source == "axiom: F;\nF -> F F;\n"
    assert "\r" not in res.source
    assert "\ufeff" not in res.source


def test_extractor_prefers_last_rp_or_rubberplant_block() -> None:
    raw = (
        "Here is an earlier thought:\n"
        "```rp\n"
        "axiom: A;\n"
        "```\n"
        "Actually use this corrected version:\n"
        "```RUBBERPLANT\n"
        "axiom: F;\n"
        "```\n"
        "```text\n"
        "notes\n"
        "```\n"
    )
    res = extract_response(raw, turn_kind="repair")
    assert res.kind == "code"
    assert res.source == "axiom: F;\n"


def test_extractor_sole_untagged_fallback_vs_ambiguous_or_wrong_tag() -> None:
    sole = "```\naxiom: F;\n```\n"
    res_sole = extract_response(sole, turn_kind="draft")
    assert res_sole.kind == "code"
    assert res_sole.source == "axiom: F;\n"

    two_untagged = "```\naxiom: A;\n```\n```\naxiom: F;\n```\n"
    res_two = extract_response(two_untagged, turn_kind="draft")
    assert res_two.kind == "extract_error"
    assert "ambiguous" in (res_two.error or "")

    wrong_tag = "```python\nprint('hi')\n```\n"
    res_wrong = extract_response(wrong_tag, turn_kind="draft")
    assert res_wrong.kind == "extract_error"
    assert "python" in (res_wrong.error or "")


def test_extractor_handles_nested_and_inline_backticks_and_tilde_fences() -> None:
    nested = (
        "````rp\n"
        "(* ``` comment example *)\n"
        "axiom: F;\n"
        "````\n"
    )
    res_nested = extract_response(nested, turn_kind="draft")
    assert res_nested.kind == "code"
    assert res_nested.source == "(* ``` comment example *)\naxiom: F;\n"

    inline = "Use ```rp inline``` carefully:\n~~~rp\naxiom: F;\n~~~\n"
    res_tilde = extract_response(inline, turn_kind="draft")
    assert res_tilde.kind == "code"
    assert res_tilde.source == "axiom: F;\n"

    tilde_containing_backticks = "~~~rp\n(* ``` nested *)\naxiom: F;\n~~~\n"
    res_mismatched = extract_response(tilde_containing_backticks, turn_kind="draft")
    assert res_mismatched.kind == "code"
    assert res_mismatched.source == "(* ``` nested *)\naxiom: F;\n"


def test_extractor_rejects_unclosed_and_empty_blocks() -> None:
    unclosed = "```rp\naxiom: F;\n"
    res_unclosed = extract_response(unclosed, turn_kind="draft")
    assert res_unclosed.kind == "extract_error"
    assert "unclosed" in (res_unclosed.error or "")

    empty_block = "```rp\n   \n```\n"
    res_empty = extract_response(empty_block, turn_kind="draft")
    assert res_empty.kind == "extract_error"
    assert "empty" in (res_empty.error or "")

    # Two rp blocks where the last one is empty -> extract_error (never falls back to earlier block)
    two_rp_last_empty = "```rp\naxiom: F;\n```\n```rp\n   \n```\n"
    res_last_empty = extract_response(two_rp_last_empty, turn_kind="draft")
    assert res_last_empty.kind == "extract_error"
    assert "empty" in (res_last_empty.error or "")

    empty_out = "   \r\n  "
    res_blank = extract_response(empty_out, turn_kind="critique")
    assert res_blank.kind == "extract_error"


@pytest.mark.parametrize("turn_kind", ["draft", "repair", "final_repair"])
def test_extractor_rejects_accept_outside_critique(turn_kind: str) -> None:
    res = extract_response("<ACCEPT/>", turn_kind=turn_kind)  # type: ignore[arg-type]
    assert res.kind == "extract_error"
    assert "<ACCEPT/>" in (res.error or "")


def test_extractor_accept_rules_on_critique() -> None:
    # Bare <ACCEPT/>
    assert extract_response("<ACCEPT/>", turn_kind="critique").kind == "accept"
    assert extract_response("  <ACCEPT/> \r\n", turn_kind="critique").kind == "accept"

    # Brief reasoning followed by standalone <ACCEPT/>
    with_reasoning = "Proportions look balanced across all 4 views.\n\n<ACCEPT/>\n"
    assert extract_response(with_reasoning, turn_kind="critique").kind == "accept"

    # Inline mention is NOT accepted
    inline_mention = "Do not <ACCEPT/> yet because crown is narrow."
    assert extract_response(inline_mention, turn_kind="critique").kind == "extract_error"

    # Code block takes precedence over <ACCEPT/> (not treated as accept)
    code_plus_accept = "```rp\naxiom: F;\n```\n<ACCEPT/>\n"
    res_code = extract_response(code_plus_accept, turn_kind="critique")
    assert res_code.kind == "code"
    assert res_code.source == "axiom: F;\n"
