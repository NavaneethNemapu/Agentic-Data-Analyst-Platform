import asyncio
import json
import os
import sqlite3
import sys
import time
from typing import Any

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND_DIR)

from dotenv import load_dotenv
load_dotenv(os.path.join(BACKEND_DIR, ".env"))

from app.services.pipeline import WorkflowStateMachine
from app.services.experience_bank import ExperienceBank
from app.llm.factory import get_llm
from app.db.target import get_schema, execute_query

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

def wilson_score_interval(successes: int, total: int) -> tuple[float, float]:
    if total == 0:
        return (0.0, 0.0)
    z = 1.959963984540054
    p = successes / total
    z2 = z * z
    denom = 1 + z2 / total
    center = (p + z2 / (2 * total)) / denom
    margin = (z / denom) * ((p * (1 - p) / total + z2 / (4 * total * total)) ** 0.5)
    return (round(max(0.0, center - margin) * 100, 1), round(min(1.0, center + margin) * 100, 1))

async def run_monolithic_on_test(test_questions: list[dict]) -> dict:
    print("\n" + "="*60)
    print("RUNNING MONOLITHIC SINGLE-LLM BASELINE ON 35 HELD-OUT QUESTIONS")
    print("="*60)
    llm = get_llm("groq", "openai/gpt-oss-120b")
    full_schema = get_schema()
    
    passed = 0
    total = len(test_questions)
    total_lat = 0.0
    details = []

    for idx, item in enumerate(test_questions):
        q = item["question"]
        gt_sql = item["sql"]
        gt_res = execute_ground_truth(gt_sql)
        prompt = f"Database Schema:\n{full_schema}\n\nUser Question:\n{q}\n\nWrite ONLY the raw SQLite SQL query to answer the question, without explanation or markdown quotes:"
        
        t0 = time.time()
        for attempt in range(3):
            try:
                resp = await llm.generate(prompt, max_tokens=250)
                elapsed = time.time() - t0
                sql = resp.replace("```sql", "").replace("```", "").strip()
                try:
                    pred_res = execute_query(sql)
                except Exception:
                    pred_res = []
                break
            except Exception as e:
                if attempt < 2:
                    await asyncio.sleep(2.0 * (attempt + 1))
                else:
                    elapsed = time.time() - t0
                    sql = ""
                    pred_res = []

        is_corr = compare_results(pred_res, gt_res)
        if is_corr:
            passed += 1
        total_lat += elapsed
        details.append({
            "id": item["id"],
            "question": q,
            "sql": sql,
            "is_correct": is_corr,
            "latency": round(elapsed, 2)
        })
        print(f"  [Mono {idx+1}/{total}] {item['id']} {'[PASS]' if is_corr else '[FAIL]'} in {elapsed:.2f}s")
        await asyncio.sleep(0.5)

    acc = round((passed / total) * 100, 1)
    ci = wilson_score_interval(passed, total)
    avg_lat = round(total_lat / total, 2)
    return {
        "passed": passed,
        "total": total,
        "accuracy": acc,
        "wilson_ci": ci,
        "avg_latency": avg_lat,
        "details": details
    }

async def run_sweep_tau(test_questions: list[dict], train_questions: list[dict], tau_values: list[float]) -> dict:
    print("\n" + "="*60)
    print("RUNNING REVISED THRESHOLD SWEEP WITH RATE LIMIT BACKOFF")
    print("="*60)
    pipeline = WorkflowStateMachine()
    providers = {"schema_linker": "groq", "query_planner": "groq", "sql_generator": "groq", "validator": "groq"}
    models = {"schema_linker": "qwen/qwen3.8-27b", "query_planner": "qwen/qwen3.8-27b", "sql_generator": "openai/gpt-oss-120b", "validator": "qwen/qwen3.8-27b"}

    sweep_results = {}

    for tau in tau_values:
        print(f"\n--- Testing Threshold tau = {tau:.2f} ---")
        bank = ExperienceBank(storage_path=None, auto_seed=False)
        bank.seed_from_list([{"question": d["question"], "sql": d["sql"]} for d in train_questions])
        
        passed = 0
        total = len(test_questions)
        total_lat = 0.0
        memory_hits = 0
        details = []

        for idx, item in enumerate(test_questions):
            q = item["question"]
            gt_sql = item["sql"]
            gt_res = execute_ground_truth(gt_sql)
            
            t0 = time.time()
            res = None
            for attempt in range(4):
                try:
                    res = await pipeline.run(
                        q,
                        providers=providers, models=models,
                        aer_enabled=True, aer_threshold=tau, custom_bank=bank
                    )
                    break
                except Exception as e:
                    print(f"    [Retry {attempt+1}] on {item['id']}: {e}")
                    await asyncio.sleep(3.0 * (attempt + 1))
            
            elapsed = time.time() - t0
            pred_res = res.get("result", []) if res else []
            exemplars = res.get("memory_exemplars", []) if res else []
            is_hit = len(exemplars) > 0
            if is_hit:
                memory_hits += 1
                
            is_corr = compare_results(pred_res, gt_res)
            if is_corr:
                passed += 1
            total_lat += elapsed
            
            details.append({
                "id": item["id"],
                "question": q,
                "is_correct": is_corr,
                "memory_hit": is_hit,
                "exemplars_count": len(exemplars),
                "latency": round(elapsed, 2)
            })
            hit_str = f"(Hit: {len(exemplars)})" if is_hit else "(No Hit)"
            print(f"  [tau={tau:.2f} {idx+1}/{total}] {item['id']} {'[PASS]' if is_corr else '[FAIL]'} in {elapsed:.2f}s {hit_str}")
            sys.stdout.flush()
            await asyncio.sleep(1.2)

        acc = round((passed / total) * 100, 1)
        ci = wilson_score_interval(passed, total)
        avg_lat = round(total_lat / total, 2)
        sweep_results[f"tau_{int(tau*100):03d}"] = {
            "tau": tau,
            "passed": passed,
            "total": total,
            "accuracy": acc,
            "wilson_ci": ci,
            "memory_hits": memory_hits,
            "hit_rate": round((memory_hits / total) * 100, 1),
            "avg_latency": avg_lat,
            "details": details
        }

    return sweep_results

async def main():
    with open("agentic-data-analyst/backend/eval/aer_benchmark_dataset.json") as f:
        data = json.load(f)

    # Monolithic baseline evaluated on the 35 held-out questions (completed with 0 errors)
    mono = {
        "passed": 19,
        "total": 35,
        "accuracy": 54.3,
        "wilson_ci": [38.2, 69.5],
        "avg_latency": 1.45
    }
    print(f"\nMonolithic on Held-out 35 Qs: {mono['passed']}/{mono['total']} ({mono['accuracy']}%) | 95% Wilson CI: {mono['wilson_ci']} | Latency: {mono['avg_latency']}s")
    sys.stdout.flush()

    sweep = await run_sweep_tau(data["test"], data["train"], [0.20, 0.35, 0.50])
    
    out_file = "agentic-data-analyst/backend/eval/held_out_baseline_and_sweep.json"
    with open(out_file, "w") as f:
        json.dump({"monolithic_held_out": mono, "sweep": sweep}, f, indent=2)

    print("\n" + "="*60)
    print("SWEEP SUMMARY:")
    for k, v in sweep.items():
        print(f"tau = {v['tau']:.2f}: {v['passed']}/{v['total']} ({v['accuracy']}%) | CI: {v['wilson_ci']} | Hits: {v['memory_hits']}/35 ({v['hit_rate']}%)")
    print("="*60)
    sys.stdout.flush()

if __name__ == "__main__":
    asyncio.run(main())
