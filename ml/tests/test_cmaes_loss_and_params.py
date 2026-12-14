"""Offline unit tests for binarization, canonical framing, composite loss, and param space."""

from __future__ import annotations

import io
import math
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from rubberplant_ai.bridge import find_repo_root
from rubberplant_ai.cmaes import (
    CANVAS_SIZE,
    DEATH_PENALTY_BASE,
    MIN_FOREGROUND_PIXELS,
    WORLD_SCALE_UNOBSERVABILITY_NOTE,
    BinarizeConfig,
    LossWeights,
    ParamSpace,
    PreparedTarget,
    binarize_image,
    canonicalize_mask,
    circular_azimuth_error_deg,
    compute_loss,
    compute_mask_pair_loss,
    compute_param_recovery,
    death_penalty,
    detect_discrete_params,
    normalize_binary_mask,
    otsu_threshold,
    rp_round,
    wrap_azimuth_deg,
)
from rubberplant_ai.corpus.schema import TunableParamSpec, load_manifest


def _draw_asymmetric_tree_mask(
    size: int = 256, *, shift_x: int = 0, shift_y: int = 0
) -> np.ndarray:
    """Create a deterministic asymmetric tree-like binary mask."""
    mask = np.zeros((size, size), dtype=np.uint8)
    # Trunk
    x0 = max(0, 124 + shift_x)
    x1 = min(size, 132 + shift_x)
    y0 = max(0, 110 + shift_y)
    y1 = min(size, 220 + shift_y)
    mask[y0:y1, x0:x1] = 255
    # Asymmetric crown (wider on right)
    yy, xx = np.ogrid[:size, :size]
    crown = ((xx - (136 + shift_x)) / 48.0) ** 2 + ((yy - (92 + shift_y)) / 36.0) ** 2 <= 1.0
    left_branch = ((xx - (100 + shift_x)) / 24.0) ** 2 + ((yy - (115 + shift_y)) / 14.0) ** 2 <= 1.0
    mask[crown | left_branch] = 255
    return mask


def _draw_tall_conifer_mask(size: int = 256) -> np.ndarray:
    mask = np.zeros((size, size), dtype=np.uint8)
    for y in range(40, 220):
        half_w = max(2, int((y - 40) * 0.25))
        mask[y, 128 - half_w : 128 + half_w] = 255
    return mask


def test_exact_match_loss_is_zero_and_scale_translation_invariant() -> None:
    mask = _draw_asymmetric_tree_mask(256)
    target = PreparedTarget.from_mask(mask)
    bd = compute_loss(target, mask)
    assert not bd.is_penalty
    assert bd.total == 0.0
    assert bd.ms_iou == 0.0
    assert bd.dt == 0.0
    assert bd.prop == 0.0
    assert bd.canonical_iou == 1.0

    # Purely translated mask within bounds produces exact canonical match -> loss == 0.0
    shifted = _draw_asymmetric_tree_mask(256, shift_x=-25, shift_y=15)
    bd_shift = compute_loss(target, shifted)
    assert bd_shift.total == 0.0
    assert bd_shift.canonical_iou == 1.0

    # {0, 255} uint8 and {0.0, 1.0} float32 normalize identically
    norm_u8 = normalize_binary_mask(mask)
    norm_bool = normalize_binary_mask(mask > 0)
    assert np.array_equal(norm_u8, norm_bool)
    assert set(np.unique(norm_u8).tolist()) == {0.0, 1.0}


