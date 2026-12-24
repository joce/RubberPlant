# RubberPlant BP.5 Training & Verifiable-Reward Runbook (`ml/training/`)

Standalone GPU training harness for [BP.5 Model v1](../../docs/bp5-model-v1.md) (§5.3, §6.1–§6.3).

Heavy ML packages (`unsloth`, `trl`, `transformers>=5.0`, `peft`, `bitsandbytes`, `datasets`,
`qwen-vl-utils`) live **exclusively** in [`requirements.txt`](requirements.txt) — never in
`ml/pyproject.toml` or `ml/uv.lock`.

## Key Invariants

- **bf16 LoRA only (`load_in_4bit=False`):** Avoids 4-bit quantization divergence in Qwen3.5's
  hybrid Gated DeltaNet layers.
- **Language-only LoRA (`finetune_vision_layers=False`, `finetune_multimodal_projector=False`):**
  Freezing both the vision encoder and multimodal projector guarantees exact bit-level
  compatibility when pairing the merged language GGUF (`Q5_K_M` / `Q8_0`) with the untouched
  base `mmproj-Qwen3.5-4B-BF16.gguf` in `llama-server`. Every training script enforces a
  parameter-level `audit_language_only_lora()` check before step 1.
- **Per-message `train` loss masking:** 100% of `system`, `user`, expanded vision tokens,
  assistant headers (including any `<think>\n\n</think>\n\n` prefill under `enable_thinking=False`),
  and faulted/under-shot Turn 1 assistant turns are masked to `-100`. Only `train=true` assistant
  content + closing `<|im_end|>` EOS tokens contribute to cross-entropy loss.
- **Zero-truncation gate:** Training hard-fails before step 1 if *any* SFT example exceeds
  `max_seq_length` (`22528` for real Qwen3.5 BPE on Prompt Pack v2 + multi-turn `.rp`) or *any*
  GRPO prompt exceeds `max_prompt_length` (`14336`).

---

## Stage 0 — Local 8 GB RTX 4070 Smoke Test (\$0)

### Offline CPU/CI Schema & Masking Verification (No GPU Required)

```bash
uv run --project ml python ml/training/smoke_test_local.py --dry-run-schema-only --image-size 64
```

### Full GPU Smoke Test (`unsloth/Qwen3.5-0.8B`, ~3 GB VRAM)

Create an isolated GPU training environment (outside `ml/.venv`) with CUDA PyTorch and
`ml/training/requirements.txt`:

```bash
# Inside your local CUDA Python 3.12 virtualenv:
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu124
pip install --upgrade --no-cache-dir -r ml/training/requirements.txt
pip install --no-deps -e ml

# Runs all 4 §6.1 gates on a deterministic 64-example multimodal mini-dataset:
# 1. Per-message train loss-masking check
# 2. Zero-truncation check
# 3. 20-step bf16 language-only LoRA check (0 NaN grads/loss, loss_end < 0.7 * loss_start)
# 4. Adapter save -> reload -> bf16 merge + exact GGUF export commands
python ml/training/smoke_test_local.py \
  --model unsloth/Qwen3.5-0.8B \
  --work-dir ml/runs/stage0_smoke \
  --steps 20
```

Optionally pass `--live-server-url http://localhost:8080/v1` after converting the smoke merge to
GGUF and launching `llama-server` to run 1 live `rp-ai edit` round-trip check.

---

## Stage 1 — Colab bf16 LoRA SFT (`Qwen3.5-4B`, L4 24 GB / A100 40–80 GB)

Open [`colab_sft_qwen35.ipynb`](colab_sft_qwen35.ipynb) in Google Colab (select **L4** or **A100**
runtime), stage your validated dataset tarball from Google Drive to `/content/` SSD, and run
either ablation:

- **`sft_v1a_45`:** 45 `corpus/` train families only (ablation baseline).
- **`sft_v1b_210`:** Initial full 210-species run (`45` `corpus/` train + `165` `synth_corpus/`, 2.0 epochs).
- **`sft_v1c_210`:** Full 210-species run with Option A dataset, critique, and epoch (`1.25`) fixes.

Direct CLI equivalent inside Colab:

```bash
python ml/training/sft_train.py \
  --model unsloth/Qwen3.5-4B \
  --train-jsonl /content/datasets/sft_v1c_210/train.jsonl \
  --dev-jsonl /content/datasets/sft_v1c_210/sft_dev.jsonl \
  --dataset-dir /content/datasets/sft_v1c_210 \
  --output-dir /content/outputs/sft_v1c_210 \
  --save-to-drive-dir /content/drive/MyDrive/RubberPlant_BP5/runs/sft_v1c_210/checkpoints \
  --max-seq-length 22528 \
  --epochs 1.25 \
  --lr 1e-4 \
  --grad-accum 16 \
  --lora-r 32 \
  --lora-alpha 64 \
  --save-steps 100 \
  --seed 42 \
  --run-name sft_v1c_210 \
  --verify-prompt-pack \
  --resume-from-checkpoint auto \
  --merge-bf16-dir /content/merged/sft_v1c_210_bf16
```

