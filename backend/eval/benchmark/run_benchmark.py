"""Resumable benchmark runner for Spider and BIRD using official evaluators."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import platform
import re
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Isolate system.db and ensure offline benchmark can import Settings without an app .env
_TMP_SYSTEM_DB = Path(tempfile.gettempdir()) / f"ada_benchmark_system_{os.getpid()}_{uuid.uuid4().hex[:8]}.db"
os.environ["SYSTEM_DB_URL"] = f"sqlite:///{_TMP_SYSTEM_DB.as_posix()}"

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR / ".env")
os.environ.setdefault("SECRET_KEY", secrets.token_hex(32))

from app.core.config import settings  # noqa: E402
from app.db.target import execute_query, get_schema, validate_sql_safety  # noqa: E402
from app.llm.base import BaseLLM  # noqa: E402
from app.llm.ollama import OllamaLLM  # noqa: E402
from app.services import pipeline as pipeline_mod  # noqa: E402
from app.services.experience_bank import ExperienceBank  # noqa: E402
from app.services.pipeline import WorkflowStateMachine  # noqa: E402
from eval.benchmark.loaders import (  # noqa: E402
    BenchmarkQuestion,
    load_dataset,
    open_sqlite_connection,
    resolve_dataset_paths,
)

logger = logging.getLogger("benchmark")


class VLLMClient(BaseLLM):
    """OpenAI-compatible vLLM client exposing token usage and truncation flags."""

    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.0,
        seed: int | None = None,
        num_ctx: int = 8192,
    ):
        base = base_url or os.environ.get("VLLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or "http://localhost:8000/v1"
        self.url = f"{base.rstrip('/')}/chat/completions"
        self.api_key = api_key or os.environ.get("VLLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or "EMPTY"
        self.default_model = model
        self.temperature = temperature
        self.seed = seed
        self.num_ctx = num_ctx
        self.last_usage: dict[str, Any] | None = None

    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        model: str | None = None,
        max_tokens: int = 1500,
        **kwargs,
    ) -> str:
        target_model = model or self.default_model
        temperature = kwargs.get("temperature")
        if temperature is None:
            temperature = self.temperature
        seed = kwargs.get("seed")
        if seed is None:
            seed = self.seed
        num_ctx = kwargs.get("num_ctx")
        if num_ctx is None:
            num_ctx = self.num_ctx

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if seed is not None:
            payload["seed"] = seed

        prompt_chars = len(prompt or "")
        system_chars = len(system_prompt or "")
        logger.info(
            "vLLM request model=%s prompt_chars=%d system_chars=%d num_ctx=%d max_tokens=%s temp=%s seed=%s",
            target_model,
            prompt_chars,
            system_chars,
            num_ctx,
            max_tokens,
            temperature,
            seed,
        )

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient() as client:
            response = await client.post(self.url, headers=headers, json=payload, timeout=180.0)
            if response.status_code != 200:
                raise ValueError(f"vLLM API error ({response.status_code}): {response.text}")
            data = response.json()

        choice = data["choices"][0]
        usage = data.get("usage") or {}
        finish_reason = choice.get("finish_reason")
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        total_tokens = usage.get("total_tokens")
        truncated_ctx = isinstance(prompt_tokens, int) and prompt_tokens >= num_ctx
        truncated_gen = finish_reason == "length" or (
            isinstance(completion_tokens, int) and isinstance(max_tokens, int) and max_tokens > 0 and completion_tokens >= max_tokens
        )
        logger.info(
            "vLLM response model=%s prompt_tokens=%s completion_tokens=%s total_tokens=%s finish_reason=%s",
            target_model,
            prompt_tokens,
            completion_tokens,
            total_tokens,
            finish_reason,
        )
        if truncated_ctx or truncated_gen:
            logger.warning(
                "vLLM truncation detected model=%s prompt_tokens=%s/%d completion_tokens=%s/%s done_reason=%s",
                target_model,
                prompt_tokens,
                num_ctx,
                completion_tokens,
                max_tokens,
                finish_reason,
            )
        self.last_usage = {
            "model": target_model,
            "prompt_chars": prompt_chars,
            "system_chars": system_chars,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "done_reason": finish_reason,
            "num_ctx": num_ctx,
            "max_tokens": max_tokens,
            "truncated_ctx": truncated_ctx,
            "truncated_gen": truncated_gen,
        }
        return choice["message"]["content"]


class CallTracker:
    """Mutable per-question telemetry accumulator."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.llm_calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.has_token_counts = False
        self.truncations = 0
        self.validator_zero_row_retries = 0
        self.sandbox_rejected_pred = False


