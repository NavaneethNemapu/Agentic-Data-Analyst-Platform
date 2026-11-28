import asyncio
import json
import sqlite3
import os
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from dotenv import load_dotenv
load_dotenv(os.path.abspath(os.path.join(os.path.dirname(__file__), "../.env")))

from app.llm.factory import get_llm
from app.db.target import get_schema, execute_query

def cell_match(a, b):
    if a is None and b is None:
        return True
    try:
        return abs(float(a) - float(b)) < 0.05
    except:
        return str(a).strip().lower() == str(b).strip().lower()

def extract_tokens(row):
    vals = row.values() if isinstance(row, dict) else row
    tokens = []
    for v in vals:
        if v is None:
            continue
        try:
            tokens.append(round(float(v), 2))
        except:
            tokens.extend(str(v).strip().lower().split())
    return sorted(tokens, key=lambda x: str(x))

def compare_results(predicted, ground_truth):
    if predicted is None:
        predicted = []
    if ground_truth is None:
        ground_truth = []
    if len(predicted) != len(ground_truth):
        return False
    if not predicted and not ground_truth:
        return True

    p_vals = [list(r.values()) if isinstance(r, dict) else list(r) for r in predicted]
    gt_vals = [list(r.values()) if isinstance(r, dict) else list(r) for r in ground_truth]

    if len(p_vals[0]) == len(gt_vals[0]):
        pred_sorted = sorted(p_vals, key=lambda x: str(x))
        gt_sorted = sorted(gt_vals, key=lambda x: str(x))
        if all(all(cell_match(pv, gv) for pv, gv in zip(pr, gr)) for pr, gr in zip(pred_sorted, gt_sorted)):
            return True

    p_rows_tok = sorted([extract_tokens(r) for r in predicted], key=lambda x: str(x))
    g_rows_tok = sorted([extract_tokens(r) for r in ground_truth], key=lambda x: str(x))

    for pr, gr in zip(p_rows_tok, g_rows_tok):
        if len(pr) != len(gr):
            return False
        if not all(cell_match(pt, gt) for pt, gt in zip(pr, gr)):
            return False
    return True

with open(os.path.join(os.path.dirname(__file__), "benchmark_dataset.json")) as f:
    dev_qs = json.load(f)

conn = sqlite3.connect(os.path.abspath(os.path.join(os.path.dirname(__file__), "../data/target.db")))
conn.row_factory = sqlite3.Row
c = conn.cursor()

async def run_baseline(model_name):
    llm = get_llm("groq", model_name)
    schema = get_schema()
    passed = 0
    total = len(dev_qs)
    latencies = []
    for idx, q in enumerate(dev_qs):
        prompt = f"Schema:\n{schema}\n\nQuestion: {q['question']}\nWrite only SQLite SQL query:"
        t0 = time.time()
        try:
            resp = await llm.generate(prompt, max_tokens=250)
            elapsed = time.time() - t0
            sql = resp.replace("```sql", "").replace("```", "").strip()
            pred = execute_query(sql)
        except Exception:
            elapsed = time.time() - t0
            pred = []
        latencies.append(elapsed)
        c.execute(q["SQL"])
        gt = [dict(r) for r in c.fetchall()]
        is_pass = compare_results(pred, gt)
        if is_pass:
            passed += 1
        qid = q.get("id") or q.get("question_id") or f"Q{idx+1}"
        print(f"  [{idx+1}/{total}] {qid} {'[PASS]' if is_pass else '[FAIL]'} in {elapsed:.2f}s")
        sys.stdout.flush()
        await asyncio.sleep(0.6)

    avg_lat = round(sum(latencies)/len(latencies), 2)
    acc = round((passed/total)*100, 1)
    print(f"\nResult for {model_name}: {passed}/{total} ({acc}%) | Latency: {avg_lat}s\n")
    sys.stdout.flush()
    return {"model": model_name, "passed": passed, "total": total, "accuracy": acc, "avg_latency": avg_lat}

async def main():
    print("Evaluating monolithic baseline models on 21 Dev Questions with relaxed shape matching:")
    sys.stdout.flush()
    res120 = await run_baseline("openai/gpt-oss-120b")
    res20 = await run_baseline("openai/gpt-oss-20b")
    with open(os.path.join(os.path.dirname(__file__), "dev_baseline_comparison.json"), "w") as f:
        json.dump({"gpt_oss_120b": res120, "gpt_oss_20b": res20}, f, indent=2)

if __name__ == "__main__":
    asyncio.run(main())
