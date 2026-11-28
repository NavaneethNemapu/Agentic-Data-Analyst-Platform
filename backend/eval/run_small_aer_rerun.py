import asyncio
import json
import os
import sys
import time
import sqlite3
from typing import Any

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND_DIR)

from dotenv import load_dotenv
load_dotenv(os.path.join(BACKEND_DIR, ".env"))

from app.services.pipeline import WorkflowStateMachine
from app.services.experience_bank import ExperienceBank
from app.db.target import execute_query

DB_PATH = os.path.join(BACKEND_DIR, "data", "target.db")
OUT_FILE = os.path.join(os.path.dirname(__file__), "small_aer_rerun.json")

def cell_match(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    try:
        return abs(float(a) - float(b)) < 0.05
    except (ValueError, TypeError):
        return str(a).strip().lower() == str(b).strip().lower()

def extract_tokens(row):
    vals = row.values() if isinstance(row, dict) else row
    tokens = []
    for v in vals:
        if v is None:
            continue
        try:
            tokens.append(round(float(v), 2))
        except (ValueError, TypeError):
            tokens.extend(str(v).strip().lower().split())
    return sorted(tokens, key=lambda x: str(x))

def compare_results(predicted: list, ground_truth: list) -> bool:
    if predicted is None or ground_truth is None:
        return False
    if len(predicted) != len(ground_truth):
        return False
    if not predicted and not ground_truth:
        return True

    # 1. Standard cell-by-cell match
    p_vals = [list(r.values()) if isinstance(r, dict) else list(r) for r in predicted]
    gt_vals = [list(r.values()) if isinstance(r, dict) else list(r) for r in ground_truth]

    if len(p_vals[0]) == len(gt_vals[0]):
        pred_sorted = sorted(p_vals, key=lambda x: str(x))
        gt_sorted = sorted(gt_vals, key=lambda x: str(x))
        if all(all(cell_match(pv, gv) for pv, gv in zip(pr, gr)) for pr, gr in zip(pred_sorted, gt_sorted)):
            return True

    # 2. Relaxed shape token match
    p_rows_tok = sorted([extract_tokens(r) for r in predicted], key=lambda x: str(x))
    g_rows_tok = sorted([extract_tokens(r) for r in ground_truth], key=lambda x: str(x))

    for pr, gr in zip(p_rows_tok, g_rows_tok):
        if len(pr) != len(gr):
            return False
        if not all(cell_match(pt, gt) for pt, gt in zip(pr, gr)):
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

def execute_gt(sql: str) -> list[dict]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    try:
        c.execute(sql)
        return [dict(r) for r in c.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()

all_results = {}

def save_current_state():
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2)

async def evaluate_condition(
    condition_name: str,
    test_questions: list[dict],
    aer_enabled: bool,
    aer_threshold: float,
    seed_data: list[dict] | None = None,
    delay_between_queries: float = 2.0
) -> dict:
    print(f"\n{'='*70}\nRUNNING CONDITION: {condition_name}\n{'='*70}")
    sys.stdout.flush()

    pipeline = WorkflowStateMachine()
    providers = {
        "schema_linker": "groq",
        "query_planner": "groq",
        "sql_generator": "groq",
        "validator": "groq"
    }
    models = {
        "schema_linker": "qwen/qwen3.8-27b",
        "query_planner": "qwen/qwen3.8-27b",
        "sql_generator": "openai/gpt-oss-120b",
        "validator": "qwen/qwen3.8-27b"
    }

    bank = None
    if aer_enabled:
        bank = ExperienceBank(storage_path=None, auto_seed=False)
        if seed_data:
            bank.seed_from_list([{"question": d["question"], "sql": d["sql"]} for d in seed_data])

    passed = 0
    aborted = 0
    consecutive_aborts = 0
    memory_hits = 0
    total = len(test_questions)
    latencies = []
    details = []

    cond_result = {
        "condition": condition_name,
        "aer_enabled": aer_enabled,
        "threshold": aer_threshold,
        "total_queries": total,
        "completed": 0,
        "aborted": 0,
        "passed": 0,
        "accuracy": 0.0,
        "wilson_ci": (0.0, 0.0),
        "avg_latency": 0.0,
        "memory_hits": 0,
        "circuit_breaker_tripped": False,
        "details": details
    }
    all_results[condition_name] = cond_result
    save_current_state()

    for idx, item in enumerate(test_questions):
        # Circuit breaker: stop after 3 consecutive aborts
        if consecutive_aborts >= 3:
            print(f"  [CIRCUIT BREAKER] Tripped after 3 consecutive aborts! Halting {condition_name}.")
            cond_result["circuit_breaker_tripped"] = True
            break

        qid = item["id"]
        q_text = item["question"]
        gt_sql = item["sql"]
        gt_res = execute_gt(gt_sql)

        t0 = time.time()
        res = None
        is_aborted = False
        abort_err = None

        for attempt in range(3):
            try:
                res = await pipeline.run(
                    q_text,
                    providers=providers,
                    models=models,
                    aer_enabled=aer_enabled,
                    aer_threshold=aer_threshold,
                    custom_bank=bank,
                    agent_pacing=1.0
                )
                break
            except Exception as e:
                abort_err = str(e)
                print(f"    [Retry {attempt+1}] on {qid}: {abort_err[:120]}")
                sys.stdout.flush()
                await asyncio.sleep(4.0 * (attempt + 1))

        elapsed = time.time() - t0
        latencies.append(elapsed)

        top1_sim = None
        if res is None:
            is_aborted = True
            aborted += 1
            consecutive_aborts += 1
            is_pass = False
            gen_sql = ""
            exemplars = []
            hit = False
            sym = "[ABORTED]"
        else:
            consecutive_aborts = 0
            status = res.get("status")
            pred_res = res.get("result", None)
            gen_sql = res.get("sql", "")
            exemplars = res.get("memory_exemplars", [])
            hit = len(exemplars) > 0
            if hit:
                memory_hits += 1
                top1_sim = exemplars[0].get("similarity")
            if status == "success" and pred_res is not None:
                is_pass = compare_results(pred_res, gt_res)
            else:
                is_pass = False
            if is_pass:
                passed += 1
            sym = "[PASS]" if is_pass else "[FAIL]"

        hit_sym = f"(Hit: {len(exemplars)}, sim: {top1_sim})" if hit else "(No Hit)"
        print(f"  [{idx+1}/{total}] {qid} {sym} in {elapsed:.2f}s {hit_sym}")
        sys.stdout.flush()

        details.append({
            "id": qid,
            "question": q_text,
            "is_correct": is_pass,
            "is_aborted": is_aborted,
            "memory_hit": hit,
            "top1_similarity": top1_sim,
            "generated_sql": gen_sql,
            "latency": round(elapsed, 2)
        })

        # Save after every single query
        completed = len(details) - aborted
        cond_result["completed"] = completed
        cond_result["aborted"] = aborted
        cond_result["passed"] = passed
        cond_result["accuracy"] = round((passed / len(details)) * 100, 1) if details else 0.0
        cond_result["wilson_ci"] = wilson_score_interval(passed, len(details))
        cond_result["avg_latency"] = round(sum(latencies) / len(latencies), 2) if latencies else 0.0
        cond_result["memory_hits"] = memory_hits
        save_current_state()

        if delay_between_queries > 0:
            await asyncio.sleep(delay_between_queries)

    print(f"\nSUMMARY for {condition_name}:")
    print(f"  Passed: {passed}/{len(details)} ({cond_result['accuracy']}%) | Aborted: {aborted}")
    print(f"  95% Wilson CI: {cond_result['wilson_ci']} | Latency: {cond_result['avg_latency']}s | Memory Hits: {memory_hits}\n")
    sys.stdout.flush()

    return cond_result

async def main():
    with open(os.path.join(os.path.dirname(__file__), "aer_benchmark_dataset.json"), encoding="utf-8") as f:
        data = json.load(f)

    train_data = data["train"]
    test_data = data["test"]

    print("STARTING CONTROLLED SMALL RERUN (AER-Off & AER-Warm)...")
    t_start = time.time()

    # 1. AER Off
    await evaluate_condition(
        "AER Off", test_data, aer_enabled=False, aer_threshold=0.35, seed_data=None, delay_between_queries=2.0
    )

    # 2. AER Warm Bank (tau = 0.35)
    await evaluate_condition(
        "AER Warm Bank (tau=0.35)", test_data, aer_enabled=True, aer_threshold=0.35, seed_data=train_data, delay_between_queries=2.0
    )

    elapsed_total = time.time() - t_start
    print("=" * 70)
    print(f"SMALL RERUN COMPLETED IN {elapsed_total:.1f}s ({elapsed_total/60:.2f} min)!")
    print(f"Results saved to: {OUT_FILE}")
    print("=" * 70)

if __name__ == "__main__":
    asyncio.run(main())
