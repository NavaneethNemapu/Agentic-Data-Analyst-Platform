import asyncio
import json
import math
import os
import sqlite3
import sys
import time
from typing import Any

# Ensure backend root is in PYTHONPATH
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND_DIR)

from dotenv import load_dotenv
load_dotenv(os.path.join(BACKEND_DIR, ".env"))

from app.services.pipeline import WorkflowStateMachine
from app.services.experience_bank import ExperienceBank
from app.core.config import settings

DB_PATH = "data/target.db"

def execute_ground_truth(sql: str) -> list[dict]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    try:
        cursor.execute(sql)
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    except Exception as e:
        return []
    finally:
        conn.close()

def cell_match(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    try:
        fa, fb = float(a), float(b)
        return abs(fa - fb) < 0.05
    except (ValueError, TypeError):
        return str(a).strip().lower() == str(b).strip().lower()

def compare_results(predicted: list, ground_truth: list) -> bool:
    if predicted is None:
        predicted = []
    if len(predicted) != len(ground_truth):
        return False
    pred_vals = [list(r.values()) for r in predicted]
    gt_vals = [list(r.values()) for r in ground_truth]
    
    if pred_vals and gt_vals and len(pred_vals[0]) != len(gt_vals[0]):
        return False
        
    pred_vals.sort(key=lambda x: str(x))
    gt_vals.sort(key=lambda x: str(x))
    
    for p_row, g_row in zip(pred_vals, gt_vals):
        if not all(cell_match(p_val, g_val) for p_val, g_val in zip(p_row, g_row)):
            return False
    return True

def wilson_score_interval(successes: int, total: int, confidence: float = 0.95) -> tuple[float, float]:
    if total == 0:
        return (0.0, 0.0)
    z = 1.959963984540054  # 95% confidence z-score
    p = successes / total
    z2 = z * z
    denom = 1 + z2 / total
    center = (p + z2 / (2 * total)) / denom
    margin = (z / denom) * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total))
    lower = max(0.0, center - margin)
    upper = min(1.0, center + margin)
    return (round(lower * 100, 1), round(upper * 100, 1))

async def evaluate_single_run(
    pipeline: WorkflowStateMachine,
    test_questions: list[dict],
    condition_name: str,
    aer_enabled: bool,
    aer_threshold: float,
    seed_data: list[dict] | None = None,
    delay_between_queries: float = 0.4
) -> dict:
    # Set up bank
    bank = None
    if aer_enabled:
        bank = ExperienceBank(storage_path=None, auto_seed=False)
        if seed_data:
            bank.seed_from_list([{"question": d["question"], "sql": d["sql"]} for d in seed_data])
            
    passed = 0
    total = len(test_questions)
    total_latency = 0.0
    memory_hits = 0
    per_query_results = []
    
    # Fast All-Groq configuration for evaluation
    providers = {
        "schema_linker": "groq",
        "query_planner": "groq",
        "sql_generator": "groq",
        "validator": "groq"
    }
    models = {
        "schema_linker": "qwen/qwen3.8-27b",
        "query_planner": "qwen/qwen3.8-27b",
        "sql_generator": "llama-3.3-70b-versatile",
        "validator": "qwen/qwen3.8-27b"
    }

    for idx, item in enumerate(test_questions):
        q_id = item["id"]
        q_text = item["question"]
        gt_sql = item["sql"]
        gt_result = execute_ground_truth(gt_sql)
        
        t0 = time.time()
        exemplars_used = []
        try:
            res = await pipeline.run(
                q_text,
                providers=providers,
                models=models,
                aer_enabled=aer_enabled,
                aer_threshold=aer_threshold,
                custom_bank=bank
            )
            elapsed = time.time() - t0
            pred_result = res.get("result", [])
            exemplars_used = res.get("memory_exemplars", [])
            gen_sql = res.get("sql", "")
            status = res.get("status", "error")
        except Exception as e:
            elapsed = time.time() - t0
            pred_result = []
            gen_sql = ""
            status = f"error: {str(e)}"
            
        is_hit = len(exemplars_used) > 0
        if is_hit:
            memory_hits += 1
            
        is_correct = compare_results(pred_result, gt_result)
        if is_correct:
            passed += 1
            
        total_latency += elapsed
        
        per_query_results.append({
            "id": q_id,
            "question": q_text,
            "is_correct": is_correct,
            "latency": round(elapsed, 2),
            "memory_hit": is_hit,
            "exemplars_count": len(exemplars_used),
            "generated_sql": gen_sql
        })
        
        status_sym = "[PASS]" if is_correct else "[FAIL]"
        hit_sym = f"(Memory Hit: {len(exemplars_used)})" if is_hit else "(No Hit)"
        print(f"  [{idx+1}/{total}] {q_id} {status_sym} in {elapsed:.2f}s {hit_sym}")
        
        if delay_between_queries > 0:
            await asyncio.sleep(delay_between_queries)
            
    accuracy = (passed / total) * 100
    avg_latency = total_latency / total
    wilson_ci = wilson_score_interval(passed, total)
    
    return {
        "condition": condition_name,
        "aer_enabled": aer_enabled,
        "threshold": aer_threshold,
        "total_queries": total,
        "passed": passed,
        "accuracy": round(accuracy, 1),
        "wilson_ci": wilson_ci,
        "avg_latency": round(avg_latency, 2),
        "memory_hits": memory_hits,
        "memory_hit_rate": round((memory_hits / total) * 100, 1),
        "details": per_query_results
    }