class InstrumentedLLM(BaseLLM):
    """Wraps a BaseLLM to enforce temperature/seed and accumulate call & token metrics."""

    def __init__(self, inner: BaseLLM, tracker: CallTracker, model: str, seed: int):
        self.inner = inner
        self.tracker = tracker
        self.model = model
        self.seed = seed

    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        model: str | None = None,
        **kwargs,
    ) -> str:
        self.tracker.llm_calls += 1
        kwargs.setdefault("temperature", 0.0)
        kwargs.setdefault("seed", self.seed)
        out = await self.inner.generate(
            prompt,
            system_prompt=system_prompt,
            model=model or self.model,
            **kwargs,
        )
        usage = getattr(self.inner, "last_usage", None)
        if isinstance(usage, dict):
            pt = usage.get("prompt_tokens")
            ct = usage.get("completion_tokens")
            tt = usage.get("total_tokens")
            if isinstance(pt, int):
                self.tracker.prompt_tokens += pt
                self.tracker.has_token_counts = True
            if isinstance(ct, int):
                self.tracker.completion_tokens += ct
                self.tracker.has_token_counts = True
            if isinstance(tt, int):
                self.tracker.total_tokens += tt
                self.tracker.has_token_counts = True
            if usage.get("truncated_gen") or usage.get("truncated_ctx"):
                self.tracker.truncations += 1
        return out


class BypassSchemaLinker:
    """Ablation stub for pipeline_no_linker: passes full_schema unchanged with 0 LLM calls."""

    provider = "bypass"
    model = "none"

    async def link_schema(self, question: str, full_schema: str, history: str = "", **kwargs) -> str:
        return full_schema


def strip_sql_fences(raw: str) -> str:
    """Extract raw SQL from optional markdown code fences."""
    sql = (raw or "").strip()
    if sql.startswith("```sql"):
        sql = sql[6:]
    elif sql.startswith("```"):
        sql = sql[3:]
    if sql.endswith("```"):
        sql = sql[:-3]
    return sql.strip()


def clean_single_line_sql(sql: str) -> str:
    """Replace newlines/tabs with spaces for line-based evaluators while preserving internal spacing."""
    cleaned = re.sub(r"[\r\n\t]+", " ", sql or "").strip()
    return cleaned if cleaned else "ERROR_EMPTY_SQL"


def check_gold_sandbox(gold_sql: str) -> tuple[bool, bool]:
    """Check whether gold SQL passes validate_sql_safety and whether it uses REPLACE() function."""
    uses_replace_fn = bool(re.search(r"\breplace\s*\(", gold_sql or "", re.IGNORECASE))
    try:
        validate_sql_safety(gold_sql)
        return False, uses_replace_fn
    except Exception:
        return True, uses_replace_fn


def parse_shard(shard_str: str | None) -> tuple[int, int] | None:
    if not shard_str:
        return None
    parts = shard_str.strip().split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid --shard format {shard_str!r}. Expected i/n (e.g., 1/4).")
    i, n = int(parts[0]), int(parts[1])
    if n < 1 or i < 1 or i > n:
        raise ValueError(f"Invalid --shard values {i}/{n}. Require 1 <= i <= n.")
    return i, n


def build_llm_backend(provider: str, model: str, seed: int, base_url: str | None, num_ctx: int) -> BaseLLM:
    prov = provider.lower().strip()
    if prov == "ollama":
        return OllamaLLM(
            base_url=base_url or settings.OLLAMA_BASE_URL,
            model=model,
            temperature=0.0,
            seed=seed,
            num_ctx=num_ctx,
        )
    if prov == "vllm":
        return VLLMClient(
            model=model,
            base_url=base_url,
            temperature=0.0,
            seed=seed,
            num_ctx=num_ctx,
        )
    raise ValueError(f"Unsupported provider {provider!r}. Expected 'ollama' or 'vllm'.")


