"""Generate REPORT.md and CSV summaries from benchmark JSONL runs using official evaluators."""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from eval.benchmark.loaders import load_dataset, resolve_dataset_paths  # noqa: E402
from eval.benchmark.run_benchmark import (  # noqa: E402
    clean_single_line_sql,
    collect_environment_metadata,
    load_existing_jsonl,
    run_official_evaluators,
)

FULL_DATASET_SIZES = {"spider": 1034, "bird": 1534}
PARITY_FIELDS = ("model", "provider", "quantization", "seed", "temperature", "num_ctx")


def wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float, float]:
    """Return (pct, lower_pct, upper_pct) with 95% Wilson score interval."""
    if total == 0:
        return (0.0, 0.0, 0.0)
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p) / total) + (z2 / (4.0 * total * total)))
    lo = max(0.0, center - margin)
    hi = min(1.0, center + margin)
    return (round(p * 100.0, 2), round(lo * 100.0, 2), round(hi * 100.0, 2))


def exact_mcnemar_pvalue(only_a: int, only_b: int) -> float:
    """Two-sided exact binomial McNemar test p-value."""
    n = only_a + only_b
    if n == 0:
        return 1.0
    k = min(only_a, only_b)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) * (0.5 ** n)
    return min(1.0, round(2.0 * tail, 6))