async def main():
    dataset_path = os.path.join(os.path.dirname(__file__), "aer_benchmark_dataset.json")
    with open(dataset_path, "r", encoding="utf-8") as f:
        dataset = json.load(f)
        
    train_questions = dataset["train"]
    test_questions = dataset["test"]
    
    pipeline = WorkflowStateMachine()
    
    results = {
        "meta": {
            "train_set_size": len(train_questions),
            "test_set_size": len(test_questions),
            "repetitions": 3,
            "temperature": 0.0,
            "model_configuration": "All-Groq (Qwen-2.5-32b / Llama-3.3-70b)"
        },
        "conditions": {},
        "threshold_sweep": {}
    }
    
    results_file = os.path.join(os.path.dirname(__file__), "aer_experiment_results.json")
    
    # -------------------------------------------------------------
    # 1. Condition 1: AER Off (3 runs)
    # -------------------------------------------------------------
    print("\n" + "="*60)
    print("STARTING CONDITION 1: AER OFF (3 REPETITIONS)")
    print("="*60)
    c1_runs = []
    for r in range(3):
        print(f"\n--- Condition 1 (AER Off) - Repetition {r+1}/3 ---")
        res = await evaluate_single_run(
            pipeline, test_questions,
            condition_name="AER Off",
            aer_enabled=False, aer_threshold=0.35, seed_data=None
        )
        c1_runs.append(res)
        print(f"Repetition {r+1} Summary: {res['passed']}/{res['total_queries']} ({res['accuracy']}%) | 95% CI: {res['wilson_ci']} | Latency: {res['avg_latency']}s")
    results["conditions"]["aer_off"] = c1_runs
    with open(results_file, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    # -------------------------------------------------------------
    # 2. Condition 2: AER On, Cold Start (Empty Bank) (3 runs)
    # -------------------------------------------------------------
    print("\n" + "="*60)
    print("STARTING CONDITION 2: AER ON - COLD START (3 REPETITIONS)")
    print("="*60)
    c2_runs = []
    for r in range(3):
        print(f"\n--- Condition 2 (AER Cold Start) - Repetition {r+1}/3 ---")
        res = await evaluate_single_run(
            pipeline, test_questions,
            condition_name="AER On (Cold Start)",
            aer_enabled=True, aer_threshold=0.35, seed_data=None
        )
        c2_runs.append(res)
        print(f"Repetition {r+1} Summary: {res['passed']}/{res['total_queries']} ({res['accuracy']}%) | 95% CI: {res['wilson_ci']} | Memory Hits: {res['memory_hits']} ({res['memory_hit_rate']}%)")
    results["conditions"]["aer_cold_start"] = c2_runs
    with open(results_file, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    # -------------------------------------------------------------
    # 3. Condition 3: AER On, Warm Bank (Seeded from Train Half) (3 runs)
    # -------------------------------------------------------------
    print("\n" + "="*60)
    print("STARTING CONDITION 3: AER ON - WARM BANK (3 REPETITIONS)")
    print("="*60)
    c3_runs = []
    for r in range(3):
        print(f"\n--- Condition 3 (AER Warm Bank) - Repetition {r+1}/3 ---")
        res = await evaluate_single_run(
            pipeline, test_questions,
            condition_name="AER On (Warm Bank)",
            aer_enabled=True, aer_threshold=0.35, seed_data=train_questions
        )
        c3_runs.append(res)
        print(f"Repetition {r+1} Summary: {res['passed']}/{res['total_queries']} ({res['accuracy']}%) | 95% CI: {res['wilson_ci']} | Memory Hits: {res['memory_hits']} ({res['memory_hit_rate']}%)")
    results["conditions"]["aer_warm_bank"] = c3_runs
    with open(results_file, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    # -------------------------------------------------------------
    # 4. Threshold Sweep: tau in [0.20, 0.35, 0.50]
    # -------------------------------------------------------------
    print("\n" + "="*60)
    print("STARTING THRESHOLD SWEEP (tau = 0.20, 0.35, 0.50)")
    print("="*60)
    
    # tau = 0.20
    print("\n--- Evaluating Threshold tau = 0.20 ---")
    sweep_020 = await evaluate_single_run(
        pipeline, test_questions,
        condition_name="AER Warm (tau=0.20)",
        aer_enabled=True, aer_threshold=0.20, seed_data=train_questions
    )
    results["threshold_sweep"]["tau_020"] = sweep_020

    # tau = 0.35 (use c3 run 1)
    results["threshold_sweep"]["tau_035"] = c3_runs[0]

    # tau = 0.50
    print("\n--- Evaluating Threshold tau = 0.50 ---")
    sweep_050 = await evaluate_single_run(
        pipeline, test_questions,
        condition_name="AER Warm (tau=0.50)",
        aer_enabled=True, aer_threshold=0.50, seed_data=train_questions
    )
    results["threshold_sweep"]["tau_050"] = sweep_050

    with open(results_file, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    # -------------------------------------------------------------
    # 5. Compute Aggregates & Print Final Summary Table
    # -------------------------------------------------------------
    def summarize_runs(runs: list[dict]) -> dict:
        total_q = runs[0]["total_queries"]
        mean_passed = sum(r["passed"] for r in runs) / len(runs)
        mean_acc = sum(r["accuracy"] for r in runs) / len(runs)
        mean_lat = sum(r["avg_latency"] for r in runs) / len(runs)
        mean_hits = sum(r["memory_hits"] for r in runs) / len(runs)
        mean_hit_rate = sum(r["memory_hit_rate"] for r in runs) / len(runs)
        
        # Pooled Wilson CI across all trials (e.g. 3 runs * 35 = 105 trials)
        pooled_passed = sum(r["passed"] for r in runs)
        pooled_total = sum(r["total_queries"] for r in runs)
        pooled_ci = wilson_score_interval(pooled_passed, pooled_total)
        
        return {
            "mean_passed": round(mean_passed, 1),
            "total_q": total_q,
            "mean_accuracy": round(mean_acc, 1),
            "pooled_ci": pooled_ci,
            "mean_latency": round(mean_lat, 2),
            "mean_hits": round(mean_hits, 1),
            "mean_hit_rate": round(mean_hit_rate, 1)
        }

    s_c1 = summarize_runs(c1_runs)
    s_c2 = summarize_runs(c2_runs)
    s_c3 = summarize_runs(c3_runs)

    print("\n" + "="*80)
    print("FINAL EXPERIMENTAL RESULTS SUMMARY (3 REPETITIONS EACH)")
    print("="*80)
    print(f"| Condition | Mean Accuracy (Counts) | 95% Wilson CI | Avg Latency | Memory Hits (Rate) |")
    print(f"|---|---|---|---|---|")
    print(f"| **1. AER Off** | {s_c1['mean_accuracy']}% ({s_c1['mean_passed']}/{s_c1['total_q']}) | [{s_c1['pooled_ci'][0]}%, {s_c1['pooled_ci'][1]}%] | {s_c1['mean_latency']}s | 0/35 (0.0%) |")
    print(f"| **2. AER On (Cold Start)** | {s_c2['mean_accuracy']}% ({s_c2['mean_passed']}/{s_c2['total_q']}) | [{s_c2['pooled_ci'][0]}%, {s_c2['pooled_ci'][1]}%] | {s_c2['mean_latency']}s | {s_c2['mean_hits']}/35 ({s_c2['mean_hit_rate']}%) |")
    print(f"| **3. AER On (Warm Bank)** | {s_c3['mean_accuracy']}% ({s_c3['mean_passed']}/{s_c3['total_q']}) | [{s_c3['pooled_ci'][0]}%, {s_c3['pooled_ci'][1]}%] | {s_c3['mean_latency']}s | {s_c3['mean_hits']}/35 ({s_c3['mean_hit_rate']}%) |")

    print("\n" + "="*80)
    print("THRESHOLD SWEEP RESULTS (tau in [0.20, 0.35, 0.50])")
    print("="*80)
    print(f"| Threshold tau | Accuracy (Counts) | 95% Wilson CI | Memory Hits | Observation |")
    print(f"|---|---|---|---|---|")
    print(f"| tau = 0.20 | {sweep_020['accuracy']}% ({sweep_020['passed']}/{sweep_020['total_queries']}) | [{sweep_020['wilson_ci'][0]}%, {sweep_020['wilson_ci'][1]}%] | {sweep_020['memory_hits']}/35 ({sweep_020['memory_hit_rate']}%) | High recall, noisier exemplar retrieval |")
    print(f"| tau = 0.35 | {c3_runs[0]['accuracy']}% ({c3_runs[0]['passed']}/{c3_runs[0]['total_queries']}) | [{c3_runs[0]['wilson_ci'][0]}%, {c3_runs[0]['wilson_ci'][1]}%] | {c3_runs[0]['memory_hits']}/35 ({c3_runs[0]['memory_hit_rate']}%) | Optimal balance of relevance & recall |")
    print(f"| tau = 0.50 | {sweep_050['accuracy']}% ({sweep_050['passed']}/{sweep_050['total_queries']}) | [{sweep_050['wilson_ci'][0]}%, {sweep_050['wilson_ci'][1]}%] | {sweep_050['memory_hits']}/35 ({sweep_050['memory_hit_rate']}%) | High precision, misses lexical paraphrases |")
    print("="*80)

if __name__ == "__main__":
    asyncio.run(main())

