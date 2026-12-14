"""Headless 2x2 contact-sheet rendering and visual review grids via `ViewerWorkerPool`."""

from __future__ import annotations

import html
import io
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ..bridge import BridgeError, ViewerWorker, ViewerWorkerPool, find_repo_root
from .schema import CATEGORIES, FamilyEntry, load_manifest
from .validator import CORPUS_BUDGET

_SILHOUETTE_CAMERAS = ("35,25,fit", "0,0,fit", "0,90,fit")


@dataclass(frozen=True, slots=True)
class FamilyRenderResult:
    """Render outcome for one family's 2x2 contact sheet."""

    family_id: str
    category: str
    split: str
    ok: bool
    image_path: str | None = None
    foreground_pixels: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "family_id": self.family_id,
            "category": self.category,
            "split": self.split,
            "ok": self.ok,
            "image_path": self.image_path,
            "foreground_pixels": self.foreground_pixels,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class ReviewRenderReport:
    """Aggregate outcome of rendering family contact sheets and overview montages."""

    out_dir: str
    ok: bool
    families: tuple[FamilyRenderResult, ...] = field(default_factory=tuple)
    category_sheets: tuple[str, ...] = field(default_factory=tuple)
    overview_sheets: tuple[str, ...] = field(default_factory=tuple)
    html_gallery: str | None = None
    elapsed_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "out_dir": self.out_dir,
            "ok": self.ok,
            "total": len(self.families),
            "passed": sum(1 for f in self.families if f.ok),
            "failed": sum(1 for f in self.families if not f.ok),
            "category_sheets": list(self.category_sheets),
            "overview_sheets": list(self.overview_sheets),
            "html_gallery": self.html_gallery,
            "elapsed_s": round(self.elapsed_s, 3),
            "families": [f.to_dict() for f in self.families],
        }


def _count_fg(png_bytes: bytes) -> int:
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = img.convert("L") if img.mode != "L" else img
        arr = np.asarray(gray)
    return int(np.count_nonzero(arr > 0))