def assert_run_parity(runs: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Verify every record across all systems shares the exact same model/provider/quantization/seed/temperature/num_ctx."""
    observed: dict[str, set[Any]] = {k: set() for k in PARITY_FIELDS}
    per_system_vals: dict[str, dict[str, set[Any]]] = {}

    for sys_name, recs in runs.items():
        per_system_vals[sys_name] = {k: set() for k in PARITY_FIELDS}
        for r in recs:
            for field in PARITY_FIELDS:
                val = r.get(field)
                if val is None:
                    raise ValueError(
                        f"Parity check failed: system '{sys_name}' record qid={r.get('question_id')} "
                        f"is missing required field '{field}'."
                    )
                observed[field].add(val)
                per_system_vals[sys_name][field].add(val)

    mismatches = {k: sorted(map(str, v)) for k, v in observed.items() if len(v) != 1}
    if mismatches:
        raise ValueError(
            f"Parity check failed: systems do not share identical settings across runs: {mismatches}. "
            f"Per-system values: {per_system_vals}"
        )

    return {k: next(iter(v)) for k, v in observed.items()}


def score_spider_per_question(
    records: list[dict[str, Any]],
    data_dir: Path | None = None,
) -> tuple[dict[str, int], dict[str, int]]:
    """Compute per-question Spider EX and Test-Suite correctness against original gold SQL."""
    paths = resolve_dataset_paths("spider", data_dir=data_dir)
    eval_dir = str(paths["evaluator_dir"])
    added = False
    if eval_dir not in sys.path:
        sys.path.insert(0, eval_dir)
        added = True
    try:
        from exec_eval import eval_exec_match  # type: ignore

        ex_scores: dict[str, int] = {}
        ts_scores: dict[str, int] = {}
        for r in records:
            qid = str(r["question_id"])
            db_id = r["db_id"]
            pred_sql = clean_single_line_sql(r.get("predicted_sql", ""))
            gold_sql = str(r["gold_sql"])

            norm_db = str((paths["db_dir"] / db_id / f"{db_id}.sqlite").resolve())
            ts_db = str((paths["test_suite_db_dir"] / db_id / f"{db_id}.sqlite").resolve())

            if pred_sql == "ERROR_EMPTY_SQL":
                ex_scores[qid] = 0
                ts_scores[qid] = 0
                continue

            try:
                ex_scores[qid] = int(
                    eval_exec_match(
                        db=norm_db,
                        p_str=pred_sql,
                        g_str=gold_sql,
                        plug_value=False,
                        keep_distinct=False,
                        progress_bar_for_each_datapoint=False,
                    )
                )
            except Exception:
                ex_scores[qid] = 0

            try:
                ts_scores[qid] = int(
                    eval_exec_match(
                        db=ts_db,
                        p_str=pred_sql,
                        g_str=gold_sql,
                        plug_value=False,
                        keep_distinct=False,
                        progress_bar_for_each_datapoint=False,
                    )
                )
            except Exception:
                ts_scores[qid] = 0

        return ex_scores, ts_scores
    finally:
        if added and eval_dir in sys.path:
            sys.path.remove(eval_dir)


def score_bird_per_question(
    records: list[dict[str, Any]],
    data_dir: Path | None = None,
    timeout_s: float = 30.0,
) -> dict[str, int]:
    """Compute per-question BIRD EX correctness against original gold SQL via BIRD execute_model."""
    import importlib.util

    paths = resolve_dataset_paths("bird", data_dir=data_dir)
    eval_script = paths["evaluator_script"].resolve()
    spec = importlib.util.spec_from_file_location("bird_official_evaluation", eval_script)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load BIRD evaluation module from {eval_script}")
    bird_eval_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bird_eval_mod)
    execute_model = bird_eval_mod.execute_model

    scores: dict[str, int] = {}
    for idx, r in enumerate(records):
        qid = str(r["question_id"])
        db_id = r["db_id"]
        pred_sql = clean_single_line_sql(r.get("predicted_sql", ""))
        gold_sql = str(r["gold_sql"])
        if pred_sql == "ERROR_EMPTY_SQL":
            scores[qid] = 0
            continue
        db_path = str((paths["db_dir"] / db_id / f"{db_id}.sqlite").resolve())
        res = execute_model(pred_sql, gold_sql, db_path, idx, timeout_s)
        scores[qid] = int(res.get("res", 0))
    return scores


def load_and_merge_runs(inputs: list[Path]) -> dict[str, list[dict[str, Any]]]:
    """Load JSONL files, deduplicate by question_id per system, and sort by index."""
    by_system: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for path in inputs:
        for row in load_existing_jsonl(path):
            sys_name = str(row.get("system", "unknown"))
            qid = str(row["question_id"])
            by_system[sys_name][qid] = row

    return {
        sys_name: sorted(qmap.values(), key=lambda r: int(r["index"]))
        for sys_name, qmap in by_system.items()
    }


def generate_reports(
    dataset: str,
    inputs: list[Path],
    out_dir: Path,
    data_dir: Path | None = None,
    seed: int = 42,
    quantization: str | None = None,
    deviations: list[str] | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    runs = load_and_merge_runs(inputs)
    if not runs:
        raise ValueError("No benchmark records found in input JSONL files.")

    parity = assert_run_parity(runs)
    eff_quant = quantization or str(parity["quantization"])
    full_size = FULL_DATASET_SIZES[dataset]

    # Load question text lookup from dataset for the error-analysis sheet
    q_lookup = {q.question_id: q for q in load_dataset(dataset, data_dir=data_dir, compute_difficulty=False)}

    per_q_primary: dict[str, dict[str, int]] = {}
    per_q_secondary: dict[str, dict[str, int]] = {}  # Spider Test-Suite
    official_cli: dict[str, Any] = {}

    for sys_name, recs in runs.items():
        tmp_eval_file = out_dir / f".report_eval_{dataset}_{sys_name}.jsonl"
        official_cli[sys_name] = run_official_evaluators(dataset, recs, tmp_eval_file, data_dir=data_dir)
        if dataset == "spider":
            ex_map, ts_map = score_spider_per_question(recs, data_dir=data_dir)
            per_q_primary[sys_name] = ex_map
            per_q_secondary[sys_name] = ts_map
        else:
            ex_map = score_bird_per_question(recs, data_dir=data_dir)
            per_q_primary[sys_name] = ex_map

    # 1. summary_overall.csv + CLI reconciliation
    overall_rows: list[dict[str, Any]] = []
    any_partial = False
    for sys_name, recs in runs.items():
        n = len(recs)
        is_partial = n < full_size
        if is_partial:
            any_partial = True
        completeness = f"PARTIAL ({n}/{full_size})" if is_partial else f"FULL ({n}/{full_size})"

        ex_map = per_q_primary[sys_name]
        ex_hits = sum(ex_map[str(r["question_id"])] for r in recs)
        ex_pct, ex_lo, ex_hi = wilson_ci(ex_hits, n)

        gold_changed_single_line = sum(1 for r in recs if clean_single_line_sql(r["gold_sql"]) != r["gold_sql"])

        row: dict[str, Any] = {
            "dataset": dataset,
            "system": sys_name,
            "status": completeness,
            "n": n,
            "ex_correct": ex_hits,
            "ex_pct": ex_pct,
            "ex_ci95_low": ex_lo,
            "ex_ci95_high": ex_hi,
        }

        if dataset == "spider":
            cli_ex_info = official_cli[sys_name]["spider_ex"]
            if cli_ex_info["returncode"] != 0 or "all" not in cli_ex_info["parsed"].get("execution", {}):
                raise RuntimeError(f"Official Spider EX CLI failed for '{sys_name}': {cli_ex_info.get('stderr')}")
            cli_ex_ratio = float(cli_ex_info["parsed"]["execution"]["all"])
            cli_ex_pct = round(cli_ex_ratio * 100.0, 2)
            if abs((ex_hits / n) - cli_ex_ratio) > 0.001:
                raise ValueError(
                    f"Spider EX reconciliation mismatch for '{sys_name}': "
                    f"per_question={ex_hits}/{n} ({ex_hits / n:.4f}) vs official_cli={cli_ex_ratio:.3f}"
                )

            ts_map = per_q_secondary[sys_name]
            ts_hits = sum(ts_map[str(r["question_id"])] for r in recs)
            ts_pct, ts_lo, ts_hi = wilson_ci(ts_hits, n)

            cli_ts_info = official_cli[sys_name]["spider_ts"]
            if cli_ts_info["returncode"] != 0 or "all" not in cli_ts_info["parsed"].get("execution", {}):
                raise RuntimeError(f"Official Spider TS CLI failed for '{sys_name}': {cli_ts_info.get('stderr')}")
            cli_ts_ratio = float(cli_ts_info["parsed"]["execution"]["all"])
            cli_ts_pct = round(cli_ts_ratio * 100.0, 2)
            if abs((ts_hits / n) - cli_ts_ratio) > 0.001:
                raise ValueError(
                    f"Spider TS reconciliation mismatch for '{sys_name}': "
                    f"per_question={ts_hits}/{n} ({ts_hits / n:.4f}) vs official_cli={cli_ts_ratio:.3f}"
                )

            row.update({
                "cli_ex_pct": cli_ex_pct,
                "ts_correct": ts_hits,
                "ts_pct": ts_pct,
                "ts_ci95_low": ts_lo,
                "ts_ci95_high": ts_hi,
                "cli_ts_pct": cli_ts_pct,
            })
        else:
            cli_bird_info = official_cli[sys_name]["bird_ex"]
            cli_bird_pct = cli_bird_info["parsed"].get("accuracy_pct", {}).get("total")
            if cli_bird_info["returncode"] != 0 or cli_bird_pct is None:
                if not is_partial:
                    raise RuntimeError(f"Official BIRD EX CLI failed for '{sys_name}': {cli_bird_info.get('stderr')}")
                # Upstream BIRD evaluation.py raises ZeroDivisionError when a tiny partial subset misses a tier
                row["cli_ex_pct"] = "CLI_PARTIAL_TIER_EMPTY"
            else:
                cli_bird_pct = float(cli_bird_pct)
                if abs(ex_pct - cli_bird_pct) > 0.01:
                    raise ValueError(
                        f"BIRD EX reconciliation mismatch for '{sys_name}': "
                        f"per_question={ex_pct:.2f}% ({ex_hits}/{n}) vs official_cli={cli_bird_pct:.2f}%"
                    )
                row["cli_ex_pct"] = round(cli_bird_pct, 2)

        valid_sql = sum(1 for r in recs if r.get("exec_valid_sql"))
        timeouts = sum(1 for r in recs if r.get("timed_out"))
        errors = sum(1 for r in recs if r.get("error"))
        retries = sum(int(r.get("retries") or 0) for r in recs)
        truncations = sum(int(r.get("truncations") or 0) for r in recs)
        context_trimmed = sum(int(r.get("context_trimmed") or 0) for r in recs)
        unverified_warnings = sum(1 for r in recs if r.get("final_status") == "unverified_warning")
        gk_bypass = sum(1 for r in recs if r.get("gk_bypass"))
        zero_row_retries = sum(int(r.get("validator_zero_row_retries") or 0) for r in recs)
        sbx_pred = sum(1 for r in recs if r.get("sandbox_rejected_pred"))
        sbx_gold = sum(1 for r in recs if r.get("sandbox_rejected_gold"))
        sbx_replace_gold = sum(1 for r in recs if r.get("sandbox_replace_fn_gold"))

        row.update({
            "valid_sql_rate_pct": round(valid_sql / max(n, 1) * 100.0, 2),
            "avg_latency_s": round(sum(float(r.get("latency_s") or 0.0) for r in recs) / max(n, 1), 3),
            "avg_llm_calls": round(sum(int(r.get("llm_calls") or 0) for r in recs) / max(n, 1), 3),
            "total_retries": retries,
            "error_count": errors,
            "timeout_count": timeouts,
            "truncation_count": truncations,
            "context_trimmed": context_trimmed,
            "unverified_warnings": unverified_warnings,
            "gk_bypass_count": gk_bypass,
            "validator_zero_row_retries": zero_row_retries,
            "sandbox_rejected_pred": sbx_pred,
            "sandbox_rejected_gold": sbx_gold,
            "sandbox_replace_fn_gold": sbx_replace_gold,
            "gold_changed_by_single_line": gold_changed_single_line,
        })
        overall_rows.append(row)

    _write_csv(out_dir / "summary_overall.csv", overall_rows)

    # 2. summary_by_difficulty.csv
    diff_order = ["easy", "medium", "hard", "extra", "unknown"] if dataset == "spider" else ["simple", "moderate", "challenging", "unknown"]
    diff_rows: list[dict[str, Any]] = []
    for sys_name, recs in runs.items():
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in recs:
            buckets[str(r.get("difficulty", "unknown")).lower()].append(r)
        for diff in diff_order:
            items = buckets.get(diff, [])
            if not items:
                continue
            n = len(items)
            ex_hits = sum(per_q_primary[sys_name][str(r["question_id"])] for r in items)
            ex_pct, ex_lo, ex_hi = wilson_ci(ex_hits, n)
            drow: dict[str, Any] = {
                "dataset": dataset,
                "system": sys_name,
                "difficulty": diff,
                "n": n,
                "ex_correct": ex_hits,
                "ex_pct": ex_pct,
                "ex_ci95_low": ex_lo,
                "ex_ci95_high": ex_hi,
            }
            if dataset == "spider":
                ts_hits = sum(per_q_secondary[sys_name][str(r["question_id"])] for r in items)
                ts_pct, ts_lo, ts_hi = wilson_ci(ts_hits, n)
                drow.update({"ts_correct": ts_hits, "ts_pct": ts_pct, "ts_ci95_low": ts_lo, "ts_ci95_high": ts_hi})
            diff_rows.append(drow)
    _write_csv(out_dir / "summary_by_difficulty.csv", diff_rows)

    # 3. summary_by_database.csv
    db_rows: list[dict[str, Any]] = []
    for sys_name, recs in runs.items():
        buckets = defaultdict(list)
        for r in recs:
            buckets[str(r["db_id"])].append(r)
        for db_id in sorted(buckets.keys()):
            items = buckets[db_id]
            n = len(items)
            ex_hits = sum(per_q_primary[sys_name][str(r["question_id"])] for r in items)
            ex_pct, ex_lo, ex_hi = wilson_ci(ex_hits, n)
            brow: dict[str, Any] = {
                "dataset": dataset,
                "system": sys_name,
                "db_id": db_id,
                "n": n,
                "ex_correct": ex_hits,
                "ex_pct": ex_pct,
                "ex_ci95_low": ex_lo,
                "ex_ci95_high": ex_hi,
            }
            if dataset == "spider":
                ts_hits = sum(per_q_secondary[sys_name][str(r["question_id"])] for r in items)
                ts_pct, ts_lo, ts_hi = wilson_ci(ts_hits, n)
                brow.update({"ts_correct": ts_hits, "ts_pct": ts_pct, "ts_ci95_low": ts_lo, "ts_ci95_high": ts_hi})
            db_rows.append(brow)
    _write_csv(out_dir / "summary_by_database.csv", db_rows)

    # 4. Paired comparisons (pipeline vs baseline, and any ablation pair)
    paired_rows: list[dict[str, Any]] = []
    pairs = [
        ("pipeline", "baseline"),
        ("pipeline_v1", "baseline"),
        ("pipeline", "pipeline_v1"),
        ("pipeline_no_linker", "baseline"),
        ("pipeline", "pipeline_no_linker"),
    ]
    for sys_a, sys_b in pairs:
        if sys_a not in runs or sys_b not in runs:
            continue
        common_ids = [
            str(r["question_id"])
            for r in runs[sys_a]
            if str(r["question_id"]) in per_q_primary[sys_b]
        ]
        if not common_ids:
            continue

        metric_sets = [("EX", per_q_primary)]
        if dataset == "spider":
            metric_sets.append(("TS", per_q_secondary))

        for metric_name, score_dict in metric_sets:
            both_right = only_a = only_b = both_wrong = 0
            for qid in common_ids:
                a_ok = score_dict[sys_a][qid] == 1
                b_ok = score_dict[sys_b][qid] == 1
                if a_ok and b_ok:
                    both_right += 1
                elif a_ok and not b_ok:
                    only_a += 1
                elif not a_ok and b_ok:
                    only_b += 1
                else:
                    both_wrong += 1
            pval = exact_mcnemar_pvalue(only_a, only_b)
            paired_rows.append({
                "dataset": dataset,
                "metric": metric_name,
                "system_a": sys_a,
                "system_b": sys_b,
                "n_common": len(common_ids),
                "both_right": both_right,
                "only_a": only_a,
                "only_b": only_b,
                "both_wrong": both_wrong,
                "mcnemar_exact_p": pval,
            })
    _write_csv(out_dir / "paired_comparison.csv", paired_rows)

    # 5. Error-analysis sheet: random sample (fixed seed) of up to 50 wrong pipeline answers
    err_rows: list[dict[str, Any]] = []
    target_sys = "pipeline" if "pipeline" in runs else next(iter(runs.keys()))
    score_map = per_q_secondary[target_sys] if (dataset == "spider") else per_q_primary[target_sys]
    wrong_recs = [r for r in runs[target_sys] if score_map.get(str(r["question_id"]), 0) == 0]
    rng = random.Random(seed)
    sample_n = min(50, len(wrong_recs))
    sampled_wrong = rng.sample(wrong_recs, sample_n) if sample_n > 0 else []
    for r in sampled_wrong:
        qid = str(r["question_id"])
        q_obj = q_lookup.get(qid)
        err_rows.append({
            "question_id": qid,
            "db_id": r["db_id"],
            "difficulty": r["difficulty"],
            "question": q_obj.question if q_obj else "",
            "gold_sql": r["gold_sql"],
            "predicted_sql": r.get("predicted_sql", ""),
            "error": r.get("error") or "",
            "category": "",
        })
    _write_csv(out_dir / "error_analysis_sample_50.csv", err_rows)

    # 6. Build REPORT.md
    sample_rec = next(iter(next(iter(runs.values()))))
    meta = collect_environment_metadata(
        str(parity["provider"]),
        str(parity["model"]),
        int(parity["seed"]),
        base_url=None,
    )
    dev_list = deviations or [
        "1. Fixed OllamaLLM / get_llm('ollama') to pass model, temperature=0, seed, num_ctx=8192, and raise on 404 instead of silent fallback.",
        "2. Fixed target.py sandbox REPLACE false positive via AST + 'REPLACE INTO' lexical check so SQLite REPLACE() string function is permitted.",
        "3. Fixed target.py sandbox AST check to allow exp.Intersect and exp.Except alongside exp.Select and exp.Union (found 69 Spider and 2 BIRD gold queries blocked otherwise).",
        "4. Isolated benchmark state with aer_enabled=False, empty custom ExperienceBank, and temporary SYSTEM_DB_URL.",
        "5. Enforced PYTHONHASHSEED=0 for deterministic SemanticVectorSchemaRetriever hashing.",
        "6. Added `pipeline_version` (`v1` legacy vs `v2` fixed) and `benchmark_mode=True` (disables the product general-knowledge chat bypass during `v2` benchmark evaluation while leaving `benchmark_mode=False` product behaviour intact).",
    ]

    lines = [
        f"# Benchmark Evaluation Report ({dataset.upper()})",
        "",
    ]
    if any_partial:
        lines.extend([
            f"> **PARTIAL RUN WARNING**: One or more systems have fewer than the full `{dataset}` dev set (`{full_size}` questions). Marked as `PARTIAL` below.",
            "",
        ])

    lines.extend([
        "## Run Header & Reproducibility Metadata",
        f"- **Dataset**: `{dataset}` (full size = `{full_size}`)",
        f"- **Model**: `{parity['model']}` (`{eff_quant}`)",
        f"- **Provider / Server**: `{parity['provider']}` (`{meta['server_version']}`)",
        f"- **Git Commit**: `{meta['git_commit']}`",
        f"- **Verified Parity**: `seed={parity['seed']}`, `temperature={parity['temperature']}`, `num_ctx={parity['num_ctx']}`, `PYTHONHASHSEED={sample_rec.get('pythonhashseed')}`",
        f"- **BIRD Evidence**: `{sample_rec.get('use_evidence')}`",
        f"- **Hardware / OS**: `{meta['gpu']}` | `{meta['platform']}` | Python `{meta['python_version']}`",
        f"- **Report Generated (UTC)**: `{meta['date_utc']}`",
        "",
        "### Deviations & Environment Notes",
        *[f"- {d}" for d in dev_list],
        "",
        "## Overall Results & Official CLI Reconciliation (95% Wilson CIs)",
        "",
    ])

    if dataset == "spider":
        lines.append("| System | Status | Per-Q EX (%) | CLI EX (%) | EX 95% CI | Per-Q TS (%) | CLI TS (%) | TS 95% CI | Valid SQL (%) | Avg Lat (s) | Avg Calls | Retries | Errors | Timeouts |")
        lines.append("| --- | --- | ---: | ---: | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for row in overall_rows:
            lines.append(
                f"| `{row['system']}` | `{row['status']}` | {row['ex_pct']:.2f} | {row['cli_ex_pct']:.2f} | "
                f"[{row['ex_ci95_low']:.2f}, {row['ex_ci95_high']:.2f}] | "
                f"{row['ts_pct']:.2f} | {row['cli_ts_pct']:.2f} | [{row['ts_ci95_low']:.2f}, {row['ts_ci95_high']:.2f}] | "
                f"{row['valid_sql_rate_pct']:.2f} | {row['avg_latency_s']:.3f} | {row['avg_llm_calls']:.2f} | "
                f"{row['total_retries']} | {row['error_count']} | {row['timeout_count']} |"
            )
    else:
        lines.append("| System | Status | Per-Q EX (%) | CLI EX (%) | EX 95% CI | Valid SQL (%) | Avg Lat (s) | Avg Calls | Retries | Errors | Timeouts |")
        lines.append("| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for row in overall_rows:
            cli_str = f"{row['cli_ex_pct']:.2f}" if isinstance(row["cli_ex_pct"], (int, float)) else str(row["cli_ex_pct"])
            lines.append(
                f"| `{row['system']}` | `{row['status']}` | {row['ex_pct']:.2f} | {cli_str} | "
                f"[{row['ex_ci95_low']:.2f}, {row['ex_ci95_high']:.2f}] | "
                f"{row['valid_sql_rate_pct']:.2f} | {row['avg_latency_s']:.3f} | {row['avg_llm_calls']:.2f} | "
                f"{row['total_retries']} | {row['error_count']} | {row['timeout_count']} |"
            )

    lines.extend(["", "## Diagnostic Counters", ""])
    lines.append("| System | Truncations | Context Trimmed | Unverified Warnings | GK Bypass | Val 0-Row Retries | Sandbox Rej Pred | Sandbox Rej Gold | Gold w/ REPLACE() | Gold Changed by Single-Line |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in overall_rows:
        lines.append(
            f"| `{row['system']}` | {row['truncation_count']} | {row['context_trimmed']} | {row['unverified_warnings']} | "
            f"{row['gk_bypass_count']} | {row['validator_zero_row_retries']} | {row['sandbox_rejected_pred']} | "
            f"{row['sandbox_rejected_gold']} | {row['sandbox_replace_fn_gold']} | {row['gold_changed_by_single_line']} |"
        )

    lines.extend(["", "## Accuracy by Difficulty", ""])
    if dataset == "spider":
        lines.append("| System | Difficulty | N | EX Acc (%) | EX 95% CI | TS Acc (%) | TS 95% CI |")
        lines.append("| --- | --- | ---: | ---: | --- | ---: | --- |")
        for row in diff_rows:
            lines.append(
                f"| `{row['system']}` | `{row['difficulty']}` | {row['n']} | {row['ex_pct']:.2f} | "
                f"[{row['ex_ci95_low']:.2f}, {row['ex_ci95_high']:.2f}] | {row['ts_pct']:.2f} | [{row['ts_ci95_low']:.2f}, {row['ts_ci95_high']:.2f}] |"
            )
    else:
        lines.append("| System | Difficulty | N | EX Acc (%) | EX 95% CI |")
        lines.append("| --- | --- | ---: | ---: | --- |")
        for row in diff_rows:
            lines.append(
                f"| `{row['system']}` | `{row['difficulty']}` | {row['n']} | {row['ex_pct']:.2f} | [{row['ex_ci95_low']:.2f}, {row['ex_ci95_high']:.2f}] |"
            )

    if paired_rows:
        lines.extend(["", "## Paired Comparison (McNemar Exact Test)", ""])
        lines.append("| Metric | System A | System B | N | Both Right | Only A | Only B | Both Wrong | Exact McNemar p |")
        lines.append("| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for prow in paired_rows:
            lines.append(
                f"| `{prow['metric']}` | `{prow['system_a']}` | `{prow['system_b']}` | {prow['n_common']} | "
                f"{prow['both_right']} | {prow['only_a']} | {prow['only_b']} | {prow['both_wrong']} | {prow['mcnemar_exact_p']:.6f} |"
            )

    lines.extend(["", "## Generated CSV Artifacts", ""])
    lines.append("- `summary_overall.csv`")
    lines.append("- `summary_by_difficulty.csv`")
    lines.append("- `summary_by_database.csv`")
    lines.append("- `paired_comparison.csv`")
    lines.append(f"- `error_analysis_sample_50.csv` ({sample_n} sampled wrong `{target_sys}` predictions; fill `category` from: `wrong join / wrong column / wrong aggregation / value mismatch / formatting / ambiguous gold / other`)")

    report_path = out_dir / "REPORT.md"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate REPORT.md and CSVs from benchmark JSONL files.")
    parser.add_argument("--dataset", required=True, choices=["spider", "bird"])
    parser.add_argument("--inputs", nargs="+", required=True, help="One or more JSONL files (shards or per-system runs)")
    parser.add_argument("--out-dir", default="results", help="Directory to write REPORT.md and CSVs")
    parser.add_argument("--data-dir", default=None, help="Override benchmark data root")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--quantization", default=None)
    args = parser.parse_args()

    report_path = generate_reports(
        dataset=args.dataset,
        inputs=[Path(p) for p in args.inputs],
        out_dir=Path(args.out_dir),
        data_dir=Path(args.data_dir) if args.data_dir else None,
        seed=args.seed,
        quantization=args.quantization,
    )
    print(f"Generated {report_path}")


if __name__ == "__main__":
    main()
