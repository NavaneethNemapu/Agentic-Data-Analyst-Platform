"""Dataset loaders for official Spider and BIRD dev benchmarks."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class BenchmarkQuestion:
    question_id: str
    index: int
    dataset: str
    db_id: str
    question: str
    gold_sql: str
    difficulty: str
    evidence: str
    db_path: Path
    schema_ddl: str


def default_benchmarks_root() -> Path:
    """Resolve the default data/benchmarks directory relative to repo root."""
    env_dir = os.environ.get("BENCHMARK_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / "data" / "benchmarks"


def resolve_dataset_paths(dataset: str, data_dir: Path | None = None) -> dict[str, Path]:
    """Resolve dataset JSON, tables JSON, DB root, and official evaluator paths."""
    root = Path(data_dir) if data_dir is not None else default_benchmarks_root()
    eval_root_env = os.environ.get("BENCHMARK_EVAL_DIR")
    eval_override = Path(eval_root_env) if eval_root_env else None
    ds = dataset.lower().strip()

    if ds == "spider":
        # Support either <root>/spider/spider_data or <root>/spider_data or <root> directly
        candidates = [
            root / "spider" / "spider_data",
            root / "spider_data",
            root / "spider",
            root,
        ]
        ds_dir = next((c for c in candidates if (c / "dev.json").is_file()), candidates[0])
        eval_candidates = [
            *([eval_override / "spider" / "test-suite-sql-eval", eval_override / "test-suite-sql-eval"] if eval_override else []),
            root / "spider" / "test-suite-sql-eval",
            root / "test-suite-sql-eval",
            default_benchmarks_root() / "spider" / "test-suite-sql-eval",
        ]
        eval_dir = next((c for c in eval_candidates if (c / "evaluation.py").is_file()), eval_candidates[0])
        ts_candidates = [
            root / "spider" / "test_suite_databases" / "database",
            root / "test_suite_databases" / "database",
            root / "spider" / "test_suite_databases",
            default_benchmarks_root() / "spider" / "test_suite_databases" / "database",
        ]
        ts_db_dir = next((c for c in ts_candidates if c.is_dir()), ts_candidates[0])
        return {
            "dev_json": ds_dir / "dev.json",
            "tables_json": ds_dir / "tables.json",
            "db_dir": ds_dir / "database",
            "test_suite_db_dir": ts_db_dir,
            "evaluator_dir": eval_dir,
            "evaluator_script": eval_dir / "evaluation.py",
        }

    if ds == "bird":
        candidates = [
            root / "bird" / "dev_20240627",
            root / "dev_20240627",
            root / "bird",
            root,
        ]
        ds_dir = next((c for c in candidates if (c / "dev.json").is_file()), candidates[0])
        eval_candidates = [
            *([eval_override / "bird" / "evaluator" / "evaluation.py", eval_override / "evaluation.py"] if eval_override else []),
            root / "bird" / "evaluator" / "evaluation.py",
            root / "evaluator" / "evaluation.py",
            default_benchmarks_root() / "bird" / "evaluator" / "evaluation.py",
        ]
        eval_script = next((c for c in eval_candidates if c.is_file()), eval_candidates[0])
        return {
            "dev_json": ds_dir / "dev.json",
            "tables_json": ds_dir / "dev_tables.json",
            "db_dir": ds_dir / "dev_databases",
            "evaluator_script": eval_script,
        }

    raise ValueError(f"Unsupported dataset: {dataset!r}. Expected 'spider' or 'bird'.")


def _quote_ident(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def build_schema_ddl(table_entry: dict) -> str:
    """Build SQLite-style CREATE TABLE DDL blocks from a Spider/BIRD tables.json entry."""
    table_names = table_entry["table_names_original"]
    col_names = table_entry["column_names_original"]
    col_types = table_entry["column_types"]
    raw_pks = table_entry.get("primary_keys", [])
    pk_indices: set[int] = set()
    for pk in raw_pks:
        if isinstance(pk, list):
            pk_indices.update(pk)
        elif isinstance(pk, int):
            pk_indices.add(pk)

    fks_by_table: dict[int, list[tuple[str, str, str]]] = {i: [] for i in range(len(table_names))}
    for fk in table_entry.get("foreign_keys", []):
        if len(fk) != 2:
            continue
        c1_idx, c2_idx = fk
        t1_idx, c1_name = col_names[c1_idx]
        t2_idx, c2_name = col_names[c2_idx]
        if t1_idx >= 0 and t2_idx >= 0:
            fks_by_table[t1_idx].append((c1_name, table_names[t2_idx], c2_name))

    blocks: list[str] = []
    for t_idx, t_name in enumerate(table_names):
        lines: list[str] = []
        t_pks: list[str] = []
        for c_idx, (col_t_idx, c_name) in enumerate(col_names):
            if col_t_idx != t_idx:
                continue
            c_type = str(col_types[c_idx]).upper() if c_idx < len(col_types) else "TEXT"
            lines.append(f"  {_quote_ident(c_name)} {c_type}")
            if c_idx in pk_indices:
                t_pks.append(_quote_ident(c_name))
        if t_pks:
            lines.append(f"  PRIMARY KEY ({', '.join(t_pks)})")
        for col_name, ref_table, ref_col in fks_by_table.get(t_idx, []):
            lines.append(
                f"  FOREIGN KEY ({_quote_ident(col_name)}) REFERENCES {_quote_ident(ref_table)}({_quote_ident(ref_col)})"
            )
        blocks.append(f"CREATE TABLE {_quote_ident(t_name)} (\n" + ",\n".join(lines) + "\n);")
    return "\n\n".join(blocks)


def load_tables_schemas(tables_json_path: Path) -> dict[str, str]:
    """Load a mapping from db_id to DDL schema string from tables.json or dev_tables.json."""
    entries = json.loads(tables_json_path.read_text(encoding="utf-8"))
    return {entry["db_id"]: build_schema_ddl(entry) for entry in entries}


def open_sqlite_connection(db_path: Path) -> sqlite3.Connection:
    """Open a per-question read-only SQLite connection."""
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.text_factory = lambda b: b.decode(errors="ignore")
    conn.row_factory = sqlite3.Row
    return conn


def _compute_spider_difficulties(
    rows: list[dict], db_dir: Path, eval_dir: Path
) -> list[str]:
    """Compute official Spider hardness labels (easy/medium/hard/extra) via test-suite-sql-eval."""
    if not (eval_dir / "evaluation.py").is_file():
        return ["unknown"] * len(rows)

    eval_str = str(eval_dir)
    added = False
    if eval_str not in sys.path:
        sys.path.insert(0, eval_str)
        added = True
    try:
        from evaluation import Evaluator  # type: ignore
        from process_sql import Schema, get_schema as ps_get_schema, get_sql  # type: ignore

        evaluator = Evaluator()
        schema_cache: dict[str, Schema] = {}
        difficulties: list[str] = []
        for item in rows:
            db_id = item["db_id"]
            db_path = db_dir / db_id / f"{db_id}.sqlite"
            if db_id not in schema_cache:
                schema_cache[db_id] = Schema(ps_get_schema(str(db_path)))
            try:
                g_sql = get_sql(schema_cache[db_id], item["query"])
                difficulties.append(evaluator.eval_hardness(g_sql))
            except Exception:
                difficulties.append("unknown")
        return difficulties
    except Exception:
        return ["unknown"] * len(rows)
    finally:
        if added and eval_str in sys.path:
            sys.path.remove(eval_str)


def load_dataset(
    dataset: str,
    data_dir: Path | None = None,
    compute_difficulty: bool = True,
) -> list[BenchmarkQuestion]:
    """Load Spider or BIRD dev dataset with gold SQL, db_id, difficulty, evidence, and DDL schema."""
    ds = dataset.lower().strip()
    paths = resolve_dataset_paths(ds, data_dir=data_dir)
    raw = json.loads(paths["dev_json"].read_text(encoding="utf-8"))
    schemas = load_tables_schemas(paths["tables_json"])

    if ds == "spider":
        diffs = (
            _compute_spider_difficulties(raw, paths["db_dir"], paths["evaluator_dir"])
            if compute_difficulty
            else ["unknown"] * len(raw)
        )
        questions: list[BenchmarkQuestion] = []
        for idx, item in enumerate(raw):
            db_id = item["db_id"]
            db_path = paths["db_dir"] / db_id / f"{db_id}.sqlite"
            questions.append(
                BenchmarkQuestion(
                    question_id=str(idx),
                    index=idx,
                    dataset="spider",
                    db_id=db_id,
                    question=item["question"],
                    gold_sql=item["query"],
                    difficulty=diffs[idx],
                    evidence="",
                    db_path=db_path,
                    schema_ddl=schemas.get(db_id, ""),
                )
            )
        return questions

    if ds == "bird":
        questions = []
        for idx, item in enumerate(raw):
            db_id = item["db_id"]
            db_path = paths["db_dir"] / db_id / f"{db_id}.sqlite"
            questions.append(
                BenchmarkQuestion(
                    question_id=str(item.get("question_id", idx)),
                    index=idx,
                    dataset="bird",
                    db_id=db_id,
                    question=item["question"],
                    gold_sql=item["SQL"],
                    difficulty=str(item.get("difficulty", "unknown")).lower(),
                    evidence=str(item.get("evidence") or ""),
                    db_path=db_path,
                    schema_ddl=schemas.get(db_id, ""),
                )
            )
        return questions

    raise ValueError(f"Unsupported dataset: {dataset!r}")
