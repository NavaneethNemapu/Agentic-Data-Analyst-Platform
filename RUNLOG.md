# Benchmark Run Log (`RUNLOG.md`)

## Environment & Hardware Check (Step 0)
- **Date**: 2026-11-29
- **OS**: Windows
- **Python**: `3.11.9` (`c:\Users\navan\Documents\semproject\agentic-data-analyst\.venv\Scripts\python.exe`)
- **GPU**: `NVIDIA GeForce RTX 2050` (4096 MiB VRAM) via `nvidia-smi` (Driver `621.40`, CUDA UMD `13.5`)
- **Ollama**: `ollama version is 0.40.19`
- **Approved Smoke-Test Model**: `qwen2.5-coder:3b` (laptop smoke test only; full runs on Kaggle with a larger model).

## Approved Infrastructure Changes (Deviations Logged)
1. **`.gitignore`** (`agentic-data-analyst/.gitignore`):
   - Added `data/` and `results/`.
2. **`OllamaLLM` & `get_llm("ollama", ...)`** (`backend/app/llm/factory.py`, `backend/app/llm/ollama.py`):
   - `get_llm("ollama", model)` passes `model=resolved_model` to `OllamaLLM`.
   - `OllamaLLM` stores `default_model`, `temperature` (default `0.0`), `seed`, and `num_ctx` (default `8192`).
   - Removed silent fallbacks (both `"/" in target_model` rewrite and HTTP `404` fallback to first installed model); now raises `ValueError` if model is not found.
   - Logs prompt/system character lengths, `num_ctx`, `max_tokens`, `temperature`, `seed`, and warns if `prompt_eval_count >= num_ctx` or `done_reason == "length"` / `eval_count >= max_tokens`.
   - Exposes token counts and truncation flags in `self.last_usage`.
3. **Sandbox `REPLACE` False Positive Fix** (`backend/app/db/target.py`):
   - Changed lexical `forbidden_pattern` from `\breplace\b` to `\breplace\s+into\b` (while keeping `\binsert\b`), and kept `sqlglot` AST checks (`read="sqlite"`, allowing `exp.Select`/`exp.Union` and blocking `exp.Insert`, `exp.Command`, etc.).
   - Allows `SELECT REPLACE(col, 'a', 'b') ...` string function while still blocking `REPLACE INTO ...`, `INSERT OR REPLACE INTO ...`, and CTE-prefixed `REPLACE INTO`.
4. **Tests** (`backend/tests/test_llm.py`, `backend/tests/test_safety.py`):
   - Command: `cd backend && ..\.venv\Scripts\pytest.exe -v`
   - Result: `21 passed, 4 warnings in 6.92s`.

## Step 1 — Official Datasets & Evaluators Verified

### Pinned Evaluator Commits
- **Spider Test-Suite Evaluator (`taoyds/test-suite-sql-eval`)**:
  - Repo: `https://github.com/taoyds/test-suite-sql-eval.git`
  - Pinned Commit: `e97acc546ecbee8fa27fa8dbf025ef61493a876c`
  - Location: `data/benchmarks/spider/test-suite-sql-eval/`
  - Audit: No network calls, no file deletions, no shell command execution (`evaluation.py`, `exec_eval.py`, `parse.py`, `process_sql.py`, `exec_subprocess.py`, `evaluate_classical.py`).
- **BIRD Evaluator (`AlibabaResearch/DAMO-ConvAI`)**:
  - Pinned URL: `https://raw.githubusercontent.com/AlibabaResearch/DAMO-ConvAI/faf754671f5b850e1b4d1ff870db37a6a2480df6/bird/llm/src/evaluation.py`
  - Pinned Commit: `faf754671f5b850e1b4d1ff870db37a6a2480df6`
  - Location: `data/benchmarks/bird/evaluator/evaluation.py`
  - Audit: No network calls, no file deletions, no shell command execution (uses `sqlite3`, `multiprocessing.Pool`, and `func_timeout`).

### Dependencies Installed in `.venv`
- `gdown`, `sqlparse`, `nltk` (+ `punkt`, `punkt_tab`), `func-timeout`.

