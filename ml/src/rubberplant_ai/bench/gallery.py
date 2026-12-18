"""Standalone static HTML visual grading gallery (`rp-ai bench-gallery`)."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import math
from pathlib import Path
from typing import Any


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _safe_inline_json(obj: Any) -> str:
    """Serialize JSON safely for embedding inside `<script type="application/json">`."""
    raw = json.dumps(_json_safe(obj), ensure_ascii=False, allow_nan=False)
    return raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _fmt_num(val: Any) -> str:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "n/a"
    f = float(val)
    if not math.isfinite(f):
        return "n/a"
    return f"{f:.3g}"


def _img_src(run_dir: Path, rel_path: str | None, *, embed_images: bool) -> str | None:
    if not rel_path:
        return None
    full = (run_dir / rel_path).resolve()
    if not full.is_relative_to(run_dir.resolve()) or not full.is_file():
        return None
    if not embed_images:
        return html.escape(rel_path, quote=True)
    b64 = base64.b64encode(full.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _delta_rows_html(
    starter_stats: dict[str, Any] | None, final_stats: dict[str, Any] | None
) -> str:
    s_geom = (starter_stats or {}).get("geometry") or {}
    f_geom = (final_stats or {}).get("geometry") or {}
    s_bbox = s_geom.get("bbox") or {}
    f_bbox = f_geom.get("bbox") or {}
    s_min_y = (s_bbox.get("min") or [None, None, None])[1]
    f_min_y = (f_bbox.get("min") or [None, None, None])[1]
    s_bo = s_geom.get("branch_order") or []
    f_bo = f_geom.get("branch_order") or []
    s_max_ord = max((e.get("order", 0) for e in s_bo if e.get("segment_count", 0) > 0), default=0)
    f_max_ord = max((e.get("order", 0) for e in f_bo if e.get("segment_count", 0) > 0), default=0)

    metrics = [
        ("height", s_geom.get("height"), f_geom.get("height")),
        ("crown_width", s_geom.get("crown_width"), f_geom.get("crown_width")),
        ("aspect_ratio", s_geom.get("aspect_ratio"), f_geom.get("aspect_ratio")),
        ("segments", s_geom.get("segment_count"), f_geom.get("segment_count")),
        ("polygons", s_geom.get("polygon_count"), f_geom.get("polygon_count")),
        ("gcs", s_geom.get("gc_count"), f_geom.get("gc_count")),
        ("total_seg_len", s_geom.get("total_segment_length"), f_geom.get("total_segment_length")),
        ("min_y", s_min_y, f_min_y),
        (
            "max_branch_order",
            s_max_ord if starter_stats else None,
            f_max_ord if final_stats else None,
        ),
    ]
    rows: list[str] = []
    for label, s_val, f_val in metrics:
        f_str = _fmt_num(f_val)
        if starter_stats is not None:
            s_str = _fmt_num(s_val)
            delta_str = ""
            if (
                isinstance(s_val, (int, float))
                and not isinstance(s_val, bool)
                and isinstance(f_val, (int, float))
                and not isinstance(f_val, bool)
            ):
                diff = float(f_val) - float(s_val)
                if abs(float(s_val)) > 1e-12:
                    pct = (diff / float(s_val)) * 100.0
                    delta_str = f"{diff:+.3g} ({pct:+.1f}%)"
                else:
                    delta_str = f"{diff:+.3g}"
            rows.append(
                f"<tr><td>{html.escape(label)}</td><td>{s_str}</td><td>{f_str}</td>"
                f"<td>{html.escape(delta_str)}</td></tr>"
            )
        else:
            rows.append(f"<tr><td>{html.escape(label)}</td><td>{f_str}</td></tr>")

    header = (
        "<tr><th>Metric</th><th>Starter</th><th>Final</th><th>Delta</th></tr>"
        if starter_stats is not None
        else "<tr><th>Metric</th><th>Final</th></tr>"
    )
    return f'<table class="metrics-tbl">{header}{"".join(rows)}</table>'


def generate_bench_gallery(
    run_dir: Path,
    *,
    out_path: Path | None = None,
    embed_images: bool = False,
    show_vlm_judge: bool = False,
) -> Path:
    """Build a standalone HTML visual inspection & 1-5 human-scoring gallery."""
    resolved_dir = Path(run_dir).resolve()
    manifest_path = resolved_dir / "run_manifest.json"
    summary_path = resolved_dir / "summary.json"
    results_path = resolved_dir / "results.jsonl"

    if not results_path.is_file():
        raise FileNotFoundError(f"missing results.jsonl in {resolved_dir}")

    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    )
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    results_raw = results_path.read_text(encoding="utf-8")
    tasks: list[dict[str, Any]] = [
        json.loads(line) for line in results_raw.splitlines() if line.strip()
    ]

    vlm_judge_data: dict[str, Any] | None = None
    vlm_judge_scores: dict[str, Any] = {}
    if show_vlm_judge:
        vlm_path = resolved_dir / "vlm_judge_scores.json"
        if vlm_path.is_file():
            loaded_vlm = json.loads(vlm_path.read_text(encoding="utf-8"))
            if isinstance(loaded_vlm, dict):
                vlm_judge_data = loaded_vlm
                raw_scores = loaded_vlm.get("scores")
                if isinstance(raw_scores, dict):
                    vlm_judge_scores = raw_scores

    bench_meta = manifest.get("benchmark", {})
    model_meta = manifest.get("model", {})
    git_meta = manifest.get("git", {})
    prompt_meta = manifest.get("prompt_pack", {})

    suite_name = str(bench_meta.get("suite") or summary.get("suite") or "unknown")
    model_name = str(model_meta.get("model") or summary.get("model") or "unknown")
    provider_name = str(model_meta.get("provider") or summary.get("provider") or "unknown")
    git_sha = str(git_meta.get("sha") or "n/a")[:12]
    pack_sha = str(prompt_meta.get("sha256") or "n/a")[:12]
    created_at = str(manifest.get("created_at_utc") or "")
    run_identity = "|".join(
        [
            created_at,
            str(bench_meta.get("sha256") or ""),
            pack_sha,
            json.dumps(manifest.get("generation") or {}, sort_keys=True),
            resolved_dir.name,
            hashlib.sha256(results_raw.encode("utf-8")).hexdigest()[:16],
        ]
    )
    run_digest = hashlib.sha256(run_identity.encode("utf-8")).hexdigest()[:12]
    storage_key = f"rp_bench_scores_{suite_name}_{model_name}_{run_digest}"

    # Summary breakdown rows
    sum_rows: list[str] = []
    groups: list[tuple[str, dict[str, Any]]] = [("OVERALL", summary.get("overall", {}))]
    for cat, stats in (summary.get("by_category") or {}).items():
        groups.append((cat, stats))
    for label, grp in groups:
        if not grp:
            continue
        inf = grp.get("informational") or {}
        usd = grp.get("estimated_usd")
        usd_str = f"${usd:.4f}" if isinstance(usd, (int, float)) else "n/a"
        sum_rows.append(
            "<tr>"
            f"<td><strong>{html.escape(label)}</strong></td>"
            f"<td>{grp.get('task_count', 0)}</td>"
            f"<td>{grp.get('compile@1', 0.0) * 100:.1f}%</td>"
            f"<td>{grp.get('compile@3', 0.0) * 100:.1f}%</td>"
            f"<td>{grp.get('zero_warning', 0.0) * 100:.1f}%</td>"
            f"<td>{grp.get('budget_pass', 0.0) * 100:.1f}%</td>"
            f"<td>{grp.get('render_pass', 0.0) * 100:.1f}%</td>"
            f"<td>{grp.get('constraint_pass_all', 0.0) * 100:.1f}%</td>"
            f"<td>{grp.get('constraint_pass_mean', 0.0) * 100:.1f}%</td>"
            f"<td>{inf.get('unexercised_rules_free_rate', 0.0) * 100:.1f}%</td>"
            f"<td>{grp.get('avg_turns', 0.0):.2f}</td>"
            f"<td>{html.escape(usd_str)}</td>"
            "</tr>"
        )

    total_tasks = len(tasks)
    cards_html: list[str] = []
    jump_options_html: list[str] = []
    for idx, t in enumerate(tasks, start=1):
        tid = str(t["task_id"])
        cat = str(t["category"])
        passed_all = bool(t.get("constraint_pass_all"))
        status_cls = "pass" if passed_all else "fail"
        tid_esc = html.escape(tid)
        jump_options_html.append(
            f'<option value="{tid_esc}" data-idx="{idx}">[{idx}/{total_tasks}] {tid_esc}</option>'
        )

        def _pill(lbl: str, ok: bool, *, info: bool = False) -> str:
            cls = "pill-info" if info else ("pill-ok" if ok else "pill-fail")
            return f'<span class="pill {cls}">{html.escape(lbl)}</span>'

        unex = t.get("unexercised_rules_count")
        unex_pill = _pill(f"unexercised={unex} (info)", True, info=True) if unex is not None else ""
        pills = "".join(
            [
                _pill("compile@1", bool(t.get("compile_at_1"))),
                _pill("compile@3", bool(t.get("compile_at_3"))),
                _pill("0-warn", bool(t.get("zero_warning"))),
                _pill("budget", bool(t.get("budget_pass"))),
                _pill("render", bool(t.get("render_pass"))),
                _pill(
                    f"assert {t.get('constraint_pass_rate', 0.0) * 100:.0f}%",
                    passed_all,
                ),
                unex_pill,
            ]
        )

        starter_src_img = _img_src(
            resolved_dir, t.get("starter_png_rel"), embed_images=embed_images
        )
        final_src_img = _img_src(resolved_dir, t.get("final_png_rel"), embed_images=embed_images)
        imgs_html: list[str] = []
        if starter_src_img:
            imgs_html.append(
                '<div class="img-box"><div class="img-lbl">Starter (2x2) — click to zoom</div>'
                f'<img class="zoomable" src="{starter_src_img}" alt="{tid_esc} starter"></div>'
            )
        if final_src_img:
            imgs_html.append(
                '<div class="img-box"><div class="img-lbl">Final (2x2) — click to zoom</div>'
                f'<img class="zoomable" src="{final_src_img}" alt="{tid_esc} final"></div>'
            )
        else:
            imgs_html.append(
                '<div class="img-box empty-img"><div class="img-lbl">Final (2x2)</div>'
                '<div class="no-img">No valid render produced</div></div>'
            )
        media_cls = "media-grid" if starter_src_img else "media-grid single"

        assert_items: list[str] = []
        for a in t.get("assertions", []):
            a_ok = bool(a.get("passed"))
            role = str(a.get("role", "target"))
            role_tag = f'<span class="role-tag role-{html.escape(role)}">{html.escape(role)}</span>'
            badge = '<span class="a-ok">PASS</span>' if a_ok else '<span class="a-fail">FAIL</span>'
            assert_items.append(
                f"<li>{badge} {role_tag} <code>{html.escape(str(a.get('kind')))}</code>: "
                f"{html.escape(str(a.get('summary', '')))}</li>"
            )

        diags = t.get("diagnostics") or []
        diag_text = html.escape("\n".join(str(d) for d in diags))
        diag_block = f'<pre class="code-box err-box">{diag_text}</pre>' if diags else ""
        final_rp = t.get("final_rp") or ""
        rp_block = (
            f'<details class="rp-details"><summary>Final <code>.rp</code> '
            f"({len(final_rp.splitlines())} lines)</summary>"
            f'<pre class="code-box rp-code">{html.escape(final_rp)}</pre></details>'
            if final_rp
            else ""
        )
        delta_tbl = _delta_rows_html(t.get("starter_stats"), t.get("final_stats"))

        rubric_html = "".join(
            f'<div class="rubric-row" data-task="{tid_esc}" data-axis="{axis}">'
            f'<span class="axis-lbl">{label}</span>'
            '<div class="score-btns">'
            + "".join(
                f'<button type="button" class="score-btn" data-val="{v}">{v}</button>'
                for v in range(1, 6)
            )
            + "</div></div>"
            for axis, label in (
                ("botanical_plausibility", "1. Plausibility"),
                ("instruction_fidelity", "2. Prompt / Edit Fidelity"),
                ("fullness_and_organs", "3. 3D Fullness & Organs"),
            )
        )

        vlm_block = ""
        if show_vlm_judge and tid in vlm_judge_scores and isinstance(vlm_judge_scores[tid], dict):
            vj = vlm_judge_scores[tid]
            j_model = html.escape(str((vlm_judge_data or {}).get("judge_model") or "vlm"))
            vp = html.escape(str(vj.get("botanical_plausibility", "-")))
            vf = html.escape(str(vj.get("instruction_fidelity", "-")))
            vo = html.escape(str(vj.get("fullness_and_organs", "-")))
            vrat = html.escape(str(vj.get("rationale") or ""))
            vlm_block = (
                '<section class="panel-sec vlm-judge-box">'
                f'<h4>VLM Judge (automated · {j_model})</h4>'
                f'<div class="vlm-scores">Plaus={vp} · Fid={vf} · 3D={vo}</div>'
                f'<p class="vlm-rationale">{vrat}</p>'
                "</section>"
            )

        asserts_join = "".join(assert_items)
        cards_html.append(
            f'<article class="task-card {status_cls}" data-task="{tid_esc}" '
            f'data-cat="{html.escape(cat)}" data-pass="{1 if passed_all else 0}">'
            f'<header class="card-head">'
            f'<div class="card-title"><span class="idx-badge">#{idx}/{total_tasks}</span>'
            f"<h3>{tid_esc}</h3>"
            f'<span class="cat-badge">{html.escape(cat)}</span>'
            f'<span class="status-badge">{html.escape(str(t.get("final_status", "")))}</span>'
            f'<span class="scored-badge" data-scored-for="{tid_esc}"></span>'
            f'</div><div class="pills">{pills}</div></header>'
            f'<p class="instr">{html.escape(str(t.get("instruction", "")))}</p>'
            f'<div class="card-body">'
            f'<div class="{media_cls}">{"".join(imgs_html)}</div>'
            f'<aside class="side-panel">'
            f'<section class="rubric-box">'
            f'<div class="rubric-head"><h4>Visual Rubric (1-5)</h4>'
            f'<span class="rubric-hint">3=passable · 4=corpus · 5=standout</span></div>'
            f"{rubric_html}"
            f'<input type="text" class="rubric-note" data-task="{tid_esc}" '
            f'placeholder="Optional note (e.g. symmetric star, great taper)...">'
            f"</section>"
            f"{vlm_block}"
            f'<section class="panel-sec"><h4>Assertions ({len(assert_items)})</h4>'
            f'<ul class="assert-list">{asserts_join}</ul>{diag_block}</section>'
            f'<section class="panel-sec"><h4>Morphology</h4>{delta_tbl}</section>'
            f"{rp_block}"
            f"</aside></div></article>"
        )

    meta_blob = _safe_inline_json(
        {
            "suite": suite_name,
            "model": model_name,
            "provider": provider_name,
            "git_sha": git_meta.get("sha"),
            "prompt_pack_sha256": prompt_meta.get("sha256"),
            "benchmark_sha256": bench_meta.get("sha256"),
            "task_ids": [t["task_id"] for t in tasks],
            "storage_key": storage_key,
        }
    )

    overall_assert = summary.get("overall", {}).get("constraint_pass_all", 0.0) * 100.0
    title_text = f"{html.escape(suite_name)} / {html.escape(model_name)}"
    model_chip = f"{html.escape(provider_name)}:{html.escape(model_name)}"
    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>RubberPlant Benchmark Gallery — {title_text}</title>
<style>
:root {{
  --bg:#10141b; --card:#181e29; --panel:#131822; --border:#2a3344;
  --fg:#e8edf5; --muted:#9aa5b8; --ok:#2f9e66; --fail:#d64545; --info:#3b82f6;
}}
* {{ box-sizing:border-box; }}
body {{
  margin:0; padding:8px 14px 14px 14px; background:var(--bg); color:var(--fg);
  font-family:system-ui,-apple-system,sans-serif; line-height:1.35;
}}
h1,h2,h3,h4 {{ margin:0; }}
.topbar {{
  position:sticky; top:0; z-index:20; background:#141a24;
  border:1px solid var(--border); border-radius:8px; padding:6px 10px;
  margin-bottom:8px; display:flex; flex-wrap:wrap; gap:8px; align-items:center;
  font-size:12.5px;
}}
.brand {{ font-weight:700; color:#f8fafc; white-space:nowrap; }}
.topbar select, .topbar button {{
  background:#222a38; color:var(--fg); border:1px solid #39445a;
  border-radius:5px; padding:4px 8px; cursor:pointer; font-size:12.5px;
}}
.topbar button:hover {{ background:#2c3648; }}
.topbar button.primary {{ background:#2563eb; border-color:#3b82f6; font-weight:600; }}
.topbar button.active-mode {{ background:#0f766e; border-color:#14b8a6; font-weight:600; }}
.nav-grp, .filter-grp, .io-grp {{ display:flex; align-items:center; gap:5px; }}
.nav-grp select {{ max-width:250px; }}
.stats-live {{ margin-left:auto; font-size:12.5px; color:#cbd5e1; white-space:nowrap; }}
.summary-drawer {{ position:relative; }}
.summary-drawer summary {{
  cursor:pointer; list-style:none; background:#1e2636; border:1px solid #364156;
  border-radius:5px; padding:4px 8px; color:#cbd5e1; font-size:12px; user-select:none;
}}
.summary-drawer[open] .summary-pop {{
  position:fixed; left:14px; right:14px; top:52px; z-index:30;
  background:#151b26; border:1px solid #3c485e; border-radius:8px; padding:12px;
  box-shadow:0 16px 40px rgba(0,0,0,0.65); max-height:75vh; overflow:auto;
}}
.meta-bar {{
  display:flex; flex-wrap:wrap; gap:6px; margin-bottom:10px;
  font-size:12px; color:var(--muted);
}}
.meta-chip {{
  background:var(--card); border:1px solid var(--border);
  border-radius:5px; padding:3px 8px;
}}
.sum-tbl, .metrics-tbl {{
  width:100%; border-collapse:collapse; font-size:12px; background:var(--panel);
}}
.sum-tbl th, .sum-tbl td, .metrics-tbl th, .metrics-tbl td {{
  border:1px solid var(--border); padding:4px 7px; text-align:left;
}}
.metrics-tbl td:not(:first-child), .metrics-tbl th:not(:first-child) {{
  text-align:right; font-variant-numeric:tabular-nums;
}}
.sum-tbl th, .metrics-tbl th {{ background:#222a38; color:#cbd5e1; }}
.task-card {{
  background:var(--card); border:1px solid var(--border);
  border-left:4px solid var(--ok); border-radius:8px; padding:10px 12px; margin-bottom:12px;
}}
.task-card.fail {{ border-left-color:var(--fail); }}
.card-head {{
  display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px; align-items:center;
  margin-bottom:6px;
}}
.card-title {{ display:flex; flex-wrap:wrap; align-items:center; gap:7px; }}
.card-title h3 {{ font-size:16px; }}
.idx-badge {{
  font-size:11.5px; font-weight:700; color:#93c5fd; background:#1e293b;
  border:1px solid #334155; border-radius:4px; padding:2px 6px;
}}
.cat-badge, .status-badge {{
  font-size:11px; padding:2px 6px; border-radius:4px;
  background:#2a3447; text-transform:uppercase;
}}
.scored-badge {{ font-size:11px; color:#6ee7b7; font-weight:600; }}
.pills {{ display:flex; flex-wrap:wrap; gap:4px; }}
.pill {{ font-size:11px; padding:1.5px 6px; border-radius:999px; font-weight:600; }}
.pill-ok {{ background:rgba(47,158,102,0.2); color:#6ee7b7; border:1px solid #2f9e66; }}
.pill-fail {{ background:rgba(214,69,69,0.2); color:#fca5a5; border:1px solid #d64545; }}
.pill-info {{ background:rgba(59,130,246,0.18); color:#93c5fd; border:1px solid #3b82f6; }}
.instr {{
  margin:0 0 10px 0; padding:6px 10px; background:var(--panel);
  border:1px solid #232b3b; border-radius:6px; font-size:13.5px; line-height:1.35;
}}
.card-body {{
  display:grid; grid-template-columns:minmax(0, 1fr) 460px; gap:12px; align-items:start;
}}
.media-grid {{
  display:grid; grid-template-columns:1fr 1fr; gap:10px; align-items:start;
}}
.media-grid.single {{ grid-template-columns:1fr; justify-items:center; }}
.img-box {{
  background:#0c1016; border:1px solid var(--border); border-radius:6px; padding:6px; width:100%;
}}
.media-grid.single .img-box {{ max-width:min(780px, 100%); }}
.img-lbl {{ font-size:11.5px; color:var(--muted); margin-bottom:4px; text-align:center; }}
.img-box img {{
  display:block; width:100%; height:auto;
  max-height:min(700px, calc(100vh - 190px));
  object-fit:contain; margin:0 auto; border-radius:4px; cursor:zoom-in;
}}
.media-grid.single .img-box img {{
  max-height:min(768px, calc(100vh - 190px)); width:auto; max-width:100%;
}}
.no-img {{ padding:48px 12px; text-align:center; color:#fca5a5; }}
.side-panel {{ display:flex; flex-direction:column; gap:8px; min-width:0; }}
.rubric-box, .panel-sec {{
  background:var(--panel); border:1px solid var(--border); border-radius:6px; padding:8px 10px;
}}
.rubric-head {{
  display:flex; justify-content:space-between; align-items:baseline; margin-bottom:4px;
}}
.rubric-head h4, .panel-sec h4 {{ font-size:13px; color:#cbd5e1; margin-bottom:4px; }}
.rubric-head h4 {{ margin-bottom:0; }}
.rubric-hint {{ font-size:11px; color:var(--muted); }}
.rubric-row {{
  display:flex; align-items:center; justify-content:space-between; gap:8px; margin:4px 0;
}}
.axis-lbl {{ font-size:12.5px; }}
.score-btns {{ display:flex; gap:5px; }}
.score-btn {{
  width:32px; height:26px; border:1px solid #3c485e; border-radius:5px;
  background:#222a38; color:var(--fg); cursor:pointer; font-weight:600; font-size:12.5px;
}}
.score-btn:hover {{ background:#2c3648; }}
.score-btn.active {{ background:#2563eb; border-color:#60a5fa; color:#fff; }}
.rubric-note {{
  width:100%; margin-top:4px; padding:4px 7px; background:#1b212c;
  color:var(--fg); border:1px solid var(--border); border-radius:4px; font-size:12px;
}}
.vlm-judge-box {{ border-color:#3b4d70; background:#141c2b; }}
.vlm-scores {{ font-size:12.5px; font-weight:700; color:#93c5fd; margin-bottom:3px; }}
.vlm-rationale {{ margin:0; font-size:12px; color:#cbd5e1; line-height:1.35; }}
.assert-list {{
  list-style:none; padding:0; margin:0; font-size:12px;
  max-height:215px; overflow-y:auto;
}}
.assert-list li {{ margin-bottom:4px; }}
.assert-list li:last-child {{ margin-bottom:0; }}
.a-ok {{ color:#6ee7b7; font-weight:700; }}
.a-fail {{ color:#fca5a5; font-weight:700; }}
.role-tag {{
  font-size:10px; padding:1px 4px; border-radius:3px;
  text-transform:uppercase; margin:0 3px;
}}
.role-target {{ background:#1e3a8a; color:#bfdbfe; }}
.role-preservation {{ background:#3f3f46; color:#e4e4e7; }}
.rp-details summary {{
  cursor:pointer; font-size:12px; color:#93c5fd; padding:4px 8px;
  background:var(--panel); border:1px solid var(--border); border-radius:5px;
}}
.code-box {{
  background:#0d1117; border:1px solid var(--border);
  border-radius:6px; padding:8px; overflow:auto; font-size:11.5px; margin:6px 0 0 0;
}}
.rp-code {{ max-height:280px; }}
.err-box {{ border-color:#d64545; color:#fca5a5; max-height:110px; }}
.empty-state {{
  padding:32px; text-align:center; background:var(--card); border:1px solid var(--border);
  border-radius:8px; color:var(--muted);
}}
.lightbox {{
  display:none; position:fixed; inset:0; z-index:100; background:rgba(0,0,0,0.88);
  align-items:center; justify-content:center; padding:18px; cursor:zoom-out;
}}
.lightbox.open {{ display:flex; }}
.lightbox img {{ max-width:96vw; max-height:94vh; border-radius:6px; border:1px solid #475569; }}
@media (max-width: 1280px) {{
  .card-body {{ grid-template-columns:1fr; }}
  .img-box img, .media-grid.single .img-box img {{ max-height:none; }}
}}
</style>
</head>
<body>
<div class="topbar">
  <span class="brand">{model_chip} ({html.escape(suite_name)})</span>
  <details class="summary-drawer">
    <summary>Summary ({overall_assert:.1f}% pass) ▾</summary>
    <div class="summary-pop">
      <div class="meta-bar">
        <span class="meta-chip">Suite: <strong>{html.escape(suite_name)}</strong></span>
        <span class="meta-chip">Model: <strong>{model_chip}</strong></span>
        <span class="meta-chip">Git: <code>{html.escape(git_sha)}</code></span>
        <span class="meta-chip">Prompt Pack: <code>{html.escape(pack_sha)}</code></span>
        <span class="meta-chip">Created: {html.escape(created_at)}</span>
      </div>
      <table class="sum-tbl">
        <tr>
          <th>Group</th><th>N</th><th>compile@1</th><th>compile@3</th><th>0-warn</th>
          <th>budget</th><th>render</th><th>assert-all</th><th>assert-mean</th>
          <th>unex-free (info)</th><th>avg turns</th><th>USD</th>
        </tr>
        {"".join(sum_rows)}
      </table>
    </div>
  </details>
  <div class="nav-grp">
    <button type="button" id="focusBtn" class="active-mode"
            title="One card per screen">Focus</button>
    <button type="button" id="scrollBtn" title="Show all cards stacked">All</button>
    <button type="button" id="prevBtn" title="Previous task (Left Arrow)">◀ Prev</button>
    <select id="taskJump" aria-label="Jump to task">{"".join(jump_options_html)}</select>
    <button type="button" id="nextBtn" title="Next task (Right Arrow)">Next ▶</button>
    <button type="button" id="nextUnscoredBtn">Next Unscored</button>
  </div>
  <div class="filter-grp">
    <select id="catFilter" aria-label="Category filter">
      <option value="all">All cats</option>
      <option value="param_edit">param_edit</option>
      <option value="struct_edit">struct_edit</option>
      <option value="generation">generation</option>
    </select>
    <select id="statusFilter" aria-label="Status filter">
      <option value="all">All status</option>
      <option value="pass">Passed All</option>
      <option value="fail">Failed</option>
      <option value="unscored">Unscored</option>
    </select>
  </div>
  <span class="stats-live" id="liveStats">Scored: 0 / {total_tasks}</span>
  <div class="io-grp">
    <button type="button" class="primary" id="exportBtn">Export human_scores.json</button>
    <button type="button" id="importBtn">Import JSON</button>
    <input type="file" id="importFile" accept=".json,application/json" style="display:none">
  </div>
</div>

<main id="cardsRoot">
{"".join(cards_html)}
<div id="emptyState" class="empty-state" style="display:none">
  No tasks match the active filter.
</div>
</main>

<div id="lightbox" class="lightbox" aria-hidden="true">
  <img id="lightboxImg" src="" alt="Zoomed contact sheet">
</div>

<script id="bench-meta" type="application/json">{meta_blob}</script>
<script>
(() => {{
  const meta = JSON.parse(document.getElementById("bench-meta").textContent);
  const storageKey = meta.storage_key;
  const cards = Array.from(document.querySelectorAll(".task-card"));
  const jumpSel = document.getElementById("taskJump");
  const lightbox = document.getElementById("lightbox");
  const lightboxImg = document.getElementById("lightboxImg");
  let focusMode = true;
  let activeTaskId = meta.task_ids[0] || null;
  let state = {{}};
  try {{
    state = JSON.parse(localStorage.getItem(storageKey) || "{{}}");
  }} catch {{
    state = {{}};
  }}

  function saveState() {{
    try {{ localStorage.setItem(storageKey, JSON.stringify(state)); }} catch {{}}
    updateStats();
  }}

  function isScored(tid) {{
    const r = state[tid];
    return Boolean(
      r && r.botanical_plausibility && r.instruction_fidelity && r.fullness_and_organs
    );
  }}

  function cardMatchesFilter(card) {{
    const cat = document.getElementById("catFilter").value;
    const st = document.getElementById("statusFilter").value;
    const cOk = (cat === "all" || card.dataset.cat === cat);
    const passed = card.dataset.pass === "1";
    const scored = isScored(card.dataset.task);
    let sOk = true;
    if (st === "pass") sOk = passed;
    else if (st === "fail") sOk = !passed;
    else if (st === "unscored") sOk = !scored;
    return cOk && sOk;
  }}

  function updateStats() {{
    let scored = 0;
    const sums = {{ botanical_plausibility: 0, instruction_fidelity: 0, fullness_and_organs: 0 }};
    for (const tid of meta.task_ids) {{
      if (isScored(tid)) {{
        scored++;
        sums.botanical_plausibility += state[tid].botanical_plausibility;
        sums.instruction_fidelity += state[tid].instruction_fidelity;
        sums.fullness_and_organs += state[tid].fullness_and_organs;
      }}
    }}
    const avg = (k) => scored ? (sums[k] / scored).toFixed(2) : "-";
    document.getElementById("liveStats").textContent =
      `Scored: ${{scored}}/${{meta.task_ids.length}} | ` +
      `Plaus=${{avg("botanical_plausibility")}} Fid=${{avg("instruction_fidelity")}} ` +
      `3D=${{avg("fullness_and_organs")}}`;
    document.querySelectorAll(".scored-badge").forEach(el => {{
      const tid = el.dataset.scoredFor;
      if (isScored(tid)) {{
        const r = state[tid];
        el.textContent = (
          `★ ${{r.botanical_plausibility}}/` +
          `${{r.instruction_fidelity}}/${{r.fullness_and_organs}}`
        );
      }} else {{
        el.textContent = "";
      }}
    }});
    Array.from(jumpSel.options).forEach(opt => {{
      const tid = opt.value;
      const idx = opt.dataset.idx;
      const suffix = isScored(tid) ? " ★" : "";
      opt.textContent = `[${{idx}}/${{meta.task_ids.length}}] ${{tid}}${{suffix}}`;
    }});
  }}

  function renderCards({{ keepCurrent = false }} = {{}}) {{
    const matching = cards.filter(cardMatchesFilter);
    const matchingIds = matching.map(c => c.dataset.task);
    document.getElementById("focusBtn").classList.toggle("active-mode", focusMode);
    document.getElementById("scrollBtn").classList.toggle("active-mode", !focusMode);

    if (focusMode) {{
      if (!keepCurrent || !matchingIds.includes(activeTaskId)) {{
        if (!matchingIds.includes(activeTaskId)) {{
          activeTaskId = matchingIds[0] || null;
        }}
      }}
      cards.forEach(card => {{
        const show = (
          card.dataset.task === activeTaskId
          && (keepCurrent || matchingIds.includes(activeTaskId))
        );
        card.style.display = show ? "" : "none";
      }});
      document.getElementById("emptyState").style.display =
        (activeTaskId === null) ? "" : "none";
      if (activeTaskId) jumpSel.value = activeTaskId;
      const pos = matchingIds.indexOf(activeTaskId);
      document.getElementById("prevBtn").disabled = (pos <= 0);
      document.getElementById("nextBtn").disabled = (pos < 0 || pos >= matchingIds.length - 1);
    }} else {{
      cards.forEach(card => {{
        card.style.display = cardMatchesFilter(card) ? "" : "none";
      }});
      document.getElementById("emptyState").style.display = matching.length ? "none" : "";
      document.getElementById("prevBtn").disabled = true;
      document.getElementById("nextBtn").disabled = true;
    }}
  }}

  function syncUI() {{
    document.querySelectorAll(".rubric-row").forEach(row => {{
      const tid = row.dataset.task, axis = row.dataset.axis;
      const val = (state[tid] || {{}})[axis];
      row.querySelectorAll(".score-btn").forEach(btn => {{
        btn.classList.toggle("active", Number(btn.dataset.val) === val);
      }});
    }});
    document.querySelectorAll(".rubric-note").forEach(inp => {{
      inp.value = (state[inp.dataset.task] || {{}}).notes || "";
    }});
    updateStats();
  }}

  function stepFocus(delta) {{
    if (!focusMode) {{
      focusMode = true;
    }}
    const matchingIds = cards.filter(cardMatchesFilter).map(c => c.dataset.task);
    if (!matchingIds.length) return;
    const cur = matchingIds.indexOf(activeTaskId);
    const nxt = cur < 0 ? 0 : Math.max(0, Math.min(matchingIds.length - 1, cur + delta));
    activeTaskId = matchingIds[nxt];
    renderCards();
    window.scrollTo(0, 0);
  }}

  document.querySelectorAll(".score-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      const row = btn.closest(".rubric-row");
      const tid = row.dataset.task, axis = row.dataset.axis;
      state[tid] = state[tid] || {{}};
      state[tid][axis] = Number(btn.dataset.val);
      saveState();
      syncUI();
      renderCards({{ keepCurrent: true }});
    }});
  }});

  document.querySelectorAll(".rubric-note").forEach(inp => {{
    inp.addEventListener("input", () => {{
      const tid = inp.dataset.task;
      state[tid] = state[tid] || {{}};
      state[tid].notes = inp.value;
      saveState();
    }});
  }});

  document.getElementById("focusBtn").addEventListener("click", () => {{
    focusMode = true;
    renderCards();
    window.scrollTo(0, 0);
  }});
  document.getElementById("scrollBtn").addEventListener("click", () => {{
    focusMode = false;
    renderCards();
  }});
  document.getElementById("prevBtn").addEventListener("click", () => stepFocus(-1));
  document.getElementById("nextBtn").addEventListener("click", () => stepFocus(1));
  document.getElementById("nextUnscoredBtn").addEventListener("click", () => {{
    const allIds = meta.task_ids;
    const startIdx = Math.max(0, allIds.indexOf(activeTaskId));
    for (let offset = 1; offset <= allIds.length; offset++) {{
      const cand = allIds[(startIdx + offset) % allIds.length];
      if (!isScored(cand)) {{
        focusMode = true;
        activeTaskId = cand;
        document.getElementById("catFilter").value = "all";
        document.getElementById("statusFilter").value = "all";
        renderCards();
        window.scrollTo(0, 0);
        return;
      }}
    }}
  }});
  jumpSel.addEventListener("change", () => {{
    activeTaskId = jumpSel.value;
    focusMode = true;
    document.getElementById("catFilter").value = "all";
    document.getElementById("statusFilter").value = "all";
    renderCards();
    window.scrollTo(0, 0);
  }});

  document.getElementById("catFilter").addEventListener("change", () => renderCards());
  document.getElementById("statusFilter").addEventListener("change", () => renderCards());

  document.querySelectorAll("img.zoomable").forEach(img => {{
    img.addEventListener("click", () => {{
      lightboxImg.src = img.src;
      lightbox.classList.add("open");
      lightbox.setAttribute("aria-hidden", "false");
    }});
  }});
  lightbox.addEventListener("click", () => {{
    lightbox.classList.remove("open");
    lightbox.setAttribute("aria-hidden", "true");
  }});

  document.addEventListener("keydown", (ev) => {{
    if (ev.key === "Escape" && lightbox.classList.contains("open")) {{
      lightbox.classList.remove("open");
      lightbox.setAttribute("aria-hidden", "true");
      return;
    }}
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (ev.key === "ArrowLeft") stepFocus(-1);
    else if (ev.key === "ArrowRight") stepFocus(1);
  }});

  document.getElementById("exportBtn").addEventListener("click", () => {{
    const payload = {{
      schema_version: 1,
      exported_at_utc: new Date().toISOString(),
      suite: meta.suite,
      model: meta.model,
      provider: meta.provider,
      git_sha: meta.git_sha,
      prompt_pack_sha256: meta.prompt_pack_sha256,
      benchmark_sha256: meta.benchmark_sha256,
      scores: state
    }};
    const payloadText = JSON.stringify(payload, null, 2) + "\\n";
    const blob = new Blob([payloadText], {{ type: "application/json" }});
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "human_scores.json";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }});

  document.getElementById("importBtn").addEventListener("click", () => {{
    document.getElementById("importFile").click();
  }});

  document.getElementById("importFile").addEventListener("change", (ev) => {{
    const file = ev.target.files[0];
    if (!file) return;
    file.text().then(txt => {{
      const parsed = JSON.parse(txt);
      state = parsed.scores && typeof parsed.scores === "object" ? parsed.scores : parsed;
      saveState();
      syncUI();
      renderCards();
    }}).catch(err => alert("Failed to import JSON: " + err));
  }});

  syncUI();
  renderCards();
}})();
</script>
</body>
</html>
"""
    target = (resolved_dir / "gallery.html") if out_path is None else Path(out_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(doc, encoding="utf-8", newline="\n")
    return target


__all__ = [
    "generate_bench_gallery",
]
