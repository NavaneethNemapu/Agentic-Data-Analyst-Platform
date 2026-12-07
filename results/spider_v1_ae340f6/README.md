# Spider Dev v1 Benchmark Run (`ae340f6`)

- **Git Reference**: Commit `ae340f6` (git tag `bench-v1-spider-ae340f6`)
- **Dataset**: Spider dev (`1,034` questions across `20` SQLite databases)
- **Model**: `Qwen/Qwen2.5-Coder-7B-Instruct` (FP16, vLLM)
- **Measured v1 Results**:
  - `baseline`: `77.7%` EX
  - `pipeline`: `64.3%` EX
  - `pipeline_no_linker`: `69.6%` EX (`937/1034`)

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