### Downloaded Files, Sizes & SHA-256 Hashes
| File | Size (bytes) | SHA-256 |
| --- | ---: | --- |
| `spider/archives/spider_data.zip` | 205,800,266 | `00636695dabed6b5f4b8328a16b13e069a2f16591d5efcce57660669c85b121b` |
| `spider/archives/test_suite_databases.zip` | 1,269,456,098 | `9ec24ea8debc6bd04abfe137b5f1a739b5a8836f32c0464e4dfc94eb7f41da96` |
| `spider/spider_data/dev.json` | 3,629,512 | `30d64a3fccde493226df79687aed9e4a1c0129525baf44f29c0573d914d758a4` |
| `spider/spider_data/tables.json` | 810,971 | `61bb20aa401f03164e2d7f3b16509b7b5f79cc9c943ca7bd159046df1159e2ed` |
| `spider/test-suite-sql-eval/evaluation.py` | 34,729 | `42661e4e35b6821010bdd4fc47b098a23760955e7f12922821aaa1b25a933e48` |
| `bird/archives/dev.zip` | 346,207,293 | `cdd6d19faeb45a23970b98d3ef6c40a87987c95459c2cf12076897a60cf5a630` |
| `bird/dev_20240627/dev.json` | 741,332 | `630272f2b1c44d8cef2c3b246f623355cf0bbc1e832c81061df895530dfc2f06` |
| `bird/dev_20240627/dev_tables.json` | 158,350 | `35e7f73f2bc3a3bc4def9466215f7617ff8b37e9b2837f03539a42c9e9c69d97` |
| `bird/evaluator/evaluation.py` | 6,214 | `2f591e559dc2d97e5b35d5b656e80b0c2edf968f0bb5a78ddfd1d88b4bbbc472` |

### Dataset Verification
- **Spider Dev**: `1,034` questions, `20` unique `db_id`s. Normal SQLite DBs in `data/benchmarks/spider/spider_data/database/` (`0` missing); test-suite SQLite DBs kept separate in `data/benchmarks/spider/test_suite_databases/database/` (`0` missing).
- **BIRD Dev**: `1,534` questions, `11` unique `db_id`s, `evidence` key present on all `1,534` rows (`1,386` non-empty), unique `question_id`s (`True`), SQLite DBs in `data/benchmarks/bird/dev_20240627/dev_databases/` (`0` missing).

## Step 2 & Step 3 — Harness & Reporting
- `backend/eval/benchmark/__init__.py`
- `backend/eval/benchmark/loaders.py`
- `backend/eval/benchmark/run_benchmark.py` (updated baseline to call `target.get_schema()` so baseline and pipeline receive identical schema formatting; added `<out>.log` FileHandler)
- `backend/eval/benchmark/report.py`

## Evaluator Validation (Before Model Runs)
- **Spider Gold SQL (n=150)**: EX = `1.000` (150/150), TS = `1.000` (150/150)
- **Spider Deliberately Wrong SQL (n=20)**: EX = `0.000` (0/20), TS = `0.000` (0/20)
- **BIRD Gold SQL (n=150)**: EX = `100.00%` (150/150)
- **BIRD Deliberately Wrong SQL**: `dev[:20]` hit `ZeroDivisionError` in upstream `bird/evaluator/evaluation.py` (`compute_acc_by_diff`) because `challenging` count was 0; on a 20-question balanced sample (10 simple / 6 moderate / 4 challenging), EX = `0.00%` (0/20).
- **Full Gold SQL Sandbox Audit**:
  - Spider (`1,034`): `69` gold queries rejected by `validate_sql_safety` (due to `INTERSECT` / `EXCEPT` AST nodes not in `(exp.Select, exp.Union)`); `0` use `REPLACE()`.
  - BIRD (`1,534`): `2` gold queries rejected by `validate_sql_safety` (`EXCEPT`); `0` use `REPLACE()`.

