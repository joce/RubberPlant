"""Pluggable image binarization and morphological cleanup for plant silhouettes (BP.4 §7.3)."""

from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image
from scipy import ndimage

BinarizeMode = Literal["auto", "alpha", "otsu", "threshold"]
ImageSource = Path | str | bytes | bytearray | Image.Image | np.ndarray
Binarizer = Callable[[ImageSource], np.ndarray]

_EIGHT_CONN = np.ones((3, 3), dtype=np.int8)
_FOUR_CONN = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=np.int8)


@dataclass(frozen=True, slots=True)
class BinarizeConfig:
    """Configuration for binarizing real plant silhouettes or segmented photos."""

    mode: BinarizeMode = "auto"
    alpha_threshold: int = 128
    luminance_threshold: int = 128
    invert: bool | None = None
    min_speckle_area: int = 8
    max_hole_area: int = 16
    morph_open_iters: int = 0
    morph_close_iters: int = 0

    def __post_init__(self) -> None:
        if self.mode not in {"auto", "alpha", "otsu", "threshold"}:
            raise ValueError(f"unsupported binarize mode: {self.mode!r}")
        for name, val in (
            ("alpha_threshold", self.alpha_threshold),
            ("luminance_threshold", self.luminance_threshold),
            ("min_speckle_area", self.min_speckle_area),
            ("max_hole_area", self.max_hole_area),
            ("morph_open_iters", self.morph_open_iters),
            ("morph_close_iters", self.morph_close_iters),
        ):
            if isinstance(val, bool) or not isinstance(val, int):
                raise ValueError(f"{name} must be an int, got {type(val).__name__}")
        if not 0 <= self.alpha_threshold <= 255:
            raise ValueError(f"alpha_threshold must be in 0..255, got {self.alpha_threshold}")
        if not 0 <= self.luminance_threshold <= 255:
            raise ValueError(
                f"luminance_threshold must be in 0..255, got {self.luminance_threshold}"
            )
        if self.min_speckle_area < 0:
            raise ValueError(f"min_speckle_area must be >= 0, got {self.min_speckle_area}")
        if self.morph_open_iters < 0 or self.morph_close_iters < 0:
            raise ValueError("morphological iteration counts must be >= 0")


def otsu_threshold(gray_u8: np.ndarray) -> int:
    """Compute exact 256-bin Otsu variance-maximizing threshold on a uint8 luminance image."""
    arr = np.asarray(gray_u8, dtype=np.uint8)
    if arr.size == 0:
        raise ValueError("cannot compute Otsu threshold on an empty array")
    lo = int(arr.min())
    hi = int(arr.max())
    if lo == hi:
        return lo

    hist = np.bincount(arr.ravel(), minlength=256).astype(np.float64)
    total = float(arr.size)
    bins = np.arange(256, dtype=np.float64)

    w0 = np.cumsum(hist)[:-1]
    w1 = total - w0
    cum_sum = np.cumsum(hist * bins)[:-1]
    total_sum = float((hist * bins).sum())

    valid = (w0 > 0.0) & (w1 > 0.0)
    between = np.full(255, -1.0, dtype=np.float64)
    mu0 = np.divide(cum_sum, w0, out=np.zeros_like(w0), where=valid)
    mu1 = np.divide(total_sum - cum_sum, w1, out=np.zeros_like(w1), where=valid)
    between[valid] = w0[valid] * w1[valid] * (mu0[valid] - mu1[valid]) ** 2
    return int(np.argmax(between))


def load_pil_image(source: ImageSource) -> Image.Image:
    """Load an `ImageSource` (path, bytes, PIL Image, or 2D/3D ndarray) into a `PIL.Image`."""
    if isinstance(source, Image.Image):
        return source.copy()
    if isinstance(source, (Path, str)):
        with Image.open(Path(source)) as img:
            img.load()
            return img.copy()
    if isinstance(source, (bytes, bytearray)):
        with Image.open(io.BytesIO(source)) as img:
            img.load()
            return img.copy()
    if isinstance(source, np.ndarray):
        arr = np.asarray(source)
        if arr.ndim == 2:
            if arr.dtype == np.bool_:
                return Image.fromarray(arr.astype(np.uint8) * 255, mode="L")
            if np.issubdtype(arr.dtype, np.floating):
                if not np.all(np.isfinite(arr)):
                    raise ValueError("image array contains non-finite values")
                scale = 255.0 if float(arr.max(initial=0.0)) <= 1.0 else 1.0
                clamped = np.clip(np.rint(arr * scale), 0, 255).astype(np.uint8)
                return Image.fromarray(clamped, mode="L")
            return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="L")
        if arr.ndim == 3 and arr.shape[2] in (3, 4):
            if arr.dtype == np.bool_:
                clamped = arr.astype(np.uint8) * 255
            elif np.issubdtype(arr.dtype, np.floating):
                if not np.all(np.isfinite(arr)):
                    raise ValueError("image array contains non-finite values")
                scale = 255.0 if float(arr.max(initial=0.0)) <= 1.0 else 1.0
                clamped = np.clip(np.rint(arr * scale), 0, 255).astype(np.uint8)
            else:
                clamped = np.clip(arr, 0, 255).astype(np.uint8)
            mode = "RGBA" if clamped.shape[2] == 4 else "RGB"
            return Image.fromarray(clamped, mode=mode)
        raise ValueError(f"unsupported ndarray shape for image loading: {arr.shape}")
    raise TypeError(f"unsupported image source type: {type(source).__name__}")


