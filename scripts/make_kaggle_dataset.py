"""Build and verify a minimal private Kaggle Dataset bundle under ./kaggle_upload/benchmarks/."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from eval.benchmark.loaders import load_dataset, resolve_dataset_paths  # noqa: E402
from eval.benchmark.report import score_bird_per_question, score_spider_per_question  # noqa: E402

SKIP_SUFFIXES = {".zip", ".db-journal"}
SKIP_NAMES = {".DS_Store", "Thumbs.db", ".env"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def parse_runlog_hashes(runlog_path: Path) -> dict[str, str]:
    """Extract expected SHA-256 hashes recorded in RUNLOG.md."""
    hashes: dict[str, str] = {}
    if not runlog_path.is_file():
        return hashes
    pattern = re.compile(r"\|\s*`([^`]+)`\s*\|\s*[\d,]+\s*\|\s*`([0-9a-f]{64})`\s*\|")
    for line in runlog_path.read_text(encoding="utf-8").splitlines():
        m = pattern.search(line)
        if m:
            hashes[m.group(1).replace("\\", "/")] = m.group(2)
    return hashes


def copy_clean_tree(src_dir: Path, dst_dir: Path) -> None:
    """Copy a database directory excluding archives, journals, .env, and OS metadata."""
    for item in sorted(src_dir.rglob("*")):
        rel = item.relative_to(src_dir)
        if any(part == "__MACOSX" or part.startswith(".env") for part in rel.parts):
            continue
        if item.is_dir():
            (dst_dir / rel).mkdir(parents=True, exist_ok=True)
            continue
        if item.suffix.lower() in SKIP_SUFFIXES or item.name in SKIP_NAMES or item.name.startswith(".env"):
            continue
        target = dst_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)


def build_bundle(src_root: Path, out_root: Path, runlog_path: Path, gold_n: int = 150) -> None:
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    # 1. Spider dev
    sp_src = resolve_dataset_paths("spider", data_dir=src_root)
    sp_dev_rows = json.loads(sp_src["dev_json"].read_text(encoding="utf-8"))
    sp_db_ids = sorted({row["db_id"] for row in sp_dev_rows})

    sp_data_out = out_root / "spider" / "spider_data"
    sp_data_out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(sp_src["dev_json"], sp_data_out / "dev.json")
    shutil.copy2(sp_src["tables_json"], sp_data_out / "tables.json")

    sp_ts_out = out_root / "spider" / "test_suite_databases" / "database"
    sp_ts_out.mkdir(parents=True, exist_ok=True)

    for db_id in sp_db_ids:
        src_norm = sp_src["db_dir"] / db_id
        if not (src_norm / f"{db_id}.sqlite").is_file():
            raise FileNotFoundError(f"Missing Spider normal DB: {src_norm}")
        copy_clean_tree(src_norm, sp_data_out / "database" / db_id)

        src_ts = sp_src["test_suite_db_dir"] / db_id
        if not src_ts.is_dir():
            raise FileNotFoundError(f"Missing Spider test-suite DB folder: {src_ts}")
        copy_clean_tree(src_ts, sp_ts_out / db_id)

    # 2. BIRD dev
    bd_src = resolve_dataset_paths("bird", data_dir=src_root)
    bd_dev_rows = json.loads(bd_src["dev_json"].read_text(encoding="utf-8"))
    bd_db_ids = sorted({row["db_id"] for row in bd_dev_rows})

    bd_out = out_root / "bird" / "dev_20240627"
    bd_out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(bd_src["dev_json"], bd_out / "dev.json")
    shutil.copy2(bd_src["tables_json"], bd_out / "dev_tables.json")

    for db_id in bd_db_ids:
        src_bd = bd_src["db_dir"] / db_id
        if not (src_bd / f"{db_id}.sqlite").is_file():
            raise FileNotFoundError(f"Missing BIRD DB: {src_bd}")
        copy_clean_tree(src_bd, bd_out / "dev_databases" / db_id)

    # 3. Write MANIFEST.sha256 for every file in the bundle
    manifest_path = out_root / "MANIFEST.sha256"
    all_files = sorted(p for p in out_root.rglob("*") if p.is_file() and p != manifest_path)
    total_bytes = 0
    manifest_lines: list[str] = []
    bundle_hashes: dict[str, str] = {}
    for p in all_files:
        rel = p.relative_to(out_root).as_posix()
        sz = p.stat().st_size
        dig = sha256_file(p)
        total_bytes += sz
        bundle_hashes[rel] = dig
        manifest_lines.append(f"{dig}  {rel}")
    manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

    # 4. Compare copied metadata JSON hashes with RUNLOG.md
    runlog_hashes = parse_runlog_hashes(runlog_path)
    expected_keys = [
        "spider/spider_data/dev.json",
        "spider/spider_data/tables.json",
        "bird/dev_20240627/dev.json",
        "bird/dev_20240627/dev_tables.json",
    ]
    for key in expected_keys:
        if key not in runlog_hashes:
            raise KeyError(f"Expected hash for {key!r} not found in {runlog_path}")
        if bundle_hashes[key] != runlog_hashes[key]:
            raise ValueError(f"SHA-256 mismatch for {key}: bundle={bundle_hashes[key]} vs RUNLOG={runlog_hashes[key]}")
    print("SHA-256 verification against RUNLOG.md PASSED for all 4 metadata JSONs.")

    # 5. Verify loaders against bundle as DATA_DIR (using local evaluators via BENCHMARK_EVAL_DIR)
    os.environ["BENCHMARK_EVAL_DIR"] = str(src_root)
    sp_loaded = load_dataset("spider", data_dir=out_root, compute_difficulty=False)
    bd_loaded = load_dataset("bird", data_dir=out_root, compute_difficulty=False)
    assert len(sp_loaded) == 1034, f"Expected 1034 Spider questions, got {len(sp_loaded)}"
    assert len(bd_loaded) == 1534, f"Expected 1534 BIRD questions, got {len(bd_loaded)}"

    out_paths_sp = resolve_dataset_paths("spider", data_dir=out_root)
    missing_sp_norm = [d for d in sp_db_ids if not (out_paths_sp["db_dir"] / d / f"{d}.sqlite").is_file()]
    missing_sp_ts = [d for d in sp_db_ids if not list((out_paths_sp["test_suite_db_dir"] / d).glob("*.sqlite"))]
    out_paths_bd = resolve_dataset_paths("bird", data_dir=out_root)
    missing_bd = [d for d in bd_db_ids if not (out_paths_bd["db_dir"] / d / f"{d}.sqlite").is_file()]
    assert not missing_sp_norm and not missing_sp_ts and not missing_bd, (
        f"Missing DBs: sp_norm={missing_sp_norm}, sp_ts={missing_sp_ts}, bird={missing_bd}"
    )
    print(f"Loader verification PASSED: Spider={len(sp_loaded)} ({len(sp_db_ids)} DBs), BIRD={len(bd_loaded)} ({len(bd_db_ids)} DBs), 0 missing DBs.")

    # 6. Gold-SQL scoring check (n=150 per dataset)
    sp_recs = [
        {"question_id": q.question_id, "db_id": q.db_id, "predicted_sql": q.gold_sql, "gold_sql": q.gold_sql}
        for q in sp_loaded[:gold_n]
    ]
    sp_ex, sp_ts = score_spider_per_question(sp_recs, data_dir=out_root)
    sp_ex_sum = sum(sp_ex.values())
    sp_ts_sum = sum(sp_ts.values())
    assert sp_ex_sum == gold_n and sp_ts_sum == gold_n, f"Spider gold check failed: EX={sp_ex_sum}/{gold_n}, TS={sp_ts_sum}/{gold_n}"
    print(f"Spider gold-SQL check PASSED: EX={sp_ex_sum}/{gold_n} (100.0%), TS={sp_ts_sum}/{gold_n} (100.0%).")

    bd_recs = [
        {"question_id": q.question_id, "db_id": q.db_id, "predicted_sql": q.gold_sql, "gold_sql": q.gold_sql}
        for q in bd_loaded[:gold_n]
    ]
    bd_ex = score_bird_per_question(bd_recs, data_dir=out_root)
    bd_ex_sum = sum(bd_ex.values())
    assert bd_ex_sum == gold_n, f"BIRD gold check failed: EX={bd_ex_sum}/{gold_n}"
    print(f"BIRD gold-SQL check PASSED: EX={bd_ex_sum}/{gold_n} (100.0%).")

    total_files_incl_manifest = len(all_files) + 1
    total_bytes_incl_manifest = total_bytes + manifest_path.stat().st_size
    print(
        f"\nBUNDLE READY TO UPLOAD:\n"
        f"  Folder:     {out_root}\n"
        f"  File count: {total_files_incl_manifest} (including MANIFEST.sha256)\n"
        f"  Total size: {total_bytes_incl_manifest:,} bytes ({total_bytes_incl_manifest / (1024 ** 2):.2f} MiB / {total_bytes_incl_manifest / (1024 ** 3):.3f} GiB)"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Build minimal verified Kaggle Dataset bundle for Spider & BIRD.")
    parser.add_argument("--src", default=str(REPO_ROOT / "data" / "benchmarks"))
    parser.add_argument("--out", default=str(REPO_ROOT / "kaggle_upload" / "benchmarks"))
    parser.add_argument("--runlog", default=str(REPO_ROOT / "RUNLOG.md"))
    parser.add_argument("--gold-n", type=int, default=150)
    args = parser.parse_args()
    build_bundle(Path(args.src), Path(args.out), Path(args.runlog), gold_n=args.gold_n)


if __name__ == "__main__":
    main()
