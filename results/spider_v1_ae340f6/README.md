# Spider Dev v1 Benchmark Run (`ae340f6`)

- **Git Reference**: Commit `ae340f6` (git tag `bench-v1-spider-ae340f6`)
- **Dataset**: Spider dev (`1,034` questions across `20` SQLite databases)
- **Model**: `Qwen/Qwen2.5-Coder-7B-Instruct` (FP16, vLLM)
- **Measured v1 Results**:
  - `baseline`: `77.7%` EX
  - `pipeline`: `64.3%` EX
  - `pipeline_no_linker`: `69.6%` EX (`937/1034`)

## Provenance & Metric Notes
- **Schema / Versioning**: `v1` JSONL rows generated at commit `ae340f6` do **not** contain a `pipeline_version` field, and their `"system"` field is `"pipeline"` (`= v1`).
- **Valid SQL Comparability**: In `v1`, `run_pipeline_question` computed `exec_valid_sql = bool(status == "success" and sql != "")`, so `"Valid SQL"` counted validator rejections (`180` of `253` pipeline errors) as invalid even though their SQL executed against SQLite without a database error. Consequently, `v1` `"Valid SQL"` is **not** comparable with `v2` (where exhausted validator retries preserve executable candidates as `status="success"` / `final_status="unverified_warning"`). Official Spider EX and TS scores are unaffected by this metric difference.

## Expected Output Filenames
Place Kaggle v1 output artifacts from that run in this folder with these exact names (do not commit large result bundles unnecessarily unless intentionally archived):

- `spider_baseline_noev_shard1of1.jsonl`
- `spider_pipeline_noev_shard1of1.jsonl`
- `spider_pipeline_no_linker_noev_shard1of1.jsonl`
- `REPORT.md`
- `summary_overall.csv`
- `summary_by_difficulty.csv`
- `summary_by_database.csv`
- `paired_comparison.csv`
- `error_analysis_sample_50.csv`