def _extract_alpha(img: Image.Image) -> np.ndarray | None:
    if img.mode in {"RGBA", "LA", "RGBa", "La"}:
        return np.asarray(img.getchannel("A"), dtype=np.uint8)
    if img.mode == "PA" or "transparency" in img.info:
        rgba = img.convert("RGBA")
        return np.asarray(rgba.getchannel("A"), dtype=np.uint8)
    return None


def _border_foreground_fraction(mask: np.ndarray) -> float:
    h, w = mask.shape
    if h == 0 or w == 0:
        return 0.0
    if h == 1 or w == 1:
        return float(mask.mean())
    top = mask[0, :]
    bottom = mask[-1, :]
    left = mask[1:-1, 0]
    right = mask[1:-1, -1]
    total = top.size + bottom.size + left.size + right.size
    fg = int(top.sum()) + int(bottom.sum()) + int(left.sum()) + int(right.sum())
    return fg / total


def _remove_speckles(mask: np.ndarray, min_area: int) -> np.ndarray:
    if min_area <= 1 or not np.any(mask):
        return mask
    labeled, count = ndimage.label(mask, structure=_EIGHT_CONN)
    if count <= 1:
        return mask
    sizes = np.bincount(labeled.ravel())
    sizes[0] = 0
    keep = sizes >= min_area
    if not np.any(keep):
        largest = int(np.argmax(sizes))
        return labeled == largest
    return keep[labeled]


def _fill_holes(mask: np.ndarray, max_hole_area: int) -> np.ndarray:
    if max_hole_area == 0 or not np.any(mask):
        return mask
    if max_hole_area < 0:
        return np.asarray(ndimage.binary_fill_holes(mask), dtype=bool)

    inv = ~mask
    labeled, count = ndimage.label(inv, structure=_FOUR_CONN)
    if count == 0:
        return mask

    # Background labels touching any image border are exterior, never interior holes.
    border_labels: set[int] = set()
    border_labels.update(int(v) for v in np.unique(labeled[0, :]) if v > 0)
    border_labels.update(int(v) for v in np.unique(labeled[-1, :]) if v > 0)
    border_labels.update(int(v) for v in np.unique(labeled[:, 0]) if v > 0)
    border_labels.update(int(v) for v in np.unique(labeled[:, -1]) if v > 0)

    sizes = np.bincount(labeled.ravel())
    fill_table = np.zeros(count + 1, dtype=bool)
    for lbl in range(1, count + 1):
        if lbl not in border_labels and sizes[lbl] <= max_hole_area:
            fill_table[lbl] = True
    if not np.any(fill_table):
        return mask
    return mask | fill_table[labeled]


def binarize_image(
    source: ImageSource,
    config: BinarizeConfig | None = None,
) -> np.ndarray:
    """Convert an input image or array into a cleaned 2D boolean foreground mask."""
    cfg = BinarizeConfig() if config is None else config
    img = load_pil_image(source)
    if img.width == 0 or img.height == 0:
        raise ValueError("cannot binarize a zero-sized image")

    alpha = _extract_alpha(img)
    use_alpha = False
    if cfg.mode == "alpha":
        if alpha is None:
            raise ValueError("mode='alpha' requires an image with an alpha channel")
        use_alpha = True
    elif (
        cfg.mode == "auto"
        and alpha is not None
        and int(alpha.min()) < 255
        and int(alpha.max()) > 0
    ):
        use_alpha = True

    if use_alpha:
        assert alpha is not None
        mask = alpha >= cfg.alpha_threshold
        if cfg.invert is True:
            mask = ~mask
    else:
        # Composite transparent images over white before luminance conversion if needed.
        if alpha is not None and int(alpha.min()) < 255:
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            gray_u8 = np.asarray(Image.alpha_composite(bg, rgba).convert("L"), dtype=np.uint8)
        else:
            gray_u8 = np.asarray(img.convert("L"), dtype=np.uint8)

        if cfg.mode == "threshold":
            mask = gray_u8 >= cfg.luminance_threshold
            if cfg.invert is True:
                mask = ~mask
        else:
            thresh = otsu_threshold(gray_u8)
            mask = gray_u8 > thresh
            if cfg.invert is True or (
                cfg.invert is None and _border_foreground_fraction(mask) > 0.5
            ):
                mask = ~mask

    mask = np.asarray(mask, dtype=bool)
    if cfg.morph_open_iters > 0:
        mask = np.asarray(
            ndimage.binary_opening(mask, iterations=cfg.morph_open_iters),
            dtype=bool,
        )
    if cfg.morph_close_iters > 0:
        mask = np.asarray(
            ndimage.binary_closing(mask, iterations=cfg.morph_close_iters),
            dtype=bool,
        )
    mask = _remove_speckles(mask, cfg.min_speckle_area)
    mask = _fill_holes(mask, cfg.max_hole_area)
    return mask


def make_binarizer(config: BinarizeConfig | None = None) -> Binarizer:
    """Return a configured callable matching the `Binarizer` protocol."""
    cfg = BinarizeConfig() if config is None else config
    return lambda src: binarize_image(src, cfg)


__all__ = [
    "BinarizeConfig",
    "BinarizeMode",
    "Binarizer",
    "ImageSource",
    "binarize_image",
    "load_pil_image",
    "make_binarizer",
    "otsu_threshold",
]