def format_question_with_evidence(q: BenchmarkQuestion, use_evidence: bool) -> str:
    if q.dataset == "bird" and use_evidence and q.evidence.strip():
        return f"{q.question}\n\nEvidence: {q.evidence.strip()}"
    return q.question


async def run_baseline_question(
    q: BenchmarkQuestion,
    llm: InstrumentedLLM,
    use_evidence: bool,
    max_tokens: int,
    tracker: CallTracker,
) -> dict[str, Any]:
    """Single-call baseline with full schema (same get_schema() format as pipeline) and SQLite dialect rules."""
    q_text = format_question_with_evidence(q, use_evidence)
    schema_text = get_schema() or q.schema_ddl
    system_prompt = (
        "You are an expert SQL data analyst. Given the database schema, write a valid SQLite query "
        "to answer the user's question.\n"
        "Output ONLY the raw SQL query, without markdown formatting, quotes, or explanation."
    )
    prompt = f"Database Dialect: SQLite\n\nSchema:\n{schema_text}\n\nQuestion:\n{q_text}"

    raw = await llm.generate(prompt, system_prompt=system_prompt, model=llm.model, max_tokens=max_tokens)
    sql = strip_sql_fences(raw)
    if not sql:
        return {"predicted_sql": "", "error": "Empty SQL returned by baseline LLM", "exec_valid_sql": False}

    try:
        execute_query(sql)
        return {"predicted_sql": sql, "error": None, "exec_valid_sql": True}
    except Exception as e:
        err = str(e)
        if "Security error:" in err:
            tracker.sandbox_rejected_pred = True
        return {"predicted_sql": sql, "error": err, "exec_valid_sql": False}


async def run_pipeline_question(
    q: BenchmarkQuestion,
    pipeline: WorkflowStateMachine,
    use_evidence: bool,
    empty_bank: ExperienceBank,
    pipeline_version: str = "v2",
    benchmark_mode: bool = True,
    num_ctx: int = 8192,
) -> dict[str, Any]:
    """Run pipeline / pipeline_v1 / pipeline_no_linker with isolated AER & system DB."""
    q_text = format_question_with_evidence(q, use_evidence)
    res = await pipeline.run(
        q_text,
        aer_enabled=False,
        custom_bank=empty_bank,
        pipeline_version=pipeline_version,
        benchmark_mode=benchmark_mode,
        num_ctx=num_ctx,
    )
    sql = (res.get("sql") or "").strip()
    status = res.get("status")
    final_status = res.get("final_status") or ("ok" if status == "success" else "error")
    err = res.get("error")
    gk_bypass = bool(
        status == "success"
        and sql == ""
        and res.get("plan") == []
        and res.get("chart_type") == "none"
    )
    exec_valid_sql = bool(status == "success" and sql != "")
    if gk_bypass and not err:
        err = "General-knowledge bypass triggered (empty SQL)"
    elif not sql and not err:
        err = "Empty SQL returned by pipeline"
    return {
        "predicted_sql": sql,
        "error": err,
        "exec_valid_sql": exec_valid_sql,
        "retries": int(res.get("retries", 0) or 0),
        "gk_bypass": gk_bypass,
        "pipeline_version": res.get("pipeline_version") or pipeline_version,
        "final_status": final_status,
        "context_trimmed": int(res.get("context_trimmed", 0) or 0),
        "validator_zero_row_retries": res.get("validator_zero_row_retries"),
    }