## Step 4 — Smoke Test (Spider Dev, n=20, `qwen2.5-coder:3b`, Ollama `0.40.19`, `PYTHONHASHSEED=0`, `seed=42`, `temp=0.0`, `--timeout 600`)
- Commands:
  - `PYTHONHASHSEED=0 .venv\Scripts\python.exe backend\eval\benchmark\run_benchmark.py --dataset spider --system baseline --provider ollama --model qwen2.5-coder:3b --limit 20 --seed 42 --timeout 600 --out results\smoke_spider_baseline.jsonl`
  - `PYTHONHASHSEED=0 .venv\Scripts\python.exe backend\eval\benchmark\run_benchmark.py --dataset spider --system pipeline --provider ollama --model qwen2.5-coder:3b --limit 20 --seed 42 --timeout 600 --out results\smoke_spider_pipeline.jsonl`
  - `PYTHONHASHSEED=0 .venv\Scripts\python.exe backend\eval\benchmark\run_benchmark.py --dataset spider --system pipeline_no_linker --provider ollama --model qwen2.5-coder:3b --limit 20 --seed 42 --timeout 600 --out results\smoke_spider_pipeline_no_linker.jsonl`
  - `PYTHONHASHSEED=0 .venv\Scripts\python.exe backend\eval\benchmark\report.py --dataset spider --inputs results\smoke_spider_baseline.jsonl results\smoke_spider_pipeline.jsonl results\smoke_spider_pipeline_no_linker.jsonl --out-dir results\smoke_report --quantization "Q4_K_M (Ollama qwen2.5-coder:3b)"`
- Results (`n=20`, `concert_singer` only, 3B model — smoke test only, no accuracy conclusions):
  - `baseline`: mean `7.69s/q` (`1.70s/q` excl. `qid=0` cold load of `121.40s`), `1.00` LLM calls/q, valid SQL `12/20`, `8` errors, `0` timeouts, `0` truncations.
  - `pipeline`: mean `8.87s/q` (max `22.78s`), `4.45` LLM calls/q (`89` total), valid SQL `17/20`, `3` errors, `0` timeouts, `0` truncations, `6` validator 0-row retries.
  - `pipeline_no_linker`: mean `11.37s/q` (max `59.60s`), `3.65` LLM calls/q (`73` total), valid SQL `13/20`, `7` errors, `0` timeouts, `0` truncations, `6` validator 0-row retries.
- All `182` logged Ollama calls (`20 + 89 + 73`) verified `temp=0.0` and `seed=42`.

## Sandbox Bug Found & Fixed (`INTERSECT` / `EXCEPT`)
- **Bug**: `target.py:validate_sql_safety` only allowed `(exp.Select, exp.Union)`, rejecting valid read-only `INTERSECT` and `EXCEPT` queries (`69/1,034` Spider gold queries, `2/1,534` BIRD gold queries).
- **Fix**: Updated `backend/app/db/target.py` line 74 to allow `(exp.Select, exp.Union, exp.Intersect, exp.Except)`; all other lexical & AST safety checks remain unchanged.
- **Tests**: Added `test_intersect_and_except_allowed` and `test_intersect_except_with_hidden_writes_blocked` in `backend/tests/test_safety.py`.
- **Command**: `cd backend && ..\.venv\Scripts\pytest.exe -v` -> **`23 passed, 4 warnings in 4.06s`**.

## Step 4b — Baseline Error Investigation (`smoke_spider_baseline.jsonl`)
- All 8 errors (`qid`s `6, 7, 8, 9, 12, 13, 18, 19`) had clean SQL strings with zero markdown/prose issues; all 8 were genuine SQLite `no such table` / `no such column` errors from the 3B single-call baseline (`max_tokens=400`, same fence-stripping as `SQLGeneratorAgent`).

