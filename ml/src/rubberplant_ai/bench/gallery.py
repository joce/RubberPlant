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

    cards_html: list[str] = []
    for t in tasks:
        tid = str(t["task_id"])
        cat = str(t["category"])
        passed_all = bool(t.get("constraint_pass_all"))
        status_cls = "pass" if passed_all else "fail"
        tid_esc = html.escape(tid)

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
                '<div class="img-box"><div class="img-lbl">Starter (2x2)</div>'
                f'<img src="{starter_src_img}" alt="{tid_esc} starter" loading="lazy"></div>'
            )
        if final_src_img:
            imgs_html.append(
                '<div class="img-box"><div class="img-lbl">Final (2x2)</div>'
                f'<img src="{final_src_img}" alt="{tid_esc} final" loading="lazy"></div>'
            )
        else:
            imgs_html.append(
                '<div class="img-box empty-img"><div class="img-lbl">Final (2x2)</div>'
                '<div class="no-img">No valid render produced</div></div>'
            )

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
            f"<details><summary>Final `.rp` ({len(final_rp.splitlines())} lines)</summary>"
            f'<pre class="code-box">{html.escape(final_rp)}</pre></details>'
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
                ("botanical_plausibility", "1. Botanical Plausibility"),
                ("instruction_fidelity", "2. Instruction / Edit Fidelity"),
                ("fullness_and_organs", "3. 3D Fullness & Organs"),
            )
        )

        asserts_join = "".join(assert_items)
        cards_html.append(
            f'<article class="task-card {status_cls}" data-task="{tid_esc}" '
            f'data-cat="{html.escape(cat)}" data-pass="{1 if passed_all else 0}">'
            f'<header class="card-head"><div><h3>{tid_esc}</h3>'
            f'<span class="cat-badge">{html.escape(cat)}</span> '
            f'<span class="status-badge">{html.escape(str(t.get("final_status", "")))}</span>'
            f'</div><div class="pills">{pills}</div></header>'
            f'<p class="instr">{html.escape(str(t.get("instruction", "")))}</p>'
            f'<div class="media-grid">{"".join(imgs_html)}</div>'
            f'<div class="details-grid"><div><h4>Assertions</h4>'
            f'<ul class="assert-list">{asserts_join}</ul>{diag_block}</div>'
            f"<div><h4>Morphology</h4>{delta_tbl}</div></div>"
            f'<div class="rubric-box"><h4>Visual Rubric (1-5)</h4>{rubric_html}'
            f'<input type="text" class="rubric-note" data-task="{tid_esc}" '
            f'placeholder="Optional reviewer note..."></div>'
            f"{rp_block}</article>"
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

    title_text = f"{html.escape(suite_name)} / {html.escape(model_name)}"
    model_chip = f"{html.escape(provider_name)}:{html.escape(model_name)}"
    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>RubberPlant Benchmark Gallery — {title_text}</title>
<style>
:root {{
  --bg:#12161d; --card:#1b212c; --border:#2b3445;
  --fg:#e8edf5; --muted:#9aa5b8; --ok:#2f9e66; --fail:#d64545; --info:#3b82f6;
}}
* {{ box-sizing:border-box; }}
body {{
  margin:0; padding:24px; background:var(--bg); color:var(--fg);
  font-family:system-ui,-apple-system,sans-serif; line-height:1.45;
}}
h1,h2,h3,h4 {{ margin:0 0 8px 0; }}
.meta-bar {{
  display:flex; flex-wrap:wrap; gap:8px; margin:8px 0 16px 0;
  font-size:13px; color:var(--muted);
}}
.meta-chip {{
  background:var(--card); border:1px solid var(--border);
  border-radius:6px; padding:4px 10px;
}}
.sum-tbl, .metrics-tbl {{
  width:100%; border-collapse:collapse; font-size:13px;
  margin-bottom:16px; background:var(--card);
}}
.sum-tbl th, .sum-tbl td, .metrics-tbl th, .metrics-tbl td {{
  border:1px solid var(--border); padding:6px 8px; text-align:left;
}}
.sum-tbl th, .metrics-tbl th {{ background:#222a38; color:#cbd5e1; }}
.toolbar {{
  position:sticky; top:0; z-index:10; background:#161b24;
  border:1px solid var(--border); border-radius:8px; padding:10px 14px;
  margin-bottom:18px; display:flex; flex-wrap:wrap; gap:10px; align-items:center;
}}
.toolbar select, .toolbar button {{
  background:#222a38; color:var(--fg); border:1px solid #39445a;
  border-radius:6px; padding:6px 10px; cursor:pointer; font-size:13px;
}}
.toolbar button.primary {{ background:#2563eb; border-color:#3b82f6; }}
.stats-live {{ margin-left:auto; font-size:13px; color:#cbd5e1; }}
.task-card {{
  background:var(--card); border:1px solid var(--border);
  border-left:4px solid var(--ok); border-radius:8px; padding:14px; margin-bottom:18px;
}}
.task-card.fail {{ border-left-color:var(--fail); }}
.card-head {{
  display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px; align-items:center;
}}
.cat-badge, .status-badge {{
  font-size:11px; padding:2px 7px; border-radius:4px;
  background:#2a3447; text-transform:uppercase;
}}
.pills {{ display:flex; flex-wrap:wrap; gap:5px; }}
.pill {{ font-size:11px; padding:2px 7px; border-radius:999px; font-weight:600; }}
.pill-ok {{ background:rgba(47,158,102,0.2); color:#6ee7b7; border:1px solid #2f9e66; }}
.pill-fail {{ background:rgba(214,69,69,0.2); color:#fca5a5; border:1px solid #d64545; }}
.pill-info {{ background:rgba(59,130,246,0.18); color:#93c5fd; border:1px solid #3b82f6; }}
.instr {{ margin:10px 0; padding:8px 10px; background:#151a23; border-radius:6px; font-size:14px; }}
.media-grid {{
  display:grid; grid-template-columns:repeat(auto-fit, minmax(280px, 1fr));
  gap:12px; margin-bottom:12px;
}}
.img-box {{ background:#0e1218; border:1px solid var(--border); border-radius:6px; padding:8px; }}
.img-lbl {{ font-size:12px; color:var(--muted); margin-bottom:6px; }}
.img-box img {{ width:100%; height:auto; display:block; border-radius:4px; }}
.no-img {{ padding:48px 12px; text-align:center; color:#fca5a5; }}
.details-grid {{ display:grid; grid-template-columns:1.2fr 1fr; gap:14px; margin-bottom:12px; }}
@media (max-width: 900px) {{ .details-grid {{ grid-template-columns:1fr; }} }}
.assert-list {{ list-style:none; padding:0; margin:0; font-size:13px; }}
.assert-list li {{ margin-bottom:6px; }}
.a-ok {{ color:#6ee7b7; font-weight:700; }}
.a-fail {{ color:#fca5a5; font-weight:700; }}
.role-tag {{
  font-size:10px; padding:1px 5px; border-radius:3px;
  text-transform:uppercase; margin:0 4px;
}}
.role-target {{ background:#1e3a8a; color:#bfdbfe; }}
.role-preservation {{ background:#3f3f46; color:#e4e4e7; }}
.rubric-box {{
  background:#151a23; border:1px solid var(--border);
  border-radius:6px; padding:10px; margin-bottom:10px;
}}
.rubric-row {{
  display:flex; flex-wrap:wrap; align-items:center;
  justify-content:space-between; gap:8px; margin:6px 0;
}}
.axis-lbl {{ font-size:13px; }}
.score-btns {{ display:flex; gap:6px; }}
.score-btn {{
  width:30px; height:28px; border:1px solid #3c485e; border-radius:5px;
  background:#222a38; color:var(--fg); cursor:pointer; font-weight:600;
}}
.score-btn.active {{ background:#2563eb; border-color:#60a5fa; color:#fff; }}
.rubric-note {{
  width:100%; margin-top:6px; padding:6px 8px; background:#1b212c;
  color:var(--fg); border:1px solid var(--border); border-radius:5px; font-size:13px;
}}
.code-box {{
  background:#0d1117; border:1px solid var(--border);
  border-radius:6px; padding:10px; overflow-x:auto; font-size:12px;
}}
.err-box {{ border-color:#d64545; color:#fca5a5; }}
</style>
</head>
<body>
<h1>RubberPlant Benchmark Gallery</h1>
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

<div class="toolbar">
  <label>Category:
    <select id="catFilter">
      <option value="all">All</option>
      <option value="param_edit">param_edit</option>
      <option value="struct_edit">struct_edit</option>
      <option value="generation">generation</option>
    </select>
  </label>
  <label>Status:
    <select id="statusFilter">
      <option value="all">All</option>
      <option value="pass">Passed All</option>
      <option value="fail">Failed</option>
      <option value="unscored">Unscored</option>
    </select>
  </label>
  <button type="button" class="primary" id="exportBtn">Export human_scores.json</button>
  <button type="button" id="importBtn">Import JSON</button>
  <input type="file" id="importFile" accept=".json,application/json" style="display:none">
  <span class="stats-live" id="liveStats">Scored: 0 / {len(tasks)}</span>
</div>

<main id="cardsRoot">
{"".join(cards_html)}
</main>

<script id="bench-meta" type="application/json">{meta_blob}</script>
<script>
(() => {{
  const meta = JSON.parse(document.getElementById("bench-meta").textContent);
  const storageKey = meta.storage_key;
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
    return r && r.botanical_plausibility && r.instruction_fidelity && r.fullness_and_organs;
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
      `Scored: ${{scored}} / ${{meta.task_ids.length}} | ` +
      `Means: Plaus=${{avg("botanical_plausibility")}}, ` +
      `Fid=${{avg("instruction_fidelity")}}, 3D=${{avg("fullness_and_organs")}}`;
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

  document.querySelectorAll(".score-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      const row = btn.closest(".rubric-row");
      const tid = row.dataset.task, axis = row.dataset.axis;
      state[tid] = state[tid] || {{}};
      state[tid][axis] = Number(btn.dataset.val);
      saveState();
      syncUI();
      applyFilters();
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

  function applyFilters() {{
    const cat = document.getElementById("catFilter").value;
    const st = document.getElementById("statusFilter").value;
    document.querySelectorAll(".task-card").forEach(card => {{
      const cOk = (cat === "all" || card.dataset.cat === cat);
      const passed = card.dataset.pass === "1";
      const scored = isScored(card.dataset.task);
      let sOk = true;
      if (st === "pass") sOk = passed;
      else if (st === "fail") sOk = !passed;
      else if (st === "unscored") sOk = !scored;
      card.style.display = (cOk && sOk) ? "" : "none";
    }});
  }}

  document.getElementById("catFilter").addEventListener("change", applyFilters);
  document.getElementById("statusFilter").addEventListener("change", applyFilters);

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
      applyFilters();
    }}).catch(err => alert("Failed to import JSON: " + err));
  }});

  syncUI();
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