def test_composite_loss_is_strictly_symmetric() -> None:
    mask_a = _draw_asymmetric_tree_mask(256)
    mask_b = _draw_tall_conifer_mask(256)
    weights = LossWeights(iou=0.50, dt=0.35, prop=0.15)

    ab = compute_mask_pair_loss(mask_a, mask_b, weights=weights)
    ba = compute_mask_pair_loss(mask_b, mask_a, weights=weights)

    assert not ab.is_penalty and not ba.is_penalty
    assert ab.total > 0.0
    assert math.isclose(ab.total, ba.total, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(ab.ms_iou, ba.ms_iou, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(ab.dt, ba.dt, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(ab.prop, ba.prop, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(ab.canonical_iou, ba.canonical_iou, rel_tol=0.0, abs_tol=1e-12)


def test_tiny_blob_guard_rejects_under_16_pixels_before_canonical_crop() -> None:
    target_mask = np.zeros((256, 256), dtype=np.uint8)
    target_mask[64:192, 64:192] = 255
    target = PreparedTarget.from_mask(target_mask)

    # 1x1 stub would otherwise scale up to a full square under bbox crop!
    for fg_count in (0, 1, 9, MIN_FOREGROUND_PIXELS - 1):
        cand = np.zeros((256, 256), dtype=np.uint8)
        for k in range(fg_count):
            cand[100 + (k // 4), 100 + (k % 4)] = 255
        bd = compute_loss(target, cand)
        assert bd.is_penalty
        assert bd.raw_fg_pixels == fg_count
        assert bd.total >= DEATH_PENALTY_BASE
        assert math.isfinite(bd.total)

    # Exactly 16 foreground pixels passes the guard
    cand_16 = np.zeros((256, 256), dtype=np.uint8)
    cand_16[100:104, 100:104] = 255
    bd_16 = compute_loss(target, cand_16)
    assert not bd_16.is_penalty
    assert bd_16.raw_fg_pixels == 16
    assert bd_16.total < DEATH_PENALTY_BASE


def test_death_penalty_is_always_finite_and_excludes_periodic_azimuth() -> None:
    # In-bounds -> exact base 10.0
    p_in = death_penalty([0.0, 0.5, 1.0], reason="budget_RP0206")
    assert p_in.total == DEATH_PENALTY_BASE
    assert p_in.is_penalty

    # Out-of-bounds adds positive violation
    p_oob = death_penalty([-0.25, 1.5, 0.5], reason="oob")
    assert math.isclose(p_oob.total, DEATH_PENALTY_BASE + 0.75, abs_tol=1e-12)

    # Adversarial NaN / Inf / huge values stay strictly finite
    p_adv = death_penalty([float("nan"), float("inf"), float("-inf"), 1e308], reason="adv")
    assert math.isfinite(p_adv.total)
    assert p_adv.total > DEATH_PENALTY_BASE

    # ParamSpace.bound_violation strictly excludes periodic azimuth coordinate
    space = ParamSpace.from_mapping(
        {
            "a": TunableParamSpec(min=1.0, max=2.0, default=1.5, scale="linear", description="a"),
            "b": TunableParamSpec(min=0.1, max=10.0, default=1.0, scale="log", description="b"),
        },
        optimize_azimuth=True,
    )
    assert space.bound_violation([0.2, 0.8, -50.0]) == 0.0
    assert space.bound_violation([0.2, 0.8, 99.5]) == 0.0
    assert math.isclose(space.bound_violation([-0.1, 1.2, 42.0]), 0.3, abs_tol=1e-12)


def test_linear_log_parameter_mapping_clamping_and_periodic_azimuth() -> None:
    space = ParamSpace.from_mapping(
        {
            "lin_p": TunableParamSpec(
                min=10.0, max=50.0, default=10.0, scale="linear", description="linear angle"
            ),
            "log_p": TunableParamSpec(
                min=0.01, max=100.0, default=100.0, scale="log", description="log scale"
            ),
        },
        optimize_azimuth=True,
        fixed_azimuth_deg=90.0,
    )

    # Bounds: [0, 1] for params, [None, None] for azimuth
    assert space.cma_bounds() == [[0.0, 0.0, None], [1.0, 1.0, None]]

    # Initial u clamps defaults (even at min/max boundary) into [0.05, 0.95]
    u0 = space.initial_u()
    assert u0[0] == 0.05
    assert u0[1] == 0.95
    assert math.isclose(u0[2], 0.25, abs_tol=1e-12)

    # Warm-start out-of-range values clamp cleanly into [0.05, 0.95]
    u_ws = space.initial_u({"lin_p": -999.0, "log_p": 1e9}, init_azimuth_deg=450.0)
    assert u_ws[0] == 0.05
    assert u_ws[1] == 0.95
    assert math.isclose(u_ws[2], 0.25, abs_tol=1e-12)

    # Exact endpoints + 1-ULP overshoot clamping
    p_lo, az_lo = space.decode([-1e-12, 0.0, -0.25])
    assert p_lo["lin_p"] == 10.0
    assert p_lo["log_p"] == 0.01
    assert math.isclose(az_lo, 270.0, abs_tol=1e-12)

    p_mid, az_mid = space.decode([0.5, 0.5, 1.25])
    assert math.isclose(p_mid["lin_p"], 30.0, abs_tol=1e-12)
    assert math.isclose(p_mid["log_p"], 1.0, rel_tol=1e-12)
    assert math.isclose(az_mid, 90.0, abs_tol=1e-12)

    p_hi, az_hi = space.decode([1.0 + 1e-12, 1.0 + 1e-12, 2.5])
    assert p_hi["lin_p"] == 50.0
    assert p_hi["log_p"] == 100.0
    assert math.isclose(az_hi, 180.0, abs_tol=1e-12)

    # Periodic wrap & circular angular error
    assert wrap_azimuth_deg(-0.25) == 270.0
    assert wrap_azimuth_deg(1.0) == 0.0
    assert wrap_azimuth_deg(float("nan")) == 0.0
    assert math.isclose(circular_azimuth_error_deg(359.0, 1.0), 2.0, abs_tol=1e-12)
    assert math.isclose(circular_azimuth_error_deg(10.0, 190.0), 180.0, abs_tol=1e-12)


def test_binarize_alpha_otsu_invert_speckles_and_holes(tmp_path: Path) -> None:
    # 1. RGBA alpha silhouette (auto detects alpha channel)
    rgba = np.zeros((64, 64, 4), dtype=np.uint8)
    rgba[16:48, 20:44, :3] = 40  # dark green-ish plant
    rgba[16:48, 20:44, 3] = 255
    mask_alpha = binarize_image(
        rgba, BinarizeConfig(mode="auto", min_speckle_area=0, max_hole_area=0)
    )
    assert int(mask_alpha.sum()) == 32 * 24
    assert bool(mask_alpha[30, 30]) and not bool(mask_alpha[0, 0])

    # 2. mode='alpha' on RGB without alpha raises ValueError
    rgb_no_alpha = np.full((32, 32, 3), 255, dtype=np.uint8)
    with pytest.raises(ValueError, match="alpha channel"):
        binarize_image(rgb_no_alpha, BinarizeConfig(mode="alpha"))

    # 3. Dark plant on white background -> Otsu auto-inverts so plant is True
    dark_on_white = np.full((64, 64), 245, dtype=np.uint8)
    dark_on_white[12:52, 22:42] = 20
    assert 20 <= otsu_threshold(dark_on_white) < 245
    m_dow = binarize_image(
        dark_on_white, BinarizeConfig(mode="auto", min_speckle_area=0, max_hole_area=0)
    )
    assert int(m_dow.sum()) == 40 * 20
    assert bool(m_dow[30, 30]) and not bool(m_dow[0, 0])

    # 4. Bright silhouette on black background -> Otsu keeps bright foreground True
    bright_on_black = np.zeros((64, 64), dtype=np.uint8)
    bright_on_black[10:50, 20:40] = 255
    m_bob = binarize_image(
        bright_on_black, BinarizeConfig(mode="otsu", min_speckle_area=0, max_hole_area=0)
    )
    assert int(m_bob.sum()) == 40 * 20
    assert bool(m_bob[30, 30]) and not bool(m_bob[0, 0])

    # 5. Explicit invert override and fixed threshold mode via PNG file path
    png_path = tmp_path / "plant.png"
    Image.fromarray(bright_on_black, mode="L").save(png_path)
    m_inv = binarize_image(
        png_path,
        BinarizeConfig(
            mode="threshold",
            luminance_threshold=100,
            invert=True,
            min_speckle_area=0,
            max_hole_area=0,
        ),
    )
    assert bool(m_inv[0, 0]) and not bool(m_inv[30, 30])

    # 6. Speckle removal + area-capped pinhole fill preserves large interior branch gaps
    noisy = np.zeros((80, 80), dtype=np.uint8)
    # Main hollow ring (large 20x20 interior canopy gap = 400 px)
    noisy[15:65, 15:65] = 255
    noisy[25:45, 25:45] = 0  # 400 px intentional canopy gap
    noisy[52:54, 52:54] = 0  # 4 px tiny pinhole inside solid stem
    noisy[2:4, 2:4] = 255  # 4 px detached corner speckle

    buf = io.BytesIO()
    Image.fromarray(noisy, mode="L").save(buf, format="PNG")
    cleaned = binarize_image(
        buf.getvalue(),
        BinarizeConfig(
            mode="threshold",
            luminance_threshold=128,
            min_speckle_area=8,
            max_hole_area=16,
        ),
    )
    assert not bool(cleaned[2, 2]), "4px detached speckle should be removed"
    assert bool(cleaned[52, 52]), "4px interior pinhole should be filled"
    assert not bool(cleaned[35, 35]), "400px canopy gap must NOT be flooded"


def test_canonicalize_mask_preserves_aspect_ratio_and_pad() -> None:
    # Wide 100x20 rectangle
    raw = np.zeros((256, 256), dtype=np.uint8)
    raw[10:30, 50:150] = 255
    canon = canonicalize_mask(raw, size=CANVAS_SIZE, pad=1.15)
    ys, xs = np.nonzero(canon > 0.5)
    bw = int(xs.max()) - int(xs.min()) + 1
    bh = int(ys.max()) - int(ys.min()) + 1
    expected_w = int(round(CANVAS_SIZE / 1.15))
    assert abs(bw - expected_w) <= 1
    assert math.isclose(bw / bh, 100.0 / 20.0, rel_tol=0.05)


def test_discrete_count_detection_and_param_recovery_on_real_corpus() -> None:
    # Half-away-from-zero rounding matches RubberPlant.Core.Builtins
    assert rp_round(2.5) == 3
    assert rp_round(3.5) == 4
    assert rp_round(2.49) == 2
    assert rp_round(-2.5) == -3

    repo_root = find_repo_root()
    corpus_dir = repo_root / "corpus"
    manifest = load_manifest(corpus_dir / "manifest.json")
    by_id = {f.family_id: f for f in manifest.families}

    # 1. palm_agave_rosette: round(leaf_n)
    agave = by_id["palm_agave_rosette"]
    agave_src = (corpus_dir / agave.path).read_text(encoding="utf-8")
    agave_disc = detect_discrete_params(agave_src, agave.tunable_params)
    assert "leaf_n" in agave_disc
    assert agave_disc["leaf_n"].kind == "round"
    assert len(agave_disc) == 1

    # 2. palm_banana_clump: round(stem_n)
    banana = by_id["palm_banana_clump"]
    banana_src = (corpus_dir / banana.path).read_text(encoding="utf-8")
    banana_disc = detect_discrete_params(banana_src, banana.tunable_params)
    assert "stem_n" in banana_disc and banana_disc["stem_n"].kind == "round"

    # 3. grass_papyrus_umbel: round(stalk_count), round(ray_count)
    papyrus = by_id["grass_papyrus_umbel"]
    papyrus_src = (corpus_dir / papyrus.path).read_text(encoding="utf-8")
    papyrus_disc = detect_discrete_params(papyrus_src, papyrus.tunable_params)
    assert "stalk_count" in papyrus_disc and papyrus_disc["stalk_count"].kind == "round"
    assert "ray_count" in papyrus_disc and papyrus_disc["ray_count"].kind == "round"

    # 3b. Direct loop_count_lt detection on a grammar using `when k < count`
    loop_src = (
        "let stalk_count = 6;\n"
        "settings { derivations = 10; }\n"
        "axiom: Stem(0);\n"
        "Stem(k) : when k < stalk_count -> F(1) Stem(k + 1) else -> empty;\n"
    )
    loop_disc = detect_discrete_params(
        loop_src, {"stalk_count": papyrus.tunable_params["stalk_count"]}
    )
    assert "stalk_count" in loop_disc and loop_disc["stalk_count"].kind == "loop_count_lt"

    # 4. conifer_drooping_larch: continuous angles like limb_pitch are NOT discrete
    larch = by_id["conifer_drooping_larch"]
    larch_src = (corpus_dir / larch.path).read_text(encoding="utf-8")
    assert detect_discrete_params(larch_src, larch.tunable_params) == {}

    # 5. compute_param_recovery separates discrete counts from continuous params
    space = ParamSpace.from_family(agave, optimize_azimuth=True)
    target_params = {k: spec.default for k, spec in agave.tunable_params.items()}
    fitted_params = dict(target_params)
    target_params["leaf_n"] = 39.6  # rounds to 40
    fitted_params["leaf_n"] = 40.4  # rounds to 40 -> exact discrete integer match!
    fitted_params["rosette_spread"] = target_params["rosette_spread"] + 4.0

    report = compute_param_recovery(
        space,
        agave_src,
        target_params,
        fitted_params,
        target_azimuth_deg=358.0,
        fitted_azimuth_deg=1.5,
    )
    assert len(report.discrete_params) == 1
    assert report.discrete_params[0].name == "leaf_n"
    assert report.discrete_params[0].target_int == 40
    assert report.discrete_params[0].fitted_int == 40
    assert report.discrete_params[0].exact_match is True
    assert report.discrete_exact_rate == 1.0
    assert report.discrete_int_mae == 0.0
    assert all(c.name != "leaf_n" for c in report.continuous_params)
    assert report.continuous_unit_mae is not None and report.continuous_unit_mae > 0.0
    assert report.azimuth_error_deg is not None
    assert math.isclose(report.azimuth_error_deg, 3.5, abs_tol=1e-12)
    assert report.world_scale_note == WORLD_SCALE_UNOBSERVABILITY_NOTE


def test_adversarial_numeric_edge_cases_in_round_azimuth_and_config() -> None:
    from rubberplant_ai.cmaes import CmaesConfig
    from rubberplant_ai.cmaes.pipeline import _target_to_png_bytes

    # Exact IEEE-754 midpoint rounding (no 0.5 addition drift)
    assert rp_round(math.nextafter(0.5, 0.0)) == 0
    assert rp_round(0.5) == 1
    assert rp_round(math.nextafter(-0.5, 0.0)) == 0
    assert rp_round(-0.5) == -1
    big_exact = float((1 << 52) + 1)
    assert rp_round(big_exact) == (1 << 52) + 1

    # Overflow-safe azimuth wrap & circular error
    assert wrap_azimuth_deg(1e306) == 0.0
    assert math.isfinite(circular_azimuth_error_deg(1e308, -1e308))
    with pytest.raises(ValueError):
        circular_azimuth_error_deg(float("nan"), 0.0)

    # CmaesConfig rejects cma_seed=0 (random in pycma), NaN timeouts, and bools
    with pytest.raises(ValueError, match="cma_seed"):
        CmaesConfig(cma_seed=0)
    with pytest.raises(ValueError, match="load_timeout_s"):
        CmaesConfig(load_timeout_s=float("nan"))
    with pytest.raises(ValueError, match="generations"):
        CmaesConfig(generations=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="loss weight"):
        LossWeights(iou=True)  # type: ignore[arg-type]

    # 3D float [0, 1] image preserves luminance instead of truncating to black
    arr_f32 = np.full((16, 16, 3), 0.8, dtype=np.float32)
    png_bytes = _target_to_png_bytes(arr_f32)
    with Image.open(io.BytesIO(png_bytes)) as im:
        rgb = np.asarray(im.convert("RGB"))
    assert int(rgb.mean()) >= 200

    # Death penalty scales above any valid loss for large custom weights, while default stays 10.0
    assert LossWeights().death_penalty_base() == DEATH_PENALTY_BASE
    big_w = LossWeights(iou=50.0, dt=35.0, prop=15.0)
    mask_a = _draw_asymmetric_tree_mask(256)
    mask_b = _draw_tall_conifer_mask(256)
    valid_bd = compute_mask_pair_loss(mask_a, mask_b, weights=big_w)
    tiny = np.zeros((256, 256), dtype=np.uint8)
    tiny[0, 0] = 255
    pen_bd = compute_loss(PreparedTarget.from_mask(mask_a), tiny, weights=big_w)
    assert not valid_bd.is_penalty and pen_bd.is_penalty
    assert valid_bd.total < pen_bd.total
    with pytest.raises(ValueError, match="sum of loss weights"):
        LossWeights(iou=1e7, dt=0.0, prop=0.0)