## Step 6 — Kaggle / Colab Notebook & Dry Run (`--limit 3`)
- Created `notebooks/run_benchmark_kaggle.ipynb` and `notebooks/README.md`.
- Updated `run_benchmark.py`: added `VLLMClient` request/token/truncation logging parity with `OllamaLLM`, and pre-warming dummy request before Ollama timing starts.
- Notebook syntax check: `9 cells (8 code cells)` valid JSON, all 8 code cells passed `ast.parse`.
- Dry run (`--limit 3`, `PYTHONHASHSEED=0`, `qwen2.5-coder:3b`, `--timeout 240`): pre-warm `8.18s`, `3/3` valid SQL, `avg=5.908s/q`, `Spider EX=1.0`, `Spider TS=1.0`.
- Untested locally: Kaggle/Colab cloud environment, T4 `vllm --dtype half` / `--quantization awq`, `Qwen/Qwen2.5-Coder-7B-Instruct` weights, `kaggle_secrets`/`google.colab.userdata`.

## Pre-Kaggle Verification (Points 1–9)
- **Notebook Updates**: Added multi-GPU TP / single-16GB AWQ auto-selection (`Qwen/Qwen2.5-Coder-7B-Instruct-AWQ`) / Ollama tag fallback, isolated `vllm_venv`, read-only `DATA_DIR` support (`BENCHMARK_EVAL_DIR`), `SYSTEMS = ["baseline", "pipeline", "pipeline_no_linker"]` single-server loop, and `REPO_URL = https://github.com/NavaneethNemapu/Agentic-Data-Analyst-Platform`.
- **`report.py` Updates**:
  - Official CLI reconciliation (raises on mismatch), scoring against original gold SQL (`clean_single_line_sql` preserves internal spaces; 0 Spider / 3 BIRD gold SQLs altered by `\n`/`\t` normalization), `PARTIAL (n/full)` marking, and cross-system parity assertion (`model`, `provider`, `quantization`, `seed`, `temperature`, `num_ctx`).
  - Fixed Spider vs BIRD `evaluation.py` `sys.modules` collision via `importlib.util.spec_from_file_location`.
- **Tests (`pytest -v`)**: `26 passed, 4 warnings in 4.07s` (added `backend/tests/test_benchmark_report.py`).
- **`report.py` Gold/Wrong Validation**:
  - Spider Gold `n=120`: Per-Q EX `100.0%` == CLI EX `100.0%`, Per-Q TS `100.0%` == CLI TS `100.0%`, `gold_changed_by_single_line=0`.
  - Spider Wrong `n=20`: Per-Q EX `0.0%` == CLI EX `0.0%`, Per-Q TS `0.0%` == CLI TS `0.0%`.
  - BIRD Gold `n=120`: Per-Q EX `100.0%` == CLI EX `100.0%`, `gold_changed_by_single_line=0`.
  - BIRD Wrong `n=20` (10 simple / 6 moderate / 4 challenging): Per-Q EX `0.0%` == CLI EX `0.0%`.
- **3-System `--limit 3` Dry Run + `report.py` (`results/dry3_report/REPORT.md`)**:
  - `baseline` (`0.801s/q`), `pipeline` (`6.028s/q`), `pipeline_no_linker` (`5.265s/q`): all `PARTIAL (3/1034)`, parity verified, Per-Q EX/TS `100.00%` == CLI EX/TS `100.00%`.

## Pre-Push Audit & Notebook Hardening
- **`.gitignore`**: Added `.env.*` (with `!.env.example`), `*.db`, `*.sqlite`, `*.sqlite3`.
- **Secrets Audit**: No API keys in git history; real keys (`GROQ_API_KEY`, `SAMBANOVA_API_KEY`) reside only in gitignored `.env` / `backend/.env`. Flagged already-tracked DB/memory files (`backend/data/system.db`, `backend/data/target.db`, `backend/data/experience_memory.json`, `data/system.db`, `data/target.db`, `data/experience_memory.json`) and history demo password / fallback `SECRET_KEY` for user review.
- **Notebook Hardening**: Default `LIMIT = 3`, `DATASET = "spider"`, `SYSTEMS = ["baseline", "pipeline", "pipeline_no_linker"]`; added Python/PyTorch/vLLM/Ollama/GPU branch printout, 60-line server log tail on failure/timeout, and per-system dry-run summary printout.