*(22528 covers 100% of `sft_v1c_210`, `sft_v1b_210`, and `sft_v1a_45` on both L4 24 GB and A100 40/80 GB.)*

---

## Stage 2 — Gated Single-Turn GRPO / RLVR (`linux-x64` Native AOT)

Run Stage 2 **only if** Stage 1 SFT already achieves strong visual plausibility on
`benchmarks/v2/smoke.json` (e.g., VLM composite `>= 3.4`) while leaving measurable headroom on
`compile@1`/`compile@3`, `zero_warning`, `budget_pass`, or `constraint_pass_all`.

### 1. Native AOT `linux-x64` Binary (Auto-Built on Colab or Local Docker)

`colab_grpo_qwen35.ipynb` automatically compiles `src/RubberPlant.Cli` natively on Colab (~90 s)
and caches it to `RubberPlant_BP5/bin/linux-x64/rubberplant` if not already present on Drive. You
can also pre-build it locally with Docker:

```bash
bash scripts/build-linux-aot.sh out/aot-linux-x64
```

`examples/surfaces/*.s` from the cloned repo resolves all `.s` includes cleanly.

### 2. Launch Colab GRPO

Open [`colab_grpo_qwen35.ipynb`](colab_grpo_qwen35.ipynb) or invoke directly (when `--sft-adapter`
is a Stage 1 LoRA adapter, `grpo_train.py` merges it into `--merged-sft-dir` first so TRL's KL
`disable_adapter()` reference anchors directly to Stage 1 SFT instead of the zero-shot base):

```bash
python ml/training/grpo_train.py \
  --sft-adapter /content/sft_adapter \
  --merged-sft-dir /content/sft_merged_bf16 \
  --grpo-jsonl /content/grpo_train.jsonl \
  --cli-binary /content/bin/rubberplant \
  --base-dir /content/RubberPlant/examples \
  --cli-workers 4 \
  --output-dir /content/outputs/grpo_v1 \
  --save-to-drive-dir /content/drive/MyDrive/RubberPlant_BP5/runs/grpo_v1/checkpoints \
  --max-prompt-length 14336 \
  --max-completion-length 4096 \
  --num-generations 4 \
  --beta 0.04 \
  --lr 5e-6 \
  --max-steps 200 \
  --save-steps 50 \
  --seed 42 \
  --run-name grpo_v1 \
  --verify-prompt-pack \
  --resume-from-checkpoint auto \
  --merge-bf16-dir /content/merged/grpo_v1_bf16
```

*(On A100, you can increase `--num-generations 8 --cli-workers 8`. Because Stage 2 GRPO LoRA is
trained on top of the merged Stage 1 SFT bf16 base, use the exported merged bf16/GGUF weights—or
re-merge Stage 1 SFT first as documented in `grpo_base_manifest.json`—when evaluating standalone
checkpoints locally.)*

---

## LoRA Merge -> GGUF Conversion -> Local RTX 4070 Evaluation

Because the vision tower and multimodal projector stay frozen, convert **only** the merged
language model to GGUF and pair it with the untouched base `mmproj-Qwen3.5-4B-BF16.gguf`:

```bash
# 1. Convert merged bf16 HF directory -> BF16 GGUF
python llama.cpp/convert_hf_to_gguf.py /content/merged/sft_v1b_210_bf16 \
  --outfile Qwen3.5-4B-v1-BF16.gguf --outtype bf16

# 2. Quantize to Q5_K_M (~3.2 GB) and Q8_0 (~4.5 GB)
llama-quantize Qwen3.5-4B-v1-BF16.gguf Qwen3.5-4B-v1-Q5_K_M.gguf Q5_K_M
llama-quantize Qwen3.5-4B-v1-BF16.gguf Qwen3.5-4B-v1-Q8_0.gguf Q8_0

# 3. Serve locally on RTX 4070 (8 GB) with 2 concurrent unified-KV slots + base mmproj
llama-server -m Qwen3.5-4B-v1-Q5_K_M.gguf \
  --mmproj mmproj-Qwen3.5-4B-BF16.gguf \
  --jinja -c 49152 -np 2 --kv-unified -ngl 99 -fa on \
  --cache-type-k q8_0 --cache-type-v q8_0 --port 8080

# 4. Dev loop strictly on frozen smoke.json ($0 inference)
uv run --project ml rp-ai bench --suite smoke --bench-version v2 \
  --model llamacpp:Qwen3.5-4B-v1@http://localhost:8080/v1 --workers 2

# 5. Milestone evaluation on frozen tasks.json + gen_unseen.json
uv run --project ml rp-ai bench --suite full --bench-version v2 \
  --model llamacpp:Qwen3.5-4B-v1@http://localhost:8080/v1 --workers 2
uv run --project ml rp-ai bench --suite gen_unseen --bench-version v2 \
  --model llamacpp:Qwen3.5-4B-v1@http://localhost:8080/v1 --workers 2
```
