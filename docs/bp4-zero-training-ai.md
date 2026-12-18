# Zero-Training Agent Loop, Seed Corpus, Benchmark & Hybrid Image Fitter (BP.4)

Status: **implemented** (`#48`–`#58`, closed out with `benchmarks/v2/` in [`bp4-benchmark-v2.md`](bp4-benchmark-v2.md) and [`bp4-v2-baseline-report.md`](bp4-v2-baseline-report.md); Phase 4 of [`battle-plan.md`](battle-plan.md), following `BP.1`–`BP.3.5` and `#47` `batch --json` NDJSON protocol).

This document specifies **BP.4**:
1. **Isolated Python (`uv`) harness & CI boundary** (`ml/`, `corpus/`, `benchmarks/v1/`), decoupled from `src/` F# Native AOT builds,
2. **Persistent `batch --json` worker bridge** over Native AOT `rubberplant` and `rubberplant-viewer` (in-process LF `stdout`/`stderr` capture, inline `"source"` + `"base_dir"`, `"inline_png": true` → `"png_base64"`, wall-clock timeouts, parallel pool),
3. **Provider-agnostic LLM / VLM client** (`gemini`, `openai_compat`, optional `anthropic`, `MockModelClient`), supporting frontier Gemini 4 baselines and future local 4B–8B models,
4. **Agentic Editor & Generator loop (`4A`)** with a compact prompt pack, fenced `.rp` output extraction, and bounded 3-call visual/diagnostic feedback,
5. **Frozen 45-task evaluation benchmark (`4A`, reused in `BP.5`)** with deterministic automated checks, a 3-axis visual rubric, and a 9-task `smoke` subset,
6. **66-family botanical seed corpus (`4B`)** with a locked stratified `44 train / 11 val / 11 test` split (`corpus/manifest.json`) for `BP.5`,
7. **Hybrid Image → L-System fitter (`4C`)** combining VLM family proposal with parallel `pycma` CMA-ES optimization over `rubberplant-viewer` silhouettes.

---

## 1. Scope, Repository Layout & Pure-Core Boundary

### 1.1 Scope

| In BP.4 | Deferred to BP.5 / `v1.0` |
|---|---|
| `ml/` Python `uv` package (`pyproject.toml` + `uv.lock`) with lightweight inference/optimization deps | Heavy ML training deps (`torch`, `transformers`, `peft`, `trl`, `datasets`) in optional `[train]` group |
| Persistent NDJSON `batch --json` worker bridge & parallel pool | `RubberPlant.Synth` F# AST pretty-printer & structural mutator |
| Provider-agnostic `httpx` REST client (`gemini`, `openai_compat`, optional `anthropic`, `MockModelClient`) | Running local 4B–8B quantized baselines & SFT/GRPO LoRA training |
| 3-call agentic `.rp` editor & generator (`4A`) + JSONL trajectory logs | Multi-turn RL rollouts (GRPO / RLVR) over Native AOT `linux-x64` |
| Frozen 45-task benchmark (`benchmarks/v1/`) + baseline runs (`gemini-4-neon`, `gemini-4-hydrogen` / `gemini-3.5-flash-lite`) | Evaluating Model v1 checkpoints on `benchmarks/v1/` & held-out `test` split |
| 66 distinct plant archetypes (`corpus/archetypes/*.rp`) + locked `44/11/11` split (`corpus/manifest.json`) | Expanding `train` families further if Model v1 shows template memorization |
| Hybrid VLM + parallel `pycma` CMA-ES silhouette fitter (`4C`) on `test` synthetic renders & real silhouettes | Imperative scripting (`Head : { ... }`) and full open L-systems / space colonization |

### 1.2 Directory Layout

Keeping ML assets in dedicated top-level `ml/`, `corpus/`, and `benchmarks/` directories avoids polluting `examples/` (which is swept byte-for-byte by [`check-goldens.sh`](../scripts/check-goldens.sh) and [`validate-examples.sh`](../scripts/validate-examples.sh)) and allows both Python (`BP.4`) and F# `RubberPlant.Synth` (`BP.5`) to consume the corpus and benchmark cleanly:

```text
RubberPlant/
├── src/                                  # F# Core, Backends, Cli, Viewer (unchanged by BP.4)
├── examples/                             # ABOP reference figures + byte-exact regression goldens
│   └── surfaces/                         # Predefined .s bicubic Bézier surface assets
├── corpus/                               # BP.4B / BP.5 language-neutral botanical seed library
│   ├── manifest.json                     # Authoritative catalog, locked 44/11/11 split, let bounds
│   └── archetypes/
│       └── <family_id>.rp                # 66 flat, pure, idiomatic .rp grammar families
├── benchmarks/
│   └── v1/                               # Frozen evaluation suite shared across BP.4 and BP.5
│       ├── tasks.json                    # 45 frozen tasks (15 param edit, 15 struct edit, 15 gen)
│       ├── smoke.json                    # 9 separate dev tasks (val-split + dev_fixtures/)
│       ├── fixtures/                     # Benchmark-only starter .rp files for tasks.json
│       ├── dev_fixtures/                 # Separate dev starter .rp files for smoke.json
│       ├── rubric.md                     # 3-axis 1-5 visual grading rubric
│       └── baselines/                    # Committed compact JSON/MD baseline summary scores
└── ml/                                   # Isolated uv Python project (Python >= 3.12)
    ├── pyproject.toml                    # Core deps: httpx, numpy, scipy, pillow, cma, pydantic
    ├── uv.lock
    ├── src/
    │   └── rubberplant_ai/
    │       ├── bridge/                   # CliWorker, ViewerWorker, WorkerPool over batch --json
    │       ├── clients/                  # ModelClient protocol + gemini / openai_compat / mock
    │       ├── agent/                    # Prompt pack, fenced .rp extractor, 3-turn loop, traces
    │       ├── corpus/                   # Manifest schema, .rp let-sync & parameter-box validator
    │       ├── bench/                    # Benchmark runner, deterministic assertions, HTML gallery
    │       ├── cmaes/                    # Silhouette framing, EDT/ms-IoU loss, pycma fitter
    │       └── cli.py                    # `uv run rp-ai ...` entrypoints
    └── tests/                            # Offline unit + Mesa/batch integration tests
```