def collect_environment_metadata(provider: str, model: str, seed: int, base_url: str | None) -> dict[str, Any]:
    git_hash = "unknown"
    try:
        git_hash = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        pass

    server_version = "unknown"
    if provider == "ollama":
        try:
            server_version = subprocess.check_output(
                ["ollama", "--version"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            pass
    elif provider == "vllm":
        try:
            import vllm  # type: ignore

            server_version = f"vllm {getattr(vllm, '__version__', 'unknown')}"
        except Exception:
            try:
                url = (base_url or os.environ.get("VLLM_BASE_URL") or "http://localhost:8000/v1").rstrip("/")
                base_root = url[:-3] if url.endswith("/v1") else url
                r = httpx.get(f"{base_root}/version", timeout=3.0)
                if r.status_code == 200:
                    server_version = f"vllm {r.json().get('version', r.text)}"
            except Exception:
                pass

    gpu_info = "none"
    try:
        gpu_info = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        pass

    return {
        "date_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": git_hash,
        "provider": provider,
        "model": model,
        "server_version": server_version,
        "seed": seed,
        "temperature": 0.0,
        "pythonhashseed": os.environ.get("PYTHONHASHSEED"),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "gpu": gpu_info,
    }


def _parse_spider_eval_stdout(stdout: str) -> dict[str, Any]:
    levels = ["easy", "medium", "hard", "extra", "all"]
    counts: dict[str, int] = {}
    exec_scores: dict[str, float] = {}
    lines = stdout.splitlines()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("count "):
            parts = stripped.split()[1:]
            for lvl, val in zip(levels, parts):
                try:
                    counts[lvl] = int(val)
                except ValueError:
                    pass
        elif stripped.startswith("execution "):
            parts = stripped.split()[1:]
            for lvl, val in zip(levels, parts):
                try:
                    exec_scores[lvl] = float(val)
                except ValueError:
                    pass
    return {"counts": counts, "execution": exec_scores}


def _parse_bird_eval_stdout(stdout: str) -> dict[str, Any]:
    levels = ["simple", "moderate", "challenging", "total"]
    counts: dict[str, int] = {}
    acc_scores: dict[str, float] = {}
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("count "):
            parts = stripped.split()[1:]
            for lvl, val in zip(levels, parts):
                try:
                    counts[lvl] = int(val)
                except ValueError:
                    pass
        elif stripped.startswith("accuracy "):
            parts = stripped.split()[1:]
            for lvl, val in zip(levels, parts):
                try:
                    acc_scores[lvl] = float(val)
                except ValueError:
                    pass
    return {"counts": counts, "accuracy_pct": acc_scores}


def run_official_evaluators(
    dataset: str,
    records: list[dict[str, Any]],
    out_path: Path,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Format predictions and invoke official Spider (EX + Test-Suite) or BIRD (EX) evaluators."""
    if not records:
        return {"error": "No records to evaluate"}

    ordered = sorted(records, key=lambda r: int(r["index"]))
    paths = resolve_dataset_paths(dataset, data_dir=data_dir)
    eval_tmp = out_path.parent / f".eval_{out_path.stem}"
    eval_tmp.mkdir(parents=True, exist_ok=True)

    results: dict[str, Any] = {"evaluated_count": len(ordered)}

    if dataset == "spider":
        gold_file = eval_tmp / "gold.sql"
        pred_file = eval_tmp / "pred.sql"
        gold_lines = [f"{clean_single_line_sql(r['gold_sql'])}\t{r['db_id']}" for r in ordered]
        pred_lines = [clean_single_line_sql(r.get("predicted_sql", "")) for r in ordered]
        gold_file.write_text("\n".join(gold_lines) + "\n", encoding="utf-8")
        pred_file.write_text("\n".join(pred_lines) + "\n", encoding="utf-8")

        eval_dir = paths["evaluator_dir"]
        for metric_key, db_dir in [
            ("spider_ex", paths["db_dir"]),
            ("spider_ts", paths["test_suite_db_dir"]),
        ]:
            cmd = [
                sys.executable,
                str(paths["evaluator_script"]),
                "--gold",
                str(gold_file.resolve()),
                "--pred",
                str(pred_file.resolve()),
                "--db",
                str(db_dir.resolve()),
                "--table",
                str(paths["tables_json"].resolve()),
                "--etype",
                "exec",
            ]
            proc = subprocess.run(
                cmd,
                cwd=str(eval_dir),
                capture_output=True,
                text=True,
            )
            results[metric_key] = {
                "returncode": proc.returncode,
                "parsed": _parse_spider_eval_stdout(proc.stdout),
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            }
        return results

    if dataset == "bird":
        pred_dict = {
            str(i): f"{clean_single_line_sql(r.get('predicted_sql', ''))}\t----- bird -----\t{r['db_id']}"
            for i, r in enumerate(ordered)
        }
        gold_lines = [f"{clean_single_line_sql(r['gold_sql'])}\t{r['db_id']}" for r in ordered]
        diff_list = [
            {
                "question_id": r["question_id"],
                "db_id": r["db_id"],
                "difficulty": r["difficulty"],
            }
            for r in ordered
        ]

        (eval_tmp / "predict_dev.json").write_text(json.dumps(pred_dict, indent=2), encoding="utf-8")
        (eval_tmp / "dev_gold.sql").write_text("\n".join(gold_lines) + "\n", encoding="utf-8")
        (eval_tmp / "dev_diff.json").write_text(json.dumps(diff_list, indent=2), encoding="utf-8")

        db_root_arg = str(paths["db_dir"].resolve()).rstrip("/\\") + os.sep
        sql_path_arg = str(eval_tmp.resolve()).rstrip("/\\") + os.sep
        cmd = [
            sys.executable,
            str(paths["evaluator_script"].resolve()),
            "--predicted_sql_path",
            sql_path_arg,
            "--ground_truth_path",
            sql_path_arg,
            "--data_mode",
            "dev",
            "--db_root_path",
            db_root_arg,
            "--diff_json_path",
            str((eval_tmp / "dev_diff.json").resolve()),
            "--num_cpus",
            "1",
            "--meta_time_out",
            "30.0",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        results["bird_ex"] = {
            "returncode": proc.returncode,
            "parsed": _parse_bird_eval_stdout(proc.stdout),
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
        return results

    raise ValueError(f"Unsupported dataset: {dataset!r}")


def load_existing_jsonl(out_path: Path) -> list[dict[str, Any]]:
    if not out_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with out_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def validate_resume_compatibility(
    existing_rows: list[dict[str, Any]],
    model: str,
    quantization: str,
    seed: int,
    num_ctx: int,
    out_path: Path,
    pipeline_version: str | None = None,
) -> None:
    """Refuse to resume an existing JSONL if model, quantization, seed, num_ctx, or pipeline_version differ."""
    expected = {
        "model": model,
        "quantization": quantization,
        "seed": seed,
        "num_ctx": num_ctx,
    }
    for row in existing_rows:
        mismatches = {}
        for field, exp_val in expected.items():
            actual = row.get(field)
            if actual != exp_val:
                mismatches[field] = {"existing": actual, "current": exp_val}
        actual_pv = row.get("pipeline_version")
        if pipeline_version == "v2":
            if actual_pv != "v2":
                mismatches["pipeline_version"] = {
                    "existing": actual_pv if actual_pv is not None else "<missing>",
                    "current": pipeline_version,
                }
        elif actual_pv is not None and actual_pv != pipeline_version:
            mismatches["pipeline_version"] = {
                "existing": actual_pv,
                "current": pipeline_version,
            }
        if mismatches:
            raise ValueError(
                f"Cannot resume '{out_path}': existing row qid={row.get('question_id')} has incompatible settings "
                f"{mismatches}. Delete '{out_path}' or change the run tag / --out filename."
            )


async def run_benchmark_async(args: argparse.Namespace) -> None:
    if os.environ.get("PYTHONHASHSEED") != "0":
        print(
            f"WARNING: PYTHONHASHSEED is {os.environ.get('PYTHONHASHSEED')!r}, not '0'. "
            "Launch Python with PYTHONHASHSEED=0 for full hash determinism."
        )

    data_dir = Path(args.data_dir) if args.data_dir else None
    questions = load_dataset(args.dataset, data_dir=data_dir)

    shard = parse_shard(args.shard)
    if shard is not None:
        shard_idx, num_shards = shard
        questions = questions[shard_idx - 1 :: num_shards]

    if args.limit is not None and args.limit > 0:
        questions = questions[: args.limit]

    if args.quantization:
        quantization_str = args.quantization
    elif args.provider == "ollama":
        quantization_str = "Q4_K_M (Ollama default)"
    else:
        quantization_str = "FP16 (vLLM)"

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    req_version_override = getattr(args, "pipeline_version", None)
    if req_version_override:
        eff_pipeline_version: str | None = req_version_override
    elif args.system == "pipeline_v1":
        eff_pipeline_version = "v1"
    elif args.system in ("pipeline", "pipeline_no_linker"):
        eff_pipeline_version = "v2"
    else:
        eff_pipeline_version = None

    existing_rows = load_existing_jsonl(out_path)
    validate_resume_compatibility(
        existing_rows,
        model=args.model,
        quantization=quantization_str,
        seed=args.seed,
        num_ctx=args.num_ctx,
        out_path=out_path,
        pipeline_version=eff_pipeline_version,
    )
    done_ids = {str(r["question_id"]) for r in existing_rows}
    pending = [q for q in questions if q.question_id not in done_ids]

    print(
        f"Dataset={args.dataset} | System={args.system} | Provider={args.provider} | Model={args.model} | "
        f"Quantization={quantization_str} | Total target={len(questions)} | Already done={len(done_ids)} | "
        f"Pending={len(pending)} | UseEvidence={args.use_evidence} | Seed={args.seed} | "
        f"NumCtx={args.num_ctx} | PYTHONHASHSEED={os.environ.get('PYTHONHASHSEED')}"
    )

    tracker = CallTracker()
    base_llm = build_llm_backend(args.provider, args.model, args.seed, args.base_url, args.num_ctx)
    inst_llm = InstrumentedLLM(base_llm, tracker, model=args.model, seed=args.seed)

    pipeline: WorkflowStateMachine | None = None
    empty_bank = ExperienceBank(storage_path=None, auto_seed=False)
    benchmark_mode_flag = eff_pipeline_version != "v1"

    if args.system in ("pipeline", "pipeline_v1", "pipeline_no_linker"):
        pipeline = WorkflowStateMachine(pipeline_version=eff_pipeline_version)
        for agent_attr in ("schema_linker", "query_planner", "sql_generator", "validator"):
            agent = getattr(pipeline, agent_attr)
            agent.provider = args.provider
            agent.model = args.model
            agent.llm = inst_llm

        if args.system == "pipeline_no_linker":
            pipeline.schema_linker = BypassSchemaLinker()  # type: ignore[assignment]

        # Observation-only wrapper on ValidatorAgent.validate to count 0-row retries
        orig_validate = pipeline.validator.validate

        async def _observed_validate(question: str, sql: str, result: list, history: str = "", **kwargs) -> dict:
            val_data = await orig_validate(question, sql, result, history=history, **kwargs)
            if isinstance(result, list) and len(result) == 0 and not val_data.get("is_valid", True):
                tracker.validator_zero_row_retries += 1
            return val_data

        pipeline.validator.validate = _observed_validate  # type: ignore[method-assign]

        # Observation-only wrapper on pipeline_mod.execute_query to count sandbox rejections
        orig_exec = execute_query

        def _observed_execute_query(query: str):
            try:
                return orig_exec(query)
            except Exception as e:
                if "Security error:" in str(e):
                    tracker.sandbox_rejected_pred = True
                raise

        pipeline_mod.execute_query = _observed_execute_query  # type: ignore[assignment]

    if args.provider == "ollama" and pending:
        warm_t0 = time.perf_counter()
        logger.info("Pre-warming Ollama model=%s before timing questions...", args.model)
        try:
            await base_llm.generate("Return OK", max_tokens=5, seed=args.seed)
            logger.info("Ollama pre-warm complete in %.2fs", time.perf_counter() - warm_t0)
        except Exception as warm_err:
            logger.warning("Ollama pre-warm failed (%s); continuing to benchmark.", warm_err)

    run_start = time.monotonic()
    completed_this_session = 0

    with out_path.open("a", encoding="utf-8") as out_f:
        for idx_in_pending, q in enumerate(pending, start=1):
            if args.max_minutes is not None:
                elapsed_min = (time.monotonic() - run_start) / 60.0
                if elapsed_min >= args.max_minutes:
                    print(f"Stopping cleanly at {elapsed_min:.1f}m (--max-minutes={args.max_minutes}).")
                    break

            tracker.reset()
            gold_sandbox_rejected, gold_uses_replace_fn = check_gold_sandbox(q.gold_sql)
            settings.TARGET_DB_URL = f"sqlite:///{q.db_path.resolve().as_posix()}"

            t0 = time.perf_counter()
            timed_out = False
            pred_sql = ""
            err_msg: str | None = None
            retries = 0
            exec_valid_sql = False
            gk_bypass = False
            rec_pipeline_version = eff_pipeline_version
            final_status = "error"
            context_trimmed = 0
            zero_row_retries = 0

            try:
                # Verify per-question SQLite connection opens cleanly
                conn = open_sqlite_connection(q.db_path)
                conn.close()

                if args.system == "baseline":
                    res = await asyncio.wait_for(
                        run_baseline_question(q, inst_llm, args.use_evidence, args.max_tokens, tracker),
                        timeout=args.timeout,
                    )
                else:
                    assert pipeline is not None
                    res = await asyncio.wait_for(
                        run_pipeline_question(
                            q,
                            pipeline,
                            args.use_evidence,
                            empty_bank,
                            pipeline_version=eff_pipeline_version or "v2",
                            benchmark_mode=benchmark_mode_flag,
                            num_ctx=args.num_ctx,
                        ),
                        timeout=args.timeout,
                    )
                pred_sql = res.get("predicted_sql", "")
                err_msg = res.get("error")
                exec_valid_sql = bool(res.get("exec_valid_sql", False))
                retries = int(res.get("retries", 0) or 0)
                gk_bypass = bool(res.get("gk_bypass", False))
                rec_pipeline_version = res.get("pipeline_version", eff_pipeline_version)
                final_status = res.get("final_status") or ("ok" if exec_valid_sql else "error")
                context_trimmed = int(res.get("context_trimmed", 0) or 0)
                if res.get("validator_zero_row_retries") is not None:
                    zero_row_retries = int(res["validator_zero_row_retries"])
                else:
                    zero_row_retries = tracker.validator_zero_row_retries
            except asyncio.TimeoutError:
                timed_out = True
                err_msg = f"Timeout after {args.timeout}s"
                final_status = "error"
            except Exception as e:
                err_msg = f"{type(e).__name__}: {e}"
                final_status = "error"

            latency_s = round(time.perf_counter() - t0, 3)

            record = {
                "question_id": q.question_id,
                "index": q.index,
                "dataset": q.dataset,
                "system": args.system,
                "pipeline_version": rec_pipeline_version,
                "provider": args.provider,
                "model": args.model,
                "quantization": quantization_str,
                "num_ctx": args.num_ctx,
                "seed": args.seed,
                "temperature": 0.0,
                "pythonhashseed": os.environ.get("PYTHONHASHSEED"),
                "use_evidence": bool(args.use_evidence) if q.dataset == "bird" else False,
                "db_id": q.db_id,
                "difficulty": q.difficulty,
                "predicted_sql": pred_sql,
                "gold_sql": q.gold_sql,
                "error": err_msg,
                "final_status": final_status,
                "timed_out": timed_out,
                "exec_valid_sql": exec_valid_sql,
                "llm_calls": tracker.llm_calls,
                "retries": retries,
                "latency_s": latency_s,
                "prompt_tokens": tracker.prompt_tokens if tracker.has_token_counts else None,
                "completion_tokens": tracker.completion_tokens if tracker.has_token_counts else None,
                "total_tokens": tracker.total_tokens if tracker.has_token_counts else None,
                "truncations": tracker.truncations,
                "context_trimmed": context_trimmed,
                "gk_bypass": gk_bypass,
                "validator_zero_row_retries": zero_row_retries,
                "sandbox_rejected_pred": tracker.sandbox_rejected_pred,
                "sandbox_rejected_gold": gold_sandbox_rejected,
                "sandbox_replace_fn_gold": gold_uses_replace_fn,
            }

            out_f.write(json.dumps(record, ensure_ascii=False) + "\n")
            out_f.flush()
            os.fsync(out_f.fileno())
            completed_this_session += 1

            if idx_in_pending == 1 or idx_in_pending % 25 == 0 or idx_in_pending == len(pending):
                elapsed = time.monotonic() - run_start
                avg_s = elapsed / completed_this_session
                eta_s = avg_s * (len(pending) - idx_in_pending)
                print(
                    f"[{idx_in_pending}/{len(pending)}] qid={q.question_id} db={q.db_id} "
                    f"elapsed={elapsed:.1f}s avg={avg_s:.2f}s/q eta={eta_s:.1f}s "
                    f"valid_sql={exec_valid_sql} calls={tracker.llm_calls}"
                )

    all_records = load_existing_jsonl(out_path)
    target_ids = {q.question_id for q in questions}
    eval_records = [r for r in all_records if str(r["question_id"]) in target_ids]

    summary: dict[str, Any] = {
        "metadata": collect_environment_metadata(args.provider, args.model, args.seed, args.base_url),
        "dataset": args.dataset,
        "system": args.system,
        "total_records": len(eval_records),
        "valid_sql_count": sum(1 for r in eval_records if r.get("exec_valid_sql")),
        "timeout_count": sum(1 for r in eval_records if r.get("timed_out")),
        "error_count": sum(1 for r in eval_records if r.get("error")),
        "truncation_count": sum(int(r.get("truncations") or 0) for r in eval_records),
        "gk_bypass_count": sum(1 for r in eval_records if r.get("gk_bypass")),
        "validator_zero_row_retry_count": sum(int(r.get("validator_zero_row_retries") or 0) for r in eval_records),
        "sandbox_rejected_pred_count": sum(1 for r in eval_records if r.get("sandbox_rejected_pred")),
        "sandbox_rejected_gold_count": sum(1 for r in eval_records if r.get("sandbox_rejected_gold")),
        "sandbox_replace_fn_gold_count": sum(1 for r in eval_records if r.get("sandbox_replace_fn_gold")),
        "avg_latency_s": round(sum(float(r.get("latency_s") or 0.0) for r in eval_records) / max(len(eval_records), 1), 3),
        "avg_llm_calls": round(sum(int(r.get("llm_calls") or 0) for r in eval_records) / max(len(eval_records), 1), 3),
    }

    if not args.skip_eval and eval_records:
        summary["official_eval"] = run_official_evaluators(args.dataset, eval_records, out_path, data_dir=data_dir)
        eval_json_path = out_path.with_suffix(".official_eval.json")
        eval_json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"\nSaved official evaluation summary to {eval_json_path}")
        print(json.dumps({k: v for k, v in summary.items() if k != "official_eval"}, indent=2))
        if args.dataset == "spider":
            print("Spider EX:", summary["official_eval"]["spider_ex"]["parsed"])
            print("Spider TS:", summary["official_eval"]["spider_ts"]["parsed"])
        else:
            print("BIRD EX:", summary["official_eval"]["bird_ex"]["parsed"])


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Spider or BIRD benchmark evaluation.")
    parser.add_argument("--dataset", required=True, choices=["spider", "bird"])
    parser.add_argument("--system", required=True, choices=["baseline", "pipeline", "pipeline_v1", "pipeline_no_linker"])
    parser.add_argument(
        "--pipeline-version",
        default=None,
        choices=["v1", "v2"],
        help="Override pipeline version (defaults to v1 for pipeline_v1, v2 for pipeline/pipeline_no_linker)",
    )
    parser.add_argument("--provider", required=True, choices=["ollama", "vllm"])
    parser.add_argument("--model", required=True)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--shard", type=str, default=None, help="Shard i/n (1-indexed, e.g. 1/4)")
    parser.add_argument("--use-evidence", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--out", required=True, help="Output JSONL path (e.g. results/run.jsonl)")
    parser.add_argument("--data-dir", type=str, default=None, help="Override benchmark data root directory")
    parser.add_argument("--timeout", type=float, default=120.0, help="Per-question timeout in seconds")
    parser.add_argument("--max-tokens", type=int, default=400, help="Max tokens for baseline generation")
    parser.add_argument("--num-ctx", type=int, default=8192, help="Context window (Ollama num_ctx / vLLM max_model_len)")
    parser.add_argument("--quantization", type=str, default=None, help="Quantization label recorded in JSONL metadata")
    parser.add_argument("--base-url", type=str, default=None, help="Override Ollama or vLLM base URL")
    parser.add_argument("--max-minutes", type=float, default=None, help="Stop cleanly after N minutes")
    parser.add_argument("--skip-eval", action="store_true", help="Skip official evaluator at end (e.g. shard runs)")
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    log_path = out_path.with_suffix(".log")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_path, encoding="utf-8"),
        ],
    )
    try:
        asyncio.run(run_benchmark_async(args))
    finally:
        if _TMP_SYSTEM_DB.exists():
            try:
                _TMP_SYSTEM_DB.unlink()
            except Exception:
                pass


if __name__ == "__main__":
    main()