## History Cleanup, Security Hardening & Resume Safety
- **History Cleanup**: Created mirror backup `../repo-backup.git`, ran `git filter-repo --force --invert-paths --path backend/data/system.db --path data/system.db`, verified `git log --all --full-history -- '*system.db'` is empty and non-DB source files match backup (`0` diffs), re-added `origin`, and reset `backend/data/experience_memory.json` and `data/experience_memory.json` to the original 3 seeded e-commerce entries.
- **`.gitignore`**: Replaced blanket `data/` rule with `/data/benchmarks/`, `/backend/data/benchmarks/`, `results/`, `*.db-journal`, `backend/data/system.db`, `data/system.db`, `backend/data/uploaded.db`, `data/uploaded.db` while keeping `target.db` and `experience_memory.json` tracked.
- **Security Hardening**: Removed default/placeholder `SECRET_KEY` in `backend/app/core/config.py`, `backend/app/core/security.py`, and `docker-compose.yml`; updated `.env.example`; replaced hardcoded demo password in `frontend/src/components/AuthModal.jsx` with `VITE_DEMO_ANALYST_PASSWORD` env toggle.
- **Notebook & Resume Safety**: Raised server readiness timeout to `1200s`, added optional `NCCL_P2P_DISABLE=False` toggle for Kaggle T4 x2, and added `validate_resume_compatibility` in `run_benchmark.py` to refuse resuming mismatched `model`/`quantization`/`seed`/`num_ctx`.
- **Kaggle Python 3.13 Fix (Dual Python 3.12 `uv` Venvs & Internet Pre-Flight)**:
  - Verified with `uv pip compile --python-version 3.12 --python-platform x86_64-manylinux_2_28` that both `CORE_PKGS` (with `pydantic==2.6.4`, `pydantic_core==2.16.3`) and `vllm==0.6.6.post1` resolve cleanly (exit 0).
  - Updated `notebooks/run_benchmark_kaggle.ipynb`: Cell 2 tests `github.com` & `huggingface.co` internet access; Cell 4 installs `uv` and creates isolated Python 3.12 `bench_venv` and `vllm_venv` with tail-on-error diagnostics; Cells 5, 7, 8 execute `gdown`, `loaders`, `run_benchmark.py`, and `python -m eval.benchmark.report` inside `bench_venv`.
- **Kaggle Dataset Bundle (`scripts/make_kaggle_dataset.py`)**:
  - Corrected 1-char transcription typo in `RUNLOG.md` SHA-256 for `bird/dev_20240627/dev_tables.json` (`bc4def`, matching original command output).
  - Built git-ignored `kaggle_upload/benchmarks/` (`861` files including `MANIFEST.sha256`, `5,120,845,332` bytes / `4.769 GiB`): Spider dev (`1,034` questions, `20` DBs + test suites) + BIRD dev (`1,534` questions, `11` DBs), `0` missing DBs, SHA-256 match verified, gold-SQL `150/150` EX & TS (Spider) and `150/150` EX (BIRD).
  - Updated `notebooks/README.md` with private Kaggle Dataset upload instructions and Cell 5 with a clear Google Drive quota error message.
- **vLLM `transformers` Pin (`notebooks/run_benchmark_kaggle.ipynb` Cell 4)**:
  - Pinned `transformers==4.47.1` and `tokenizers==0.21.0` alongside `vllm==0.6.6.post1` in `vllm_venv` because `transformers` 5.x removed `all_special_tokens_extended`, which `vLLM 0.6.6.post1` calls.

## Pipeline v2 Fixes & v1 Reproducibility (Post Spider-v1 Diagnostics)
- **Baseline Reference (`bench-v1-spider-ae340f6`, commit `ae340f6`, Spider dev, `Qwen/Qwen2.5-Coder-7B-Instruct` FP16)**:
  - Measured Spider dev v1 EX: `baseline` `77.7%`, `pipeline` `64.3%`, `pipeline_no_linker` `69.6%` (`937/1034`).