- **Flat `corpus/archetypes/*.rp`:** Guarantees unique `<family_id>` filenames by construction and keeps every archetype 100% self-contained pure `.rp` (zero external `.s` includes; `.s` surface assets remain strictly in [`examples/surfaces/`](../examples/surfaces/) for ABOP compatibility).
- **Gitignored ephemeral artifacts:** `ml/.venv/`, `ml/runs/`, `benchmarks/v1/runs/`, `out/` (Native AOT build outputs), and `.pytest_cache/` stay untracked in `.gitignore`.
- **All Python invocations use `uv`:** (`uv sync`, `uv run pytest`, `uv run ruff check`, `uv run rp-ai ...`)—never bare `python` or `pip`.

### 1.3 Architecture & CI Boundary

```mermaid
flowchart LR
    CLI["rp-ai CLI / Runner"] --> Agent["Agent Loop & Bench (4A)"]
    CLI --> Fitter["VLM + CMA-ES Fitter (4C)"]
    Agent --> Client["ModelClient (Gemini 4 / OpenAI-Compat / Mock)"]
    Fitter --> Client
    Agent --> Pool["WorkerPool (batch --json NDJSON)"]
    Fitter --> Pool
    Pool --> RP["Native AOT rubberplant batch --json"]
    Pool --> RPV["Native AOT rubberplant-viewer batch --json"]
    Corpus["corpus/ (66 families + manifest.json)"] --> Fitter
    Corpus --> Bench["benchmarks/v1/ (45 frozen tasks)"]
    Bench --> Agent
```

- **Zero F# regressions:** Existing `Core`, `Backends`, `Cli`, `Viewer`, goldens, Windows Native AOT, and Khronos glTF jobs in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) stay intact.
- **Additive `python` CI job:** Runs `uv sync --frozen --project ml`, `uv run --project ml ruff check`, `uv run --project ml pytest` (offline unit tests via `MockModelClient`, plus live `rubberplant batch --json` and `rubberplant-viewer batch --json` integration tests under `xvfb-run` + Mesa), and the ~1-second `corpus/` validation gate (enabled unconditionally once PR 4 lands `corpus/manifest.json`, or guarded on its presence in PR 2).

---

## 2. Persistent `batch --json` Worker Bridge (`ml/src/rubberplant_ai/bridge/`)

