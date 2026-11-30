"""Unit tests for `rubberplant_ai.corpus.let_params`."""

from __future__ import annotations

import pytest

from rubberplant_ai.corpus import (
    RpSyntaxScanError,
    has_forbidden_range_tag,
    has_weight_keyword,
    is_valid_rp_let_ident,
    parse_includes,
    parse_top_level_lets,
    rewrite_let_values,
)


def test_reserved_ident_checks() -> None:
    assert is_valid_rp_let_ident("branch_angle")
    assert is_valid_rp_let_ident("_scale2")
    assert not is_valid_rp_let_ident("_")
    assert not is_valid_rp_let_ident("angle")
    assert not is_valid_rp_let_ident("smoothstep")
    assert not is_valid_rp_let_ident("weight")
    assert not is_valid_rp_let_ident("1bad")


def test_scan_top_level_lets_and_includes() -> None:
    src = (
        "(* Header (* nested *) comment *)\n"
        "settings { derivations = 6; angle = base_angle; }\n"
        "let base_angle = 32.5;\n"
        "let neg_val = -0.75;\n"
        "let u_neg = \u22121.25;\n"
        "let sci_val = .5e-2;\n"
        "let derived = base_angle * 2;\n"
        "fn profile(t) = smoothstep(0, 1, t);\n"
        'include Leaf = "../../examples/surfaces/leaf.s";\n'
        "axiom: A(1);\n"
        "A(k) -> F(k);\n"
    )
    lets = parse_top_level_lets(src)
    assert set(lets) == {"base_angle", "neg_val", "u_neg", "sci_val", "derived"}

    assert lets["base_angle"].is_numeric_literal is True
    assert lets["base_angle"].value == pytest.approx(32.5)
    assert lets["neg_val"].is_numeric_literal is True
    assert lets["neg_val"].value == pytest.approx(-0.75)
    assert lets["u_neg"].is_numeric_literal is True
    assert lets["u_neg"].value == pytest.approx(-1.25)
    assert lets["sci_val"].is_numeric_literal is True
    assert lets["sci_val"].value == pytest.approx(0.005)
    assert lets["derived"].is_numeric_literal is False
    assert lets["derived"].value is None

    with pytest.raises(RpSyntaxScanError, match="duplicate"):
        parse_top_level_lets("let x = 1;\nlet x = 2;\naxiom: F;\n")

    includes = parse_includes(src)
    assert len(includes) == 1
    assert includes[0].name == "Leaf"
    assert includes[0].path == "../../examples/surfaces/leaf.s"


def test_rewrite_let_values_preserves_comments_and_normalizes_zero() -> None:
    src = (
        "(* comment with let x = 99; inside *)\n"
        "let alpha = (* inline *) 10.0;\n"
        "let beta = -2.5;\n"
        "let gamma = 1;\n"
        "let expr_val = alpha + 1;\n"
        "axiom: F(alpha);\n"
    )
    mutated = rewrite_let_values(src, {"alpha": 25.125, "beta": -0.0, "gamma": 123.456})
    assert "(* comment with let x = 99; inside *)" in mutated
    assert "let alpha = (* inline *) 25.125;" in mutated
    assert "let beta = 0;" in mutated
    assert "let gamma = 123.456;" in mutated
    assert "let expr_val = alpha + 1;" in mutated

    # Cannot override non-literal expression or unknown key
    with pytest.raises(KeyError):
        rewrite_let_values(src, {"missing": 1.0})
    with pytest.raises(ValueError, match="not a single numeric literal"):
        rewrite_let_values(src, {"expr_val": 3.0})


def test_weight_and_range_tag_detectors_and_malformed_comments() -> None:
    src_no_weight = '(* weight 2 *) include W = "../../examples/surfaces/leaf.s";\naxiom: F;\n'
    assert not has_weight_keyword(src_no_weight)

    src_with_weight = "axiom: A;\nA : weight 2 -> F weight 1 -> F F;\n"
    assert has_weight_keyword(src_with_weight)

    assert not has_forbidden_range_tag("(* normal comment *)\naxiom: F;\n")
    assert has_forbidden_range_tag("(* @range 0..1 *)\naxiom: F;\n")

    with pytest.raises(RpSyntaxScanError):
        parse_top_level_lets("(* unterminated\nlet x = 1;\n")
