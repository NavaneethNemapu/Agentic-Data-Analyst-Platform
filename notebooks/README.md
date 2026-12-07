# Running the Benchmark on Kaggle / Colab

Use [`run_benchmark_kaggle.ipynb`](./run_benchmark_kaggle.ipynb) to evaluate the full Spider (`1,034` questions) and BIRD (`1,534` questions) dev sets on a cloud GPU.

## 1. Turn On GPU & Internet
1. Open the notebook in Kaggle (or upload to Google Colab).
2. In Kaggle's right-hand **Notebook Options** sidebar:
   - **Accelerator**: select **GPU T4 x2** (runs `Qwen/Qwen2.5-Coder-7B-Instruct` in FP16 with `--tensor-parallel-size 2`) or **GPU T4** (16 GB: automatically selects `Qwen/Qwen2.5-Coder-7B-Instruct-AWQ` with `--quantization awq --dtype half`).
   - **Internet**: toggle **On** (needs a phone-verified Kaggle account; required to install Python 3.12 `uv` venvs, clone the GitHub repo, and download model weights).
   - *(On P100 GPUs, compute capability is 6.0, so the notebook automatically falls back to Ollama with `qwen2.5-coder:7b`.)*

## 2. Using an attached Kaggle Dataset (recommended)
Google Drive often rate-limits `test_suite_databases.zip` on Kaggle. Creating a private Kaggle Dataset once avoids Google Drive downloads completely:
1. Locally run `python scripts/make_kaggle_dataset.py` to build `./kaggle_upload/benchmarks/` containing only the verified Spider dev (20 DBs + test suites) and BIRD dev (11 DBs) files.
2. On Kaggle, click **Create -> New Dataset**, upload the contents of `kaggle_upload/benchmarks` (so `spider/` and `bird/` are at the top level), and keep it **Private**.
3. In your notebook, click **+ Add Input** and attach that dataset.
4. Run a cell with `!find /kaggle/input -maxdepth 3 -name spider` to confirm the mount path.
5. Set `DATA_DIR` in Cell 1 to the parent folder containing `spider/` and `bird/` (e.g., `DATA_DIR = "/kaggle/input/spider-bird-dev"`).
   - `DATA_DIR` is treated strictly **read-only**; the notebook skips dataset downloads and clones only the pinned evaluators into `SCRATCH_DIR/evaluators` (`/kaggle/temp` or `/tmp/bench_scratch` on Kaggle).

## 3. Running All Systems in Shards & Resuming After a Session Ends
- `SYSTEMS = ["baseline", "pipeline", "pipeline_no_linker"]` runs sequentially against a single vLLM/Ollama server started once per session (in isolated Python 3.12 `uv` venvs `bench_venv` and `vllm_venv`).
- Each finished question flushes immediately to `/kaggle/working/results/<dataset>_<system>_<ev>_shard<i>of<n>.jsonl`.
- `MAX_MINUTES = 500` stops cleanly before Kaggle's session limit.
- **To resume**: copy your previous `/kaggle/working/results/*.jsonl` files back into `/kaggle/working/results/` and re-run with the same `SHARD_INDEX` / `NUM_SHARDS` — completed `question_id`s are skipped automatically (and incompatible `model`/`quantization`/`seed`/`num_ctx` resumes are rejected).
- Once all shards finish, run **Cell 8** to merge all shards, verify parity + official CLI reconciliation, and generate `REPORT.md` and CSVs.

## 4. Downloading Result Files
- In Kaggle: all repo clones, `bench_venv`/`vllm_venv`, evaluators, downloaded data, and raw server logs live in `SCRATCH_DIR` (`/kaggle/temp` or `/tmp/bench_scratch`), so the saved **Output** tab shows **only `results/`** (`/kaggle/working/results/`), containing `*.jsonl`, `report_<dataset>/REPORT.md`, CSV summaries, and `logs/server_log_tail.txt` (last 2,000 lines of the server log).
- In Colab: download from the left **Files** pane under `/content/results/`.