- **Diagnostic Findings Inspected from Spider dev v1**:
  - **Finding A (Validator `LOWER()` & retry exhaustion)**: `180/1034` pipeline runs ended with `Validation failed`, while unconditional `LOWER(...)` advice existed in both `ValidatorAgent` and `SQLGeneratorAgent` prompts (`227` pipeline predictions had `LOWER(...)` vs `0` baseline).
  - **Finding B (Non-executable overwrite & Schema Linker over-pruning)**: Retries could overwrite an earlier executable SQL with a broken query (`66` pipeline DB errors vs `31` baseline; `13` `"no such table"` errors with linker vs `0` without). `SchemaLinkerAgent` still called the LLM on small `<= 8`-table schemas (all 20 Spider DBs are `<= 3,125` chars / `~781` tokens; all 11 BIRD DBs are `<= 6,740` chars / `~1,685` tokens).
  - **Finding C (`world_1` `qid=795` 17,497-token prompt)**: Root cause was untruncated multi-step `intermediate_results` concatenation in `WorkflowStateMachine.run()`, not DDL schema size (`world_1` schema is `908` chars).
  - **Finding D (General-knowledge bypass)**: `pipeline_no_linker` hit GK bypass on `"Tell me about ..."` questions in Spider dev.
- **v2 Fixes Implemented (`PIPELINE_VERSION="v2"`, keeping `pipeline_version="v1"` / `--system pipeline_v1` exact)**:
  - **Validator & SQL Generator**: Removed unconditional `LOWER()` / casing rules from `v2` prompts; 0-row outputs are not automatically invalid; capped validator retries (`max 1` for 0-row verdicts, `max 1` for non-empty verdicts); tracked best/last executable candidate so broken retries never overwrite executable SQL; exhausted validator retries preserve the executable SQL (`status="success"`, `error=None`, `final_status="unverified_warning"`), returning `final_status="error"` only if no candidate ever executed.
  - **Schema Linker & Retry Hints**: Skips LLM pruning with `0` LLM calls when serialized schema `<= SCHEMA_PRUNE_TOKEN_BUDGET` (`2000` tokens by `char/4`); on `"no such table"` or `"no such column"` DB errors, passes the full DB `table(col, ...)` summary and full schema to `correct_sql`.
  - **Context Budget (`backend/app/services/context_budget.py`)**: Bounded `intermediate_results` summary (`<= 1500` chars), pre-flight prompt fitting enforcing `prompt + max_tokens <= num_ctx` across all 4 agents, and one trimmed retry on HTTP 400 context overflow incrementing `context_trimmed`.
  - **Benchmark Mode & Telemetry**: Added `benchmark_mode=True` (disables GK bypass in `v2` benchmark runs while leaving `benchmark_mode=False` product behaviour unchanged) and JSONL fields `pipeline_version`, `final_status`, `context_trimmed`, `validator_zero_row_retries`; added `pipeline_v1` support to `run_benchmark.py` and `report.py`, and enforced `pipeline_version` compatibility in `validate_resume_compatibility`.
  - **Fix E (`SQLGeneratorAgent` `v2` Prompt & `correct_sql` Cleanup)**: Removed the e-commerce-specific `"ROUND(..., 2)"` rule and `"Do NOT select internal numeric IDs"` rule from `SQLGeneratorAgent.generate_sql()` in `v2`, and rewrote `correct_sql()` `v2` rules to fix missing tables/columns and concrete SQL defects instead of forcing `LOWER(column)` or `ROUND(..., 2)`. These changes were motivated by `v1` Spider dev errors (such as unneeded `ROUND(AVG(age), 2)` mismatches), so Spider dev is not a clean held-out split for `v2`. Because `Settings.PIPELINE_VERSION` defaults to `"v2"`, the product now also returns unrounded numeric query outputs by default (set `PIPELINE_VERSION="v1"` in config/env to restore `v1` behaviour).
- **Clean Evaluation Boundary**:
  - v2 fixes were designed after inspecting v1 errors on Spider dev, so Spider dev is NOT a clean held-out evaluation for v2; BIRD dev (not inspected) is the clean test.