Built directly on `#47` ([`core-hardening.md` §4.1](core-hardening.md#41-machine-ndjson-mode-rubberplant-batch---json) and [`viewer.md` §6.3](viewer.md#machine-ndjson-mode-rubberplant-viewer-batch---json)), eliminating OS pipe deadlocks, `stderr` ordering races, `.rp` source rewriting, and temporary-file SSD churn during CMA-ES.

### 2.1 Binary Discovery & NDJSON Protocol

1. **Resolution order:**
   - Explicit override via `RUBBERPLANT_CLI` / `RUBBERPLANT_VIEWER` environment variables (or constructor arguments),
   - Prebuilt local Native AOT binaries at `out/aot/rubberplant(.exe)` and `out/aot-viewer/rubberplant-viewer(.exe)` (with a convenience `uv run rp-ai build-aot` command),
   - Fallback to Release managed builds via `dotnet src/RubberPlant.Cli/bin/Release/net10.0/rubberplant.dll` and `rubberplant-viewer.dll`.
2. **Protocol contract:**
   - Spawns `rubberplant batch --json` or `rubberplant-viewer batch --json` with UTF-8 pipes (`stdin`, `stdout`, plus a bounded background drain buffer on process `stderr` so pre-loop startup/Mesa/GL init failures are surfaced in `WorkerCrashedError` rather than lost; per-command `stdout` and `stderr` are captured in-process and returned as LF strings inside the JSON response).
   - Writes one single-line UTF-8 JSON object + `\n` per request and reads one single-line UTF-8 JSON object from `stdout`.
   - Inline `.rp` text is sent via `"source"` alongside `"base_dir"` so relative `include Name = "surfaces/leaf.s";` directives resolve identically from memory with exact `<inline>(line,col)` diagnostics.
   - `rubberplant-viewer` renders (`snapshot`, `contact-sheet`, `silhouette`) use `"inline_png": true` to return `"png_base64"` directly in RAM during CMA-ES, or positional output paths when saving PNG artifacts for visual inspection / benchmark galleries.

### 2.2 Process Lifecycle, Timeouts & Parallel Pools

- **Per-worker reader thread + bounded `queue.Queue`:** A dedicated daemon thread reads lines from `worker.stdout` into a queue so `worker.request(payload, timeout_s)` enforces strict wall-clock timeouts (`5.0 s` default for CLI, `15.0 s` for viewer contact sheets, `3.0 s` for CMA-ES silhouettes).
- **Crash & timeout recovery:**
  - On timeout, unexpected EOF, or malformed response, terminate/kill the subprocess immediately (`proc.kill()`, `proc.wait()`), reset session state, and lazily respawn on the next request.
  - Bound consecutive crash respawns to `max_restarts = 2` per logical call (raising `WorkerCrashedError` with captured process `stderr` if an underlying binary cannot start, e.g., missing OpenGL driver).
  - Clean shutdown sends `{"cmd":"quit"}` before `wait(timeout=2.0)` and escalates to `terminate()` only if needed.
- **Parallel pool sizing (RTX 4070 Laptop, 8 GB VRAM / 64 GB RAM):**
  - `CliWorkerPool(max_workers)`: defaults to `min(os.cpu_count() // 2 or 2, 8)`.
  - `ViewerWorkerPool(max_workers)`: defaults to `4` (configurable `1..8`). Four headless OpenGL contexts rendering `256×256` silhouettes consume roughly 60–150 MB VRAM total, saturating CPU-side derivation/meshing while leaving plenty of VRAM headroom if local VLMs share the GPU later.
- **Default safety budgets (command-scoped):** Bridge helpers inject only the budget flags accepted by each command (`--max-modules 200000` on `derive`; `--max-modules 200000 --max-primitives 100000` on `stats`, `render`, and viewer `load`; neither on `check`, `contact-sheet`, or `silhouette`), and `--max-modules 150000 --max-primitives 80000` on CMA-ES `load` calls unless explicitly overridden.

---

## 3. Provider-Agnostic LLM / VLM Client (`ml/src/rubberplant_ai/clients/`)

### 3.1 Narrow Client Interface

```python
class ModelClient(Protocol):
    profile: ModelProfile
    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        seed: int | None = None,
        thinking_level: str | None = None,
    ) -> CompletionResult: ...
```

- `Message(role: Literal["system", "user", "assistant"], parts: list[TextPart | ImagePart])`, where `ImagePart` holds raw `bytes` (`image/png`) encoded cleanly per adapter.
- `CompletionResult` records `text: str`, `usage: Usage(input_tokens, output_tokens, cached_tokens)`, `latency_ms: float`, `model: str`, `finish_reason: str`, and optional `thinking: str | None` (stored separately in trajectory logs when returned).

### 3.2 Direct `httpx` Adapters & Model Profiles

Using thin direct `httpx` REST adapters (~100–140 lines each behind one shared retry/backoff policy for HTTP `429`/`5xx` and timeouts) avoids heavyweight, conflicting vendor SDK dependency trees:

| Adapter | Endpoints Covered | Auth / Config | Notes |
|---|---|---|---|
| `gemini` | Google GenAI REST (`generateContent`) | `GEMINI_API_KEY` | **Primary BP.4 cloud provider.** Maps `system` → `systemInstruction`, `ImagePart` → `inlineData` (`image/png`), `thinking_level` → `thinkingConfig.thinkingLevel`, extracts `usageMetadata` + cached tokens. |
| `openai_compat` | OpenAI, OpenRouter, **Ollama** (`http://localhost:11434/v1`), **`llama.cpp` `llama-server`** (`http://localhost:8080/v1`) | `OPENAI_API_KEY` (empty/optional for local) | Supports `image_url` data URIs (`base64`), `seed`, and `extra_body` (`num_ctx`, `enable_thinking` — default `false` on local Qwen vision turns to prevent thinking-token stalls). |
| `anthropic` *(optional)* | Anthropic Messages (`/v1/messages`) | `ANTHROPIC_API_KEY` | Lightweight optional adapter if ever needed for cross-provider spot checks. |
| `mock` | In-memory scripted responses | None | Deterministic fixture playback for offline CI tests. |

Model selection uses concise spec strings (`--model <provider>:<model>[@base_url]`):
- **Primary frontier baseline:** `gemini:gemini-4-neon` (`thinking_level="medium"`, estimated ~\$3–\$6 per full 45-task benchmark run, well under a \$10/run ceiling).
- **General-purpose / Free-tier companion:** `gemini:gemini-4-hydrogen` (~\$2–\$3.50 paid, or Free tier for rapid prototyping) and optional budget fast baseline `gemini:gemini-3.5-flash-lite` (~\$0.40–\$0.60).
- **Local 8 GB RTX 4070 readiness (deferred execution):** `ollama:qwen3.5:4b` or `llamacpp:qwen3-vl-4b@http://localhost:8080/v1` (and `ollama:gemma4:4b`) are supported out of the box via `openai_compat`; running local unfine-tuned baselines is deferred until local evaluation / BP.5.
- Every `ModelProfile` exposes `supports_vision: bool` and optional `pricing` metadata so the harness can compare text+`stats`-only models against vision+`stats` VLMs on the exact same benchmark tasks and log exact token/USD costs.

---

## 4. Agentic Editor & Generator Loop (`4A`, `ml/src/rubberplant_ai/agent/`)

### 4.1 Compact Prompt Pack (`ml/src/rubberplant_ai/agent/prompts/`)

Designed to fit comfortably inside ~3,600–4,000 tokens (safe for both cloud prompts and future 8K-context local 4B models):

1. **`.rp` Language Digest (~2,000 tokens):** Condensed from [`language.md`](language.md) and [`bp3.5-language-polish.md`](bp3.5-language-polish.md), emphasizing syntax structure and the highest-frequency pretrained-LLM errors:
   - Comments are nested `(* ... *)` only—**never** `//` (turtle roll!) or `#` (reserved error).
   - Adjacent letters form one multi-letter name (`FF` is one module, `F F` is two segments).
   - All keywords (`settings`, `let`, `fn`, `include`, `ignore`, `consider`, `axiom`, `as`, `when`, `else`, `weight`, `at`, `empty`), setting names, and built-ins are fully reserved and share one flat namespace with no shadowing.
   - Strict source-order prelude (`settings`/`let`/`fn`/`include`/`ignore`/`consider`/`axiom` before the first rule; `let`/`fn` see only earlier declarations; `fn` takes $\ge 1$ parameter and is non-recursive).
   - Empty string keyword is `empty` (`A -> empty;`, never `A -> ;`).
   - Expressions use `==`, `&&`, `||`, `!` (never `=`, `&`, `|`), all trig (`sin`, `cos`, `tan`, ...) is in **degrees**, and math helpers `clamp`, `lerp`, `smoothstep` follow exact domain bounds (`lo <= hi`, `edge0 < edge1`).
   - Turtle axes (`+Y` up, `+`/`-` yaw, `&`/`^` pitch, `\`/`/` roll, `$` roll-to-horizontal), 8-color palette `0..7`, `StartGC`/`EndGC`/`Contour*`/`ScaleContour`/`ContourSides`, `include` `.s` surfaces (`~Name`), and `?P(x, y, z)`/`?H(hx, hy, hz)` strict arity-3 rules.
2. **8 Curated Exemplars (~1,600 tokens):** Pulled **strictly from [`examples/`](../examples/)** (never `corpus/`, preventing any benchmark or BP.5 train/val/test leakage):
   - Monopodial `$` tree (`fig2-6a.rp`), tropism ternary tree (`fig2-8a.rp`), stochastic branching (`stochastic.rp`), `as` + polygon + `%` cut (`fig3-5-capsella.rp`), phyllotaxis + `.s` surfaces (`fig4-4-sunflower.rp`), pinched `!(0)` GC + `fn` curves (`organ-berry-cluster.rp`), `?P` crown-enveloped tree (`query-crown-tree.rp`), and `?P`/`?H` ground-aware weeping tree (`query-weeping-tree.rp`).
   - All `.s` surface includes in the prompt pack and in `from-scratch` generation tasks use `"surfaces/<name>.s"` resolved with `base_dir = "examples"`.

### 4.2 Exact Output Extraction

- **No JSON-escaped `.rp` output:** Small models frequently break JSON string escaping on multi-line rules and `include "..."` quotes. The prompt asks for optional brief reasoning followed by a single fenced ```` ```rp ```` block (or the bare sentinel `<ACCEPT/>` on refinement turns when satisfied).
- **Edit tasks emit the full edited `.rp` file:** Cleanly matches BP.5's `(source, instruction) -> edited_source` SFT target and eliminates line-number drift from unified diffs on 20–90 line files.
- **Deterministic extractor:** Strips UTF-8 BOM, normalizes `\r\n` → `\n`, prefers the last `rp` / `rubberplant` fenced block (or falls back to the sole untagged fenced block if exactly one fenced block is present); detects `<ACCEPT/>` only on `Critique` turns when no code block is emitted (returning `extract_error` if emitted on Turn 1 or a `Repair` turn). Extraction failure is recorded distinctly (`extract_error`) rather than silently reusing a prior turn.

### 4.3 Bounded 3-Call Feedback Loop

Budget limits per verification: `--max-modules 200000` on `derive`/`stats`/`load` and `--max-primitives 100000` on `stats`/`load`. A renderable model must pass `check` with 0 errors/warnings, emit $\ge 1$ primitive with non-zero bounding-box extent (`height > 0` or `crown_width > 0`), and render non-background pixels (catching zero-width `!(0) F(1)` non-GC stubs).

```text
Turn 1 (Draft)
  Model emits initial .rp ──► check ─► stats ─► viewer: load + 2x2 contact-sheet (768x768)
    │
    ├── [Compile/Runtime Error, Warning, Empty/Zero-Extent Geometry, or Extract Error]
    │     ──► Turn 2 (Repair): send exact RPxxxx diagnostics & stderr (<ACCEPT/> forbidden)
    │           ├── [Error/Warning/Empty/Extract Error] ──► Turn 3 (Final Repair) ─► Done
    │           └── [First Clean Render] ──► Turn 3 (First Visual Critique) ─► Done
    │
    └── [Clean Compile & Renderable Mesh]
          ──► Turn 2 (Critique): send compact stats summary (+ edit deltas,
                dead rules count==0) + 2x2 contact-sheet PNG (if supports_vision)
                ├── <ACCEPT/> ──► Done (2 calls)
                └── Refined .rp ──► check ─► stats ─► contact-sheet
                      ├── [Clean] ──► Done (2 calls)
                      └── [Error/Warning/Empty/Extract Error]
                            ──► Turn 3 (Final Repair) ─► Done (3 calls max)
```

- **Trajectory artifact:** Every run writes one JSONL record containing `task_id`, `model`, `turns[]` (`messages` text/image refs, raw model output, `thinking`, extracted `.rp`, `check`/`stats` results, diagnostics, PNG path, `usage`, `latency_ms`), `final_rp`, `final_stats`, and `final_status`.
- **Honest scoring vs. interactive convenience:** Benchmark evaluation (`4A` / `BP.5`) always scores the **final** turn (`final_rp`) so models cannot hide broken final edits behind earlier valid turns. An interactive CLI flag (`--best-valid`) may optionally return the last valid attempt during manual authoring.

---

## 5. Frozen Evaluation Benchmark Suite (`4A`, `benchmarks/v1/`, Reused in `BP.5`)

### 5.1 Task Composition & Zero-Leakage Rule

- **45 frozen tasks (`benchmarks/v1/tasks.json`, `"suite": "full"`, `"category"` enum: `"param_edit" | "struct_edit" | "generation"`):**
  - **15 parameter edits (`param_edit`):** e.g., wider/narrower crown at matching height, steeper droop / stronger gravity tropism, denser whorls/fronds, thicker trunk, deeper roots.
  - **15 structural edits (`struct_edit`):** e.g., convert deterministic branching to stochastic `weight`, add secondary lateral twigs, switch polygon leaves to `ContourCup` swept organs, add `?P` ground/crown pruning, add `fn` helpers or `as` rules.
  - **15 from-scratch generations (`generation`):** e.g., flat-topped acacia, sword fern, cascade bonsai below `y = 0`, fan palm crown, flowering azalea, bamboo stand, saguaro cactus, tulip bouquet, taproot system, `?P` clipped dome topiary, orchid raceme, baobab, fruiting trellis vine, windswept coastal pine, stochastic winter birch (distinct from the 8 prompt exemplars; executed with `base_dir = "examples"` so `.s` includes match prompt conventions).
- **Separate 9-task dev suite (`benchmarks/v1/smoke.json`, `"suite": "smoke"`):** 3 `param_edit`, 3 `struct_edit`, 3 `generation` drawn strictly from `corpus/` **`val`-split** families or `benchmarks/v1/dev_fixtures/`, kept completely separate from `tasks.json` so dev/prompt tuning never contaminates final evaluation (< \$1 on Gemini 4).
- **Strict BP.5 zero-leakage rule:** Every `tasks.json` edit starter comes **exclusively** from `corpus/` **`test`-split** families or dedicated fixtures under `benchmarks/v1/fixtures/`—never from `train`-split families, never from `val`-split families, never overlapping `smoke.json`, and never from the 8 `examples/` prompt exemplars. Automated by `uv run --project ml rp-ai bench-validate`.

### 5.2 Task & Assertion Schema (`benchmarks/v1/tasks.json`)

```json
{
  "version": 1,
  "suite": "full",
  "tasks": [
    {
      "id": "param_oak_wider_crown",
      "category": "param_edit",
      "starter_path": "benchmarks/v1/fixtures/bench_oak_starter.rp",
      "base_dir": "benchmarks/v1/fixtures",
      "instruction": "Widen the oak tree's crown by at least 35% (increasing visible lateral canopy breadth, not merely thin protruding tips) while keeping overall height within 20% of the starter.",
      "seed": 0,
      "assertions": [
        { "kind": "stats_ratio_vs_starter", "metric": "geometry.crown_width", "min_ratio": 1.35 },
        { "kind": "silhouette_width_ratio_vs_starter", "min_ratio": 1.25, "bands": [[0.30, 0.85]] },
        { "kind": "edit_preservation", "role": "preservation", "height_ratio": [0.80, 1.20], "trunk_order0_length_ratio": [0.75, 1.25] }
      ]
    }
  ]
}
```

Supported hardened deterministic assertion primitives (`ml/src/rubberplant_ai/bench/`):
- `stats_range` / `stats_ratio_vs_starter` / `stats_delta_vs_starter`: bounds and relative/signed starter deltas on any numeric `stats` path (including `.length`, `geometry.total_primitives`, `geometry.foliage_primitives`, `geometry.lean_magnitude`).
- `silhouette_width_ratio_vs_starter` / `silhouette_band_ratio`: renders starter and candidate silhouettes via `rubberplant-viewer` at a **shared fixed camera** (derived from starter framing, never re-fitting independently to zero-width `!(0)` spikes) and compares visible foreground width across canopy height bands (`p90 - p10` horizontal spread).
- `branch_order_growth`: verifies non-empty segment counts, segment lengths, and 3D lateral spread at new higher branching orders while requiring starter orders to retain their length (closing `[ [ ... ] ]` wrapper-bracket cheats).
- `edit_preservation` (`role: "preservation"`): verifies XZ origin anchoring and preserves starter height, crown width, trunk length, and organ/primitive counts so unrelated replacement plants fail.
- `query_boundary_response`: metamorphic behavioral test injecting `f(0)` vs `f(-shift)` / `f(+shift)` (for `?P` ground pruning) or lateral `+(90) f(shift) -(90)` (for `?P` crown pruning) at `axiom:` to confirm growth actually responds to the spatial boundary.
- `multi_seed_distinct`: runs across 6 fixed seeds (`0..5`), checks same-seed determinism, requires $\ge 2$ distinct outcomes (allowing valid 2-way stochastic grammars), and enforces meaningful geometric + visual silhouette deltas (blocking tiny random decorations).
- `source_contains_token`: uses a nesting-aware `(* ... *)` comment and string-literal stripper plus executed-rule/active-call analysis (`require_used = true`) to verify requested constructs (`?P`, `fn`, `weight`, `as`, `StartGC`, `ContourCup`, `ContourCircle`) are genuinely exercised.

### 5.3 Metrics, Manifests, Cost & Visual Grading Rubric

- **Stage-aware automated metrics (`summary.json`, `results.jsonl`, `run_manifest.json`):**
  - `compile@1` and `compile@3` (computed from per-turn `check_ok`, distinct from `stats_ok` and `render_ok`)
  - `zero_warning` (`RP03xx` warning count == 0 on final verified turn)
  - `budget_pass` (`stats` succeeds within `200k`/`100k` and emits $\ge 1$ primitive with finite, non-zero bbox extent)
  - `render_pass` (`render_ok` non-blank silhouette on final verified turn)
  - `constraint_pass_all` (fraction of tasks passing all assertions when `final_ok` is true) and `constraint_pass_mean`
  - `informational.unexercised_rules_free_rate` & `avg_unexercised_rules` (`count == 0` in `rule_firings`, recorded as informational telemetry rather than auto-failing valid dormant conditional rules)
  - `avg_turns`, `total_input_tokens`, `total_output_tokens`, `wall_time_s`, `estimated_usd`
  - Every run writes `run_manifest.json` capturing git SHA/dirty state, benchmark & prompt-pack SHA-256 hashes, model profile & generation settings, engine binary specs/seeds/budgets, and viewer render settings.
- **CLI & HTML visual rubric (`benchmarks/v1/rubric.md`):**
  - `uv run --project ml rp-ai bench --suite <smoke|full> --model <spec>` executes the benchmark holding exclusive `(CliWorker, ViewerWorker)` ownership per task and writes `run_manifest.json`, `results.jsonl`, `trajectories.jsonl`, `summary.json`, and `gallery.html`.
  - Each 2×2 contact sheet is scored 1–5 on three axes:
    1. **Botanical plausibility** (natural branching, taper, proportions, absence of floating disconnected parts or exploded spikes),
    2. **Instruction / edit fidelity** (visually matches the prompt or requested delta vs. starter contact sheet),
    3. **3D fullness & organ cleanliness** (convincing 3D spread across Front/Side/Iso/Top tiles, clean leaves/flowers/fruits).
  - `uv run --project ml rp-ai bench-gallery <run_dir>` regenerates the standalone static HTML gallery (starter vs. final 2×2 contact sheets, `stats` deltas, assertion badges, and 1–5 rating inputs exporting `human_scores.json`) for fast ~10-minute human review.
  - Optional `vlm_judge` mode scores the same 3 axes using a designated judge profile (strictly stored in separate `vlm_judge` fields and calibrated against human scores on a 15-task subset, never conflated with human ratings).
- **Estimated BP.4 baseline cost:** ~105 calls across 45 tasks (~0.5–0.7M input tokens, ~0.15–0.30M output tokens): ~\$3–\$6 with `gemini-4-neon`, ~\$2–\$3.50 with `gemini-4-hydrogen` (or Free tier), and ~\$0.40–\$0.60 with `gemini-3.5-flash-lite` (well within < \$10 per full run).

---

## 6. Seed Corpus & Locked Family-Split Schema (`4B`, `corpus/`)

### 6.1 66 Plant Families Across 11 Categories (`44 train / 11 val / 11 test`)

Every category contains **6 genuinely distinct `.rp` grammars** locked into a stratified **`4 train / 1 val / 1 test`** split (`split_version: 1`), giving equal per-category representation (1 of 11 families per category) in both `val` and `test`:

| # | Slug (`category`) | Display Name | Total | `train` | `val` | `test` | Representative Architectural Diversity |
|---|---|---|---:|---:|---:|---:|---|
| 1 | `conifers` | Conifers & columnar | 6 | 4 | 1 | 1 | Whorled spruce, layered cedar, narrow cypress, windswept pine, drooping larch, pyramidal fir |
| 2 | `broadleaf` | Broadleaf deciduous | 6 | 4 | 1 | 1 | Ternary oak, dichotomous birch, `?P` crown-enveloped maple, flat-top acacia, multi-stem alder, orchard tree |
| 3 | `weeping` | Weeping & cascading | 6 | 4 | 1 | 1 | `?P`/`?H` weeping willow, hanging ivy vine, arching fountain willow, weeping cherry, trailing jasmine, pergola wisteria |
| 4 | `shrubs` | Shrubs & hedges | 6 | 4 | 1 | 1 | Stochastic woody bush, `?P` clipped dome topiary, `?P` box hedge, zig-zag bramble, prostrate juniper, flowering azalea |
| 5 | `palms` | Palms, cycads & rosettes | 6 | 4 | 1 | 1 | Curved pinnate palm, `ContourV` fan palm, cycad crown, phyllotactic agave, dichotomous dragon tree, banana/strelitzia |
| 6 | `ferns` | Ferns & fronds | 6 | 4 | 1 | 1 | Arching sword fern, bipinnate bracken, coiled fiddlehead, tree fern, maidenhair fern, hart's-tongue rosette |
| 7 | `grasses` | Grasses, sedges & reeds | 6 | 4 | 1 | 1 | Ornamental grass tuft, whorled bamboo culm, pinched-GC cattail reed, drooping wheat ear, tussock sedge, papyrus umbel |
| 8 | `flowers` | Flowering plants | 6 | 4 | 1 | 1 | Swept-petal bell raceme, phyllotactic daisy capitulum, `ContourCup` tulip cluster, zygomorphic orchid stem, lupine flower spike, compound umbel wildflower |
| 9 | `fruiting_herbs` | Fruiting herbaceous plants | 6 | 4 | 1 | 1 | Pinched-GC berry bush, pinched legume/pea pod vine, fruiting tomato/pepper shoot, strawberry runner with berries, clustered currant/nightshade herb, trailing gourd/squash vine |
| 10 | `roots` | Root systems | 6 | 4 | 1 | 1 | `?P` deep taproot, shallow fibrous root mat, buttress surface roots, branching rhizome, tuberous rootstock, aerial prop roots |
| 11 | `bonsai_desert` | Bonsai, gnarled & desert | 6 | 4 | 1 | 1 | Windswept bonsai, cascade bonsai (`y < 0`), `StartGC` saguaro cactus, opuntia pads, `fn`-tapered baobab, gnarled coastal olive |
| **Total** | | | **66** | **44** | **11** | **11** | |

- **Split immutability rule (`BP.4` → `BP.5`):** `val` and `test` family IDs never move to `train`. `val` is used for CMA-ES loss calibration (`BP.4C`) and checkpoint/hyperparameter selection (`BP.5`); `test` is strictly held out for final reporting. Any future `BP.5` expansion only appends new `train` families.

### 6.2 Authoring Standards & `corpus/manifest.json` Schema

- **Pure, self-contained `.rp` files:** Archetypes contain standard `.rp` syntax only—no custom `@range` comment tags that `BP.5` models would mistakenly memorize, and zero `include` `.s` surface dependencies (keeping `.s` strictly in `examples/` for ABOP compatibility).
- **Tunable `let` convention:** Every continuous tunable parameter (angles, contraction ratios, segment lengths, widths, `fn` curve parameters, `elasticity`, `tropism` tilt) is declared as a top-level numeric literal `let` in the prelude (using [`language.md` §4.2](language.md#42-names-and-scope) so `settings` entries such as `elasticity = droop;` or `angle = branch_angle;` reference earlier `let`s). `derivations` remains discrete/fixed per family. Each family exposes **5–10 continuous `let`s**.
- **Idiomatic BP.3.5 showcase:** Families actively use `fn` profile curves, `clamp`/`lerp`/`smoothstep`, pinched `!(0)` closed `Circle` sweeps for fruits/buds, `ContourCup`/`ContourV`/`ContourFlat` for organs, `{ . }` polygon frameworks for leaves/petals/florets, and `?P`/`?H` for roots, ground-aware weeping branches, and crown envelopes.

```json
{
  "split_version": 1,
  "families": [
    {
      "family_id": "conifer_whorled_spruce",
      "category": "conifers",
      "split": "train",
      "path": "archetypes/conifer_whorled_spruce.rp",
      "description": "Conical monopodial spruce with whorl branches and downward droop.",
      "tags": ["conifer", "monopodial", "3d", "tropism"],
      "default_seed": 0,
      "stochastic": false,
      "features": ["fn", "tropism", "palette"],
      "tunable_params": {
        "trunk_len": { "min": 0.7, "max": 1.6, "default": 1.1, "scale": "linear", "description": "Base leader internode length" },
        "branch_angle": { "min": 42.0, "max": 78.0, "default": 62.0, "scale": "linear", "description": "Whorl pitch angle from trunk (deg)" },
        "droop": { "min": 0.02, "max": 0.25, "default": 0.08, "scale": "linear", "description": "Downward gravity elasticity" }
      }
    }
  ]
}
```

### 6.3 Automated CI Corpus Gate (~1 s)

`uv run rp-ai corpus-validate` checks all 66 families through `CliWorkerPool` (`batch --json`):
1. Exact 1:1 correspondence between `corpus/manifest.json` entries and `corpus/archetypes/*.rp`, plus exact `44 train / 11 val / 11 test` stratified counts (`4/1/1` per category).
2. Zero `include` directives (100% self-contained pure `.rp`, `surface_count == 0`), every `tunable_params` key matches an actual top-level numeric literal `let` in the `.rp` file, `min < max`, `min <= default <= max`, and `min > 0` whenever `scale == "log"`.
3. At defaults (`default_seed`): `check` passes with `0` errors and `0` warnings; `stats` passes within `200k` modules / `100k` primitives with `0` dead rules (`count > 0` for every production), primitive count in `[50, 80_000]`, and finite `height` / `crown_width`.
4. **Box-bound survival:** Replacing `let` values at deterministic boundary/midpoint probes across `[min, max]` (all-`min`, all-`max`, midpoint, and deterministic Latin-style samples) still compiles cleanly and stays within budgets with non-empty geometry—preventing `BP.4` CMA-ES and `BP.5` parameter sampling from hitting domain errors (`RP0209`, division by zero) inside valid boxes.
5. Before merging PR 4, render all 66 `2×2` contact sheets locally for visual sign-off.

---

## 7. Hybrid Image → L-System via VLM + CMA-ES (`4C`, `ml/src/rubberplant_ai/cmaes/`)

### 7.1 Stage 1 — VLM Family Proposal

Given a target silhouette (or shaded/RGB plant image):
1. **Primary Mode (Catalog Selection):** VLM receives the target image plus a compact catalog sheet of all 66 families (`family_id`, `category`, one-line description, typical `aspect_ratio`, optional thumbnail contact sheet) and outputs structured selection JSON: top-`K` candidate `family_id`s (`K = 1` or `K = 3`), optional camera `(az, el)` hint (`el = 0` default for standard upright silhouettes), and optional warm-start `let` guess clamped into `[min, max]`.
2. **Secondary Mode (Adapt/Synthesize):** For out-of-catalog target shapes (primarily real photos), the VLM adapts the closest archetype via the `4A` agent loop, exposing 5–10 bounded continuous `let`s before handing off to CMA-ES.

### 7.2 Stage 2 — Parameterization, Canonical Framing & Objective Function

All candidate evaluations run 100% in-memory through `ViewerWorkerPool` (`load` with `"source"` + `"base_dir"`, then `silhouette` with `"inline_png": true`, `--size 256`, `--camera <az>,<el>,fit`).

1. **Normalized Search Space:**
   - Each tunable `let` parameter $p_i \in [a_i, b_i]$ maps smoothly from $u_i \in [0, 1]$ and is clamped to $[a_i, b_i]$ against 1-ULP IEEE-754 boundary overshoot:
     - `linear`: $p_i = \text{clamp}(a_i + u_i (b_i - a_i), a_i, b_i)$
     - `log`: $p_i = \text{clamp}(a_i (b_i / a_i)^{u_i}, a_i, b_i)$ ($a_i > 0$)
   - Initialize CMA-ES at normalized `default` clamped into $[0.05, 0.95]^d$ (or warm-start $u_0 \in [0.05, 0.95]^d$) with $\sigma_0 = 0.22$.
   - Use per-coordinate `pycma` bounds `[[0.0] * d, [1.0] * d]` (or `[[0.0] * d + [None], [1.0] * d + [None]]` when azimuth is unknown) so bounded `let` variables use `pycma`'s smooth boundary/mirroring transform while the optional periodic azimuth variable $u_{\text{az}}$ wraps freely across $0^\circ/360^\circ$ via $\text{az} = (360 \cdot u_{\text{az}}) \bmod 360$ (0 extra renders per candidate).

2. **Canonical 2D Silhouette Framing & Tiny-Blob Guard:**
   - `rubberplant-viewer silhouette` auto-fits the 3D mesh AABB (`pad = 1.15`), so single-view world scale is unobservable and perspective depth shifts empty margins slightly with 3D thickness.
   - Normalize `{0, 255}` masks to $\{0.0, 1.0\}$. Require at least `16` foreground pixels in the raw `256×256` candidate silhouette (preventing a 1×1 stub from scaling up into a high-IoU full square under bbox cropping; `< 16` foreground pixels triggers the empty-foreground death penalty).
   - Both the target binary mask $M_T$ and valid candidate mask $M_C$ then undergo identical canonical 2D normalization: crop to the tight 2D foreground bounding box and symmetrically pad/resize with nearest-neighbor sampling into a centered square `256×256` canvas (`pad = 1.15`, preserving 2D aspect ratio). Exact geometric matches then achieve $\text{IoU} = 1.000$.

3. **Composite Loss Function $\mathcal{L}(\theta)$:**
   $$\mathcal{L}(\theta) = w_{\text{iou}}\,\mathcal{L}_{\text{ms-IoU}} + w_{\text{dt}}\,\mathcal{L}_{\text{DT}} + w_{\text{prop}}\,\mathcal{L}_{\text{2D-prop}}$$
   with initial weights `(0.50, 0.35, 0.15)` calibrated strictly on **`val`**-split families (never `test`) so valid renders remain well below the finite death penalty:
   - **Multi-scale soft IoU ($\mathcal{L}_{\text{ms-IoU}}$):** Area-average pooled $\{0.0, 1.0\}$ masks at resolutions $s \in \{256, 64, 16\}$ with weights $(0.45, 0.35, 0.20)$:
     $$\mathcal{L}_{\text{ms-IoU}} = \sum_{s \in \{256, 64, 16\}} \alpha_s \left(1 - \frac{\sum \min(M_C^{(s)}, M_T^{(s)}) + \epsilon}{\sum \max(M_C^{(s)}, M_T^{(s)}) + \epsilon}\right)$$
     Coarse $16 \times 16$ pooling provides a smooth basin of attraction when thin canopies don't yet overlap; $256 \times 256$ sharpens branch spacing and foliage silhouette.
   - **Normalized bidirectional distance transform / Chamfer ($\mathcal{L}_{\text{DT}}$):** Using `scipy.ndimage.distance_transform_edt` on the binary complements (target EDT precomputed once per fit; candidate EDT < 1 ms at `256×256`):
     $$\mathcal{L}_{\text{DT}} = \frac{1}{2 D_{\max}} \left(\frac{1}{|M_C|}\sum_{p \in M_C} \text{EDT}_T(p) + \frac{1}{|M_T|}\sum_{q \in M_T} \text{EDT}_C(q)\right)$$
     normalized by canvas diagonal $D_{\max} = 256\sqrt{2}$ so thin displaced branches get smooth directional gradients.
   - **2D morphology proportions ($\mathcal{L}_{\text{2D-prop}}$):**
     $$\mathcal{L}_{\text{2D-prop}} = \left|\log\frac{\text{AR}_C}{\text{AR}_T}\right| + |\text{fill}_C - \text{fill}_T| + \|\mu_C - \mu_T\|_2$$
     comparing tight-bbox 2D aspect ratio $\text{AR}$, foreground fill density inside the tight bbox $\text{fill}$, and foreground centroid $\mu \in [0, 1]^2$ normalized over the canonical `256×256` canvas (`pixel / 255.0`, division-by-zero-free and applicable identically to synthetic renders and real silhouettes without needing target 3D `stats`).
   - **Finite death penalty:** Compile, runtime, budget (`RP0206`/`RP0207`), or empty/tiny-foreground (`< 16` px) failures return $10.0 + \text{bound\_violation}$ (excluding periodic $u_{\text{az}}$; zero `bound_violation` when `pycma` repairs $u \in [0, 1]^d$ via `BoundTransform` before `ask()`), never `NaN` or `inf`.

4. **Budget & Multi-Seed Validation:**
   - Population size $\lambda = \max(12, 4 + \lfloor 3 \ln d \rfloor)$ (`12` for $d \le 14$), `40–60` generations (~500–900 evaluations) across 4 parallel `ViewerWorker`s (~5–15 seconds per fit on RTX 4070).
   - Both `pycma`'s internal RNG `seed` and RubberPlant's `--seed` (`default_seed`) are pinned throughout CMA-ES so the optimization trajectory is deterministic.
   - For `stochastic: true` families, the best solution is re-evaluated across 5 fresh held-out seeds (`1..5`), reporting mean ± std canonical IoU, Chamfer DT, and `stats` (`aspect_ratio`, `height`, `crown_width`).

### 7.3 Two-Stage Evaluation Ladder

1. **Held-out synthetic `test` split (11 families, 11–22 randomized ground-truth targets outside default parameters):**
   - **Regime A (Oracle family, known `(0°, 0°)` front view):** Isolates pure CMA-ES convergence (target: high canonical IoU + low normalized Chamfer DT + parameter error metrics).
   - **Regime B (Oracle family, unknown azimuth):** Tests joint parameter + `camera_az` optimization.
   - **Regime C (End-to-end VLM top-1 / top-3 + CMA-ES):** Tests `gemini-4-neon` family selection accuracy + CMA-ES recovery (selecting lowest-loss fit across top-`K` candidates).
2. **Real plant silhouettes / segmented photos (5–10 curated CC0/public-domain specimens):**
   - Thin pluggable binarizer (`ml/src/rubberplant_ai/cmaes/binarize.py`: alpha threshold or Otsu luminance threshold + optional invert + morphological hole/speckle cleanup).
   - Outputs visual comparison strips (target input → canonical target mask → best fitted silhouette → 2×2 shaded contact sheet) plus quantitative IoU / Chamfer metrics.

---

## 8. Testing, CI Verification & 6-PR Implementation Sequence

### 8.1 Verification Matrix

- **Offline unit tests (`pytest`):**
  - JSON escaping/parsing edge cases (`batch --json` client request/response helpers, timeout/crash respawn mocking, worker pool concurrency).
  - `ModelClient` request/response serialization and retry/backoff tests (`gemini`, `openai_compat`, `anthropic`, `mock` using `httpx.MockTransport`).
  - Prompt-pack token/format checks, fenced `.rp` extractor edge cases (BOM, CRLF, nested backticks, `<ACCEPT/>`, multi-block preference), and 3-turn state machine transitions via `MockModelClient`.
  - Benchmark assertion engine (`stats_range`, `stats_ratio_vs_starter`, `multi_seed_distinct`, comment-stripped `source_contains_token`).
  - `corpus/manifest.json` schema validation, split immutability, and CMA-ES loss/normalization invariants (exact match `loss == 0.0`, symmetry, death-penalty finiteness, linear/log parameter mapping).
- **Live engine integration tests (local RTX 4070 + CI Mesa/Xvfb):**
  - Real `CliWorker` / `ViewerWorker` / `ViewerWorkerPool` end-to-end round-trips against `rubberplant batch --json` and `rubberplant-viewer batch --json` (inline `"source"`, `"base_dir"`, `"inline_png": true`, `RP0206` budget recovery).
  - Full 66-family `corpus-validate` gate in CI (~1 s).
- **Live AI/CMA-ES runs (local, tracked in reports/baselines):**
  - PR 5: Full 45-task `benchmarks/v1/` run on **`gemini-4-neon`** (`thinking_level="medium"`) and **`gemini-4-hydrogen`** (and/or **`gemini-3.5-flash-lite`**), plus human 1–5 visual grading via HTML gallery.
  - PR 6: `val`-split loss-weight check, held-out `test`-split Regimes A/B/C tables, and 5–10 real plant silhouette fits.

### 8.2 6-PR Implementation Sequence

| PR | Branch | Scope | Dependencies |
|---|---|---|---|
| **PR 1** | `joce/bp4-spec` | Author `docs/bp4-zero-training-ai.md`, link from [`docs/README.md`](README.md) and [`docs/battle-plan.md`](battle-plan.md). | — |
| **PR 2** | `joce/bp4-bridge-client` | `ml/` `uv` scaffold (`pyproject.toml`, `uv.lock`), `batch --json` worker bridge & pool (`bridge/`), provider-agnostic `ModelClient` (`gemini`, `openai_compat`, optional `anthropic`, `Mock`), CI `python` job, offline + Mesa/batch integration tests. | PR 1 |
| **PR 3** | `joce/bp4-agent-loop` | Compact `.rp` prompt pack (digest + 8 `examples/` exemplars), fenced `.rp` extractor, 3-call agentic editor/generator (`agent/`), JSONL trajectory logger, CLI entrypoint, offline + live smoke tests. | PR 2 |
| **PR 4** | `joce/bp4-seed-corpus` | 66 distinct plant archetypes in `corpus/archetypes/*.rp` + locked `44/11/11` `corpus/manifest.json`, CI `corpus-validate` & parameter-box tests, 66-family 2×2 contact-sheet visual review. *(Can run in parallel with PR 3 via `/teamwork`.)* | PR 2 |
| **PR 5** | `joce/bp4-benchmark` | Frozen 45-task `benchmarks/v1/` (+ 9-task `smoke` subset, zero `train`-split leakage), deterministic evaluator, `rubric.md` + HTML visual grader, documented zero-training baselines (`gemini-4-neon`, `gemini-4-hydrogen` / `gemini-3.5-flash-lite`). | PR 3, PR 4 |
| **PR 6** | `joce/bp4-cmaes-fitter` | Hybrid VLM + parallel `pycma` CMA-ES silhouette fitter (`cmaes/`), `val`-split weight calibration, held-out `test` synthetic (Regimes A–C) + real-silhouette evaluation & visual report. | PR 3, PR 4 |
