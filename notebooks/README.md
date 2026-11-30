# Running the Benchmark on Kaggle / Colab

Use [`run_benchmark_kaggle.ipynb`](./run_benchmark_kaggle.ipynb) to evaluate the full Spider (`1,034` questions) and BIRD (`1,534` questions) dev sets on a cloud GPU.

## 1. Turn On GPU & Internet
1. Open the notebook in Kaggle (or upload to Google Colab).
2. In Kaggle's right-hand **Notebook Options** sidebar:
   - **Accelerator**: select **GPU T4 x2** (recommended: runs `Qwen/Qwen2.5-Coder-7B-Instruct` in FP16 with `--tensor-parallel-size 2`) or **GPU T4** (16 GB: automatically selects `Qwen/Qwen2.5-Coder-7B-Instruct-AWQ` with `--quantization awq --dtype half`).
   - **Internet**: toggle **On** (required to install packages into `vllm_venv`, clone the GitHub repo, and download model weights / datasets if not attached).
   - *(On P100 GPUs, compute capability is 6.0, so the notebook automatically falls back to Ollama with `qwen2.5-coder:7b`.)*

## 2. Optional: Attach Spider & BIRD as a Read-Only Kaggle Dataset
To avoid re-downloading ~1.8 GB across sessions:
1. Upload `data/benchmarks/` (`spider/` and `bird/`) as a private Kaggle Dataset (e.g., `spider-bird-benchmarks`).
2. Click **+ Add Input** and attach the dataset.
3. Set `DATA_DIR = "/kaggle/input/spider-bird-benchmarks"` in Cell 1.
   - `DATA_DIR` is treated strictly **read-only**; the notebook skips downloading datasets if `dev.json` and the DB folders exist, and places pinned evaluators in `/kaggle/working/evaluators`.
4. Set `REPO_URL = "https://github.com/NavaneethNemapu/Agentic-Data-Analyst-Platform"` (add `HF_TOKEN` / `GITHUB_TOKEN` in **Add-ons -> Secrets** only if private).

## 3. Running All Systems in Shards & Resuming After a Session Ends
- `SYSTEMS = ["baseline", "pipeline", "pipeline_no_linker"]` runs sequentially against a single vLLM/Ollama server started once per session.
- `vllm==0.6.6.post1` is installed in a separate `/kaggle/working/vllm_venv` so its dependencies do not conflict with the project's pinned requirements.
- Each finished question flushes immediately to `/kaggle/working/results/<dataset>_<system>_<ev>_shard<i>of<n>.jsonl`.
- `MAX_MINUTES = 500` stops cleanly before Kaggle's session limit.
- **To resume**: copy your previous `/kaggle/working/results/*.jsonl` files back into `/kaggle/working/results/` (e.g. from the previous Commit output dataset) and re-run with the same `SHARD_INDEX` / `NUM_SHARDS` — completed `question_id`s are skipped automatically.
- Once all shards finish, run **Cell 8** to merge all shards, verify parity + official CLI reconciliation, and generate `REPORT.md` and CSVs.

## 4. Downloading Result Files
- In Kaggle: open the **Output** tab (`/kaggle/working/results/`) and download `*.jsonl` plus `report_<dataset>/REPORT.md`, `summary_overall.csv`, `summary_by_difficulty.csv`, `summary_by_database.csv`, `paired_comparison.csv`, and `error_analysis_sample_50.csv`.
- In Colab: download from the left **Files** pane under `/content/results/`.