def _render_one_family(
    worker: ViewerWorker,
    family: FamilyEntry,
    *,
    corpus_dir: Path,
    families_dir: Path,
    size: int,
) -> FamilyRenderResult:
    rp_path = (corpus_dir / family.path).resolve()
    if not rp_path.is_file():
        return FamilyRenderResult(
            family_id=family.family_id,
            category=family.category,
            split=family.split,
            ok=False,
            error=f"missing .rp file: {rp_path}",
        )

    source = rp_path.read_text(encoding="utf-8")
    out_png = families_dir / f"{family.family_id}.png"

    try:
        load_resp, sheet_resp = worker.load_and_contact_sheet(
            source=source,
            base_dir=rp_path.parent,
            load_args=["--seed", str(family.default_seed)],
            budget=CORPUS_BUDGET,
            inline_png=True,
            size=size,
            stats=False,
        )
        if not load_resp.ok:
            return FamilyRenderResult(
                family_id=family.family_id,
                category=family.category,
                split=family.split,
                ok=False,
                error=f"viewer load failed: {load_resp.stderr.strip()}",
            )
        if sheet_resp is None or not sheet_resp.ok or not sheet_resp.png_bytes:
            err = sheet_resp.stderr.strip() if sheet_resp else "contact-sheet missing response"
            return FamilyRenderResult(
                family_id=family.family_id,
                category=family.category,
                split=family.split,
                ok=False,
                error=f"contact-sheet failed: {err}",
            )

        out_png.write_bytes(sheet_resp.png_bytes)

        fg_pixels = 0
        sil_size = max(128, size // 2)
        for cam in _SILHOUETTE_CAMERAS:
            sil_resp = worker.silhouette(inline_png=True, size=sil_size, camera=cam)
            if sil_resp.ok and sil_resp.png_bytes:
                fg_pixels = _count_fg(sil_resp.png_bytes)
                if fg_pixels > 0:
                    break

        if fg_pixels <= 0:
            return FamilyRenderResult(
                family_id=family.family_id,
                category=family.category,
                split=family.split,
                ok=False,
                image_path=str(out_png),
                foreground_pixels=0,
                error="rendered mesh produced 0 foreground silhouette pixels",
            )

        return FamilyRenderResult(
            family_id=family.family_id,
            category=family.category,
            split=family.split,
            ok=True,
            image_path=str(out_png),
            foreground_pixels=fg_pixels,
        )
    except BridgeError as exc:
        return FamilyRenderResult(
            family_id=family.family_id,
            category=family.category,
            split=family.split,
            ok=False,
            error=f"viewer bridge error: {exc}",
        )


def _build_category_sheet(
    category: str,
    items: Sequence[FamilyRenderResult],
    out_path: Path,
    *,
    tile_size: int = 384,
) -> Path | None:
    valid = [item for item in items if item.image_path and Path(item.image_path).is_file()]
    if not valid:
        return None

    cols = 3
    rows = max(1, (len(valid) + cols - 1) // cols)
    pad = 16
    header_h = 44
    label_h = 28
    cell_w = tile_size
    cell_h = tile_size + label_h
    canvas_w = pad + cols * (cell_w + pad)
    canvas_h = header_h + pad + rows * (cell_h + pad)

    sheet = Image.new("RGB", (canvas_w, canvas_h), (245, 246, 248))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    draw.text(
        (pad, 14),
        f"Category: {category} ({len(valid)} families)",
        fill=(25, 30, 38),
        font=font,
    )

    for idx, item in enumerate(valid):
        r, c = divmod(idx, cols)
        x = pad + c * (cell_w + pad)
        y = header_h + pad + r * (cell_h + pad)
        assert item.image_path is not None
        with Image.open(item.image_path) as im:
            resized = im.convert("RGB").resize((cell_w, tile_size), Image.Resampling.LANCZOS)
        sheet.paste(resized, (x, y))
        draw.rectangle([x, y + tile_size, x + cell_w - 1, y + cell_h - 1], fill=(28, 33, 42))
        badge = f"{item.family_id} [{item.split}]"
        draw.text((x + 8, y + tile_size + 7), badge, fill=(240, 244, 248), font=font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")
    return out_path


def _build_overview_grid(
    items: Sequence[FamilyRenderResult],
    out_path: Path,
    *,
    title: str,
    cols: int = 6,
    tile_size: int = 240,
) -> Path | None:
    valid = [item for item in items if item.image_path and Path(item.image_path).is_file()]
    if not valid:
        return None

    pad = 10
    header_h = 38
    label_h = 24
    cell_w = tile_size
    cell_h = tile_size + label_h
    rows = max(1, (len(valid) + cols - 1) // cols)
    canvas_w = pad + cols * (cell_w + pad)
    canvas_h = header_h + pad + rows * (cell_h + pad)

    canvas = Image.new("RGB", (canvas_w, canvas_h), (245, 246, 248))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    draw.text((pad, 12), title, fill=(25, 30, 38), font=font)

    for idx, item in enumerate(valid):
        r, c = divmod(idx, cols)
        x = pad + c * (cell_w + pad)
        y = header_h + pad + r * (cell_h + pad)
        assert item.image_path is not None
        with Image.open(item.image_path) as im:
            resized = im.convert("RGB").resize((cell_w, tile_size), Image.Resampling.LANCZOS)
        canvas.paste(resized, (x, y))
        draw.rectangle([x, y + tile_size, x + cell_w - 1, y + cell_h - 1], fill=(28, 33, 42))
        draw.text(
            (x + 6, y + tile_size + 6),
            f"{item.family_id} [{item.split}]",
            fill=(240, 244, 248),
            font=font,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path


def _write_html_gallery(
    manifest_entries: dict[str, FamilyEntry],
    results: Sequence[FamilyRenderResult],
    out_dir: Path,
) -> Path:
    by_cat: dict[str, list[FamilyRenderResult]] = {}
    for res in results:
        by_cat.setdefault(res.category, []).append(res)

    sections: list[str] = []
    for cat in CATEGORIES:
        items = by_cat.get(cat, [])
        if not items:
            continue
        cards: list[str] = []
        for item in items:
            fam = manifest_entries.get(item.family_id)
            desc = html.escape(fam.description) if fam else ""
            split_badge = html.escape(item.split)
            rel_img = html.escape(f"families/{item.family_id}.png")
            status_cls = "ok" if item.ok else "err"
            cards.append(
                f'<div class="card {status_cls}">'
                f'<img src="{rel_img}" alt="{html.escape(item.family_id)}" loading="lazy">'
                f'<div class="meta"><strong>{html.escape(item.family_id)}</strong> '
                f'<span class="split split-{split_badge}">{split_badge}</span></div>'
                f'<div class="desc">{desc}</div>'
                "</div>"
            )
        sections.append(
            f"<section><h2>{html.escape(cat)} ({len(items)})</h2>"
            f'<div class="grid">{"".join(cards)}</div></section>'
        )

    doc = (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        f"<title>RubberPlant Seed Corpus Visual Review ({len(results)} Families)</title>\n"
        "<style>\n"
        "body { font-family: system-ui, sans-serif; margin: 24px; background: #14181f; "
        "color: #edf2f7; }\n"
        "h1, h2 { margin-top: 24px; }\n"
        ".grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); "
        "gap: 16px; }\n"
        ".card { background: #1e2430; border: 1px solid #2d3748; border-radius: 8px; "
        "padding: 10px; }\n"
        ".card.err { border-color: #e53e3e; }\n"
        ".card img { width: 100%; height: auto; border-radius: 4px; display: block; }\n"
        ".meta { margin-top: 8px; display: flex; justify-content: space-between; "
        "align-items: center; }\n"
        ".desc { margin-top: 4px; font-size: 12px; color: #a0aec0; }\n"
        ".split { font-size: 11px; padding: 2px 6px; border-radius: 4px; "
        "text-transform: uppercase; }\n"
        ".split-train { background: #2b6cb0; }\n"
        ".split-val { background: #b7791f; }\n"
        ".split-test { background: #9b2c2c; }\n"
        "</style>\n</head>\n<body>\n"
        f"<h1>RubberPlant Seed Corpus Visual Review ({len(results)} families)</h1>\n"
        + "\n".join(sections)
        + "\n</body>\n</html>\n"
    )
    html_path = out_dir / "index.html"
    html_path.write_text(doc, encoding="utf-8", newline="\n")
    return html_path


def render_corpus_review(
    manifest_path: Path,
    out_dir: Path,
    *,
    corpus_dir: Path | None = None,
    fragment: bool = False,
    category: str | None = None,
    family_ids: Sequence[str] | None = None,
    size: int = 512,
    max_workers: int = 4,
    montage: bool = True,
    viewer_binary: str | Path | None = None,
    repo_root: Path | None = None,
) -> ReviewRenderReport:
    """Render 2x2 contact sheets and optional category/overview review montages."""
    t0 = time.monotonic()
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    manifest_resolved = Path(manifest_path).resolve()
    eff_corpus_dir = (
        Path(corpus_dir).resolve()
        if corpus_dir is not None
        else ((root / "corpus").resolve() if fragment else manifest_resolved.parent)
    )
    out_resolved = Path(out_dir).resolve()
    families_dir = out_resolved / "families"
    families_dir.mkdir(parents=True, exist_ok=True)

    if size < 64:
        raise ValueError(f"contact-sheet size must be >= 64, got {size}")
    if not 1 <= max_workers <= 8:
        raise ValueError(f"max_workers must be in 1..8, got {max_workers}")

    manifest = load_manifest(manifest_resolved)
    selected = list(manifest.families)
    if category is not None:
        selected = [f for f in selected if f.category == category]
    if family_ids:
        wanted = set(family_ids)
        found = {f.family_id for f in selected}
        missing = sorted(wanted - found)
        if missing:
            raise ValueError(
                "requested family_id(s) not found in manifest: " + ", ".join(missing)
            )
        selected = [f for f in selected if f.family_id in wanted]

    if not selected:
        raise ValueError("no matching families to render")

    with ViewerWorkerPool(
        max_workers=max_workers,
        binary=viewer_binary,
        default_budget=CORPUS_BUDGET,
        repo_root=root,
    ) as pool:
        results = pool.map(
            lambda w, fam: _render_one_family(
                w,
                fam,
                corpus_dir=eff_corpus_dir,
                families_dir=families_dir,
                size=size,
            ),
            selected,
        )

    cat_sheets: list[str] = []
    overview_sheets: list[str] = []
    html_gallery: str | None = None

    if montage:
        by_cat: dict[str, list[FamilyRenderResult]] = {}
        for res in results:
            by_cat.setdefault(res.category, []).append(res)
        for cat in CATEGORIES:
            items = by_cat.get(cat)
            if not items:
                continue
            cat_png = _build_category_sheet(
                cat, items, out_resolved / "categories" / f"{cat}.png"
            )
            if cat_png is not None:
                cat_sheets.append(str(cat_png))

        if len(results) >= 66:
            n_fams = len(results)
            first_cats = set(CATEGORIES[:6])
            p1_items = [r for r in results if r.category in first_cats]
            p2_items = [r for r in results if r.category not in first_cats]
            p1 = _build_overview_grid(
                p1_items,
                out_resolved / f"overview_{n_fams}_page1.png",
                title=f"RubberPlant {n_fams}-Family Corpus (Categories 1-6: Conifers to Ferns)",
                cols=6,
                tile_size=260,
            )
            p2 = _build_overview_grid(
                p2_items,
                out_resolved / f"overview_{n_fams}_page2.png",
                title=(
                    f"RubberPlant {n_fams}-Family Corpus "
                    "(Categories 7-11: Grasses to Bonsai/Desert)"
                ),
                cols=6,
                tile_size=260,
            )
            full = _build_overview_grid(
                results,
                out_resolved / f"overview_{n_fams}.png",
                title=f"RubberPlant {n_fams}-Family Seed Corpus Overview",
                cols=6,
                tile_size=180,
            )
            for p in (p1, p2, full):
                if p is not None:
                    overview_sheets.append(str(p))

        entry_map = {f.family_id: f for f in manifest.families}
        html_gallery = str(_write_html_gallery(entry_map, results, out_resolved))

    ok = all(r.ok for r in results)
    return ReviewRenderReport(
        out_dir=str(out_resolved),
        ok=ok,
        families=tuple(results),
        category_sheets=tuple(cat_sheets),
        overview_sheets=tuple(overview_sheets),
        html_gallery=html_gallery,
        elapsed_s=time.monotonic() - t0,
    )


__all__ = [
    "FamilyRenderResult",
    "ReviewRenderReport",
    "render_corpus_review",
]
