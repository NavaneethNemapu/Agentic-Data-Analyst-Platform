from pathlib import Path
from unittest.mock import AsyncMock, patch
import pytest

from app.agents.schema_linker import SchemaLinkerAgent
from app.agents.sql_generator import SQLGeneratorAgent
from app.agents.validator import ValidatorAgent
from app.services.context_budget import estimate_tokens, fit_prompt_to_budget, generate_with_context_budget
from app.services.experience_bank import ExperienceBank
from app.services.pipeline import WorkflowStateMachine
from eval.benchmark.loaders import BenchmarkQuestion
from eval.benchmark.run_benchmark import parse_args, run_benchmark_async, run_pipeline_question, validate_resume_compatibility


SMALL_SCHEMA = (
    "CREATE TABLE singer (\n"
    "  Singer_ID INTEGER PRIMARY KEY,\n"
    "  Name TEXT,\n"
    "  Country TEXT\n"
    ");\n\n"
    "CREATE TABLE concert (\n"
    "  concert_ID INTEGER PRIMARY KEY,\n"
    "  concert_Name TEXT,\n"
    "  Singer_ID INTEGER\n"
    ");"
)


@pytest.mark.asyncio
async def test_v2_prompts_do_not_instruct_lower_and_cap_zero_row_retries():
    pipeline = WorkflowStateMachine(pipeline_version="v2")

    with (
        patch("app.services.pipeline.get_schema", return_value=SMALL_SCHEMA),
        patch.object(pipeline.query_planner.llm, "generate", new_callable=AsyncMock, return_value='["List singers"]'),
        patch.object(pipeline.sql_generator.llm, "generate", new_callable=AsyncMock) as mock_sql,
        patch("app.services.pipeline.execute_query", return_value=[]),
        patch.object(pipeline.validator.llm, "generate", new_callable=AsyncMock) as mock_val,
    ):
        mock_sql.side_effect = [
            "SELECT Name FROM singer WHERE Country = 'France';",
            "SELECT Name FROM singer WHERE Country = 'Italy';",
        ]
        mock_val.return_value = '{"is_valid": false, "feedback": "filter too strict", "explanation": "", "chart_type": "none"}'

        res = await pipeline.run("Singers from France", aer_enabled=False, benchmark_mode=True)

    # Check prompts sent to generator & validator do not instruct LOWER() in v2
    for call in mock_sql.call_args_list:
        sys_p = call.kwargs.get("system_prompt", "")
        assert "LOWER(" not in sys_p
    val_sys_p = mock_val.call_args_list[0].kwargs.get("system_prompt", "")
    assert "LOWER(" not in val_sys_p
    assert "casing" not in val_sys_p.lower()

    # Max 1 retry for 0-row validator verdicts, preserving executable SQL as unverified_warning
    assert res["validator_zero_row_retries"] == 1
    assert res["retries"] == 1
    assert mock_sql.call_count == 2
    assert res["status"] == "success"
    assert res["final_status"] == "unverified_warning"
    assert res["error"] is None
    assert res["sql"] == "SELECT Name FROM singer WHERE Country = 'Italy';"


@pytest.mark.asyncio
async def test_v2_non_executable_retry_does_not_overwrite_executable_candidate():
    pipeline = WorkflowStateMachine(pipeline_version="v2")

    with (
        patch("app.services.pipeline.get_schema", return_value=SMALL_SCHEMA),
        patch.object(pipeline.query_planner.llm, "generate", new_callable=AsyncMock, return_value='["List singers"]'),
        patch.object(pipeline.sql_generator.llm, "generate", new_callable=AsyncMock) as mock_sql,
        patch("app.services.pipeline.execute_query") as mock_exec,
        patch.object(pipeline.validator.llm, "generate", new_callable=AsyncMock) as mock_val,
    ):
        # Attempt 0: executable SQL; Retry 1: hallucinated non-executable SQL; Retry 2: non-executable SQL
        mock_sql.side_effect = [
            "SELECT Name FROM singer;",
            "SELECT ticket_id FROM ticket;",
            "SELECT missing_col FROM singer;",
        ]
        mock_exec.side_effect = [
            [{"Name": "Alice"}],
            Exception("no such table: ticket"),
            Exception("no such column: missing_col"),
        ]
        mock_val.return_value = '{"is_valid": false, "feedback": "wrong column", "explanation": "ok", "chart_type": "table"}'

        res = await pipeline.run("List singers", aer_enabled=False, benchmark_mode=True)

    assert res["status"] == "success"
    assert res["final_status"] == "unverified_warning"
    assert res["error"] is None
    assert res["sql"] == "SELECT Name FROM singer;"
    assert res["result"] == [{"Name": "Alice"}]


@pytest.mark.asyncio
async def test_v2_all_candidates_fail_execution_returns_error():
    pipeline = WorkflowStateMachine(pipeline_version="v2")

    with (
        patch("app.services.pipeline.get_schema", return_value=SMALL_SCHEMA),
        patch.object(pipeline.query_planner.llm, "generate", new_callable=AsyncMock, return_value='["List singers"]'),
        patch.object(pipeline.sql_generator.llm, "generate", new_callable=AsyncMock, return_value="SELECT nope FROM nope;"),
        patch("app.services.pipeline.execute_query", side_effect=Exception("no such table: nope")),
    ):
        res = await pipeline.run("List singers", aer_enabled=False, benchmark_mode=True)

    assert res["status"] == "error"
    assert res["final_status"] == "error"
    assert res["error"] is not None
    assert "no such table: nope" in res["error"]


@pytest.mark.asyncio
async def test_schema_linker_skips_small_and_prunes_large_plus_missing_table_retry_hint():
    linker = SchemaLinkerAgent(provider="ollama", model="qwen")
    with patch.object(linker.llm, "generate", new_callable=AsyncMock) as mock_link:
        small_out = await linker.link_schema("List singers", SMALL_SCHEMA, pipeline_version="v2", token_budget=2000)
        assert small_out == SMALL_SCHEMA
        assert mock_link.call_count == 0

        # Large schema > 2000 tokens (~8500+ chars) triggers pruning
        big_blocks = [
            f'CREATE TABLE "table_{i}" (\n  id INTEGER PRIMARY KEY,\n  desc_{i} TEXT\n);'
            for i in range(130)
        ]
        big_schema = "\n\n".join(big_blocks)
        assert estimate_tokens(big_schema) > 2000
        mock_link.return_value = '["table_3"]'
        pruned = await linker.link_schema("Get desc_3", big_schema, pipeline_version="v2", token_budget=2000)
        assert mock_link.call_count == 1
        assert 'CREATE TABLE "table_3"' in pruned
        assert 'CREATE TABLE "table_0"' not in pruned

    # Verify missing table/column retry passes compact DB table(col) list
    pipeline = WorkflowStateMachine(pipeline_version="v2")
    with (
        patch("app.services.pipeline.get_schema", return_value=SMALL_SCHEMA),
        patch.object(pipeline.query_planner.llm, "generate", new_callable=AsyncMock, return_value='["Get concert"]'),
        patch.object(pipeline.sql_generator.llm, "generate", new_callable=AsyncMock) as mock_sql,
        patch("app.services.pipeline.execute_query") as mock_exec,
        patch.object(pipeline.validator.llm, "generate", new_callable=AsyncMock) as mock_val,
    ):
        mock_sql.side_effect = [
            "SELECT * FROM ticket;",
            "SELECT concert_Name FROM concert;",
        ]
        mock_exec.side_effect = [
            Exception("no such table: ticket"),
            [{"concert_Name": "Jazz"}],
        ]
        mock_val.return_value = '{"is_valid": true, "feedback": "", "explanation": "ok", "chart_type": "table"}'

        res = await pipeline.run("List concerts", aer_enabled=False, benchmark_mode=True)

    assert res["final_status"] == "ok"
    retry_prompt = mock_sql.call_args_list[1].args[0]
    assert "singer(Singer_ID, Name, Country)" in retry_prompt
    assert "concert(concert_ID, concert_Name, Singer_ID)" in retry_prompt


@pytest.mark.asyncio
async def test_context_budget_preflight_cap_and_400_retry():
    # Pre-flight fitting caps total tokens <= num_ctx - max_tokens
    huge_schema = "\n\n".join(
        f"CREATE TABLE t_{i} (id INTEGER, col_{i} TEXT -- sample comment very long padding {'x' * 80}\n);"
        for i in range(120)
    )
    prompt = f"Database Dialect: SQLite\n\nSchema:\n{huge_schema}\n\nQuestion:\nFind col_5"
    fitted, sys_p, trimmed = fit_prompt_to_budget(prompt, "Sys prompt", num_ctx=1024, max_tokens=256, query_text="col_5")
    assert trimmed is True
    assert estimate_tokens(fitted) + estimate_tokens(sys_p) + 256 <= 1024

    # HTTP 400 context error triggers one trimmed retry and increments trim counter
    trim_calls = 0

    def on_trim():
        nonlocal trim_calls
        trim_calls += 1

    mock_llm = AsyncMock()
    mock_llm.generate.side_effect = [
        ValueError("vLLM API error (400): maximum context length exceeded"),
        "SELECT 1;",
    ]
    out = await generate_with_context_budget(
        mock_llm,
        prompt="Short prompt " + ("y " * 100),
        system_prompt="System prompt",
        max_tokens=400,
        num_ctx=4096,
        on_trim=on_trim,
    )
    assert out == "SELECT 1;"
    assert trim_calls == 1
    assert mock_llm.generate.call_count == 2


@pytest.mark.asyncio
async def test_benchmark_mode_disables_gk_bypass_and_v1_reproduces_old_behavior():
    pipeline = WorkflowStateMachine()

    # In v2 with benchmark_mode=True, a "Tell me about ..." question must NOT hit GK bypass
    with (
        patch("app.services.pipeline.get_schema", return_value=SMALL_SCHEMA),
        patch.object(pipeline.query_planner.llm, "generate", new_callable=AsyncMock, return_value='["Get singers"]'),
        patch.object(pipeline.sql_generator.llm, "generate", new_callable=AsyncMock, return_value="SELECT Name FROM singer;"),
        patch("app.services.pipeline.execute_query", return_value=[{"Name": "Alice"}]),
        patch.object(pipeline.validator.llm, "generate", new_callable=AsyncMock) as mock_val,
    ):
        mock_val.return_value = '{"is_valid": true, "feedback": "", "explanation": "ok", "chart_type": "table"}'
        res_v2 = await pipeline.run(
            "Tell me about the singers",
            aer_enabled=False,
            pipeline_version="v2",
            benchmark_mode=True,
        )
    assert res_v2["sql"] == "SELECT Name FROM singer;"
    assert res_v2["pipeline_version"] == "v2"
    assert res_v2["final_status"] == "ok"

    # In v1, rejecting 0-row outputs retries max_retries-1 times and ends in status='error' with LOWER() in prompts
    with (
        patch("app.services.pipeline.get_schema", return_value=SMALL_SCHEMA),
        patch.object(pipeline.schema_linker.llm, "generate", new_callable=AsyncMock, return_value='["singer"]'),
        patch.object(pipeline.query_planner.llm, "generate", new_callable=AsyncMock, return_value='["Get singers"]'),
        patch.object(pipeline.sql_generator.llm, "generate", new_callable=AsyncMock) as mock_sql,
        patch("app.services.pipeline.execute_query", return_value=[]),
        patch.object(pipeline.validator.llm, "generate", new_callable=AsyncMock) as mock_val,
    ):
        mock_sql.return_value = "SELECT Name FROM singer WHERE LOWER(Country) = 'france';"
        mock_val.return_value = '{"is_valid": false, "feedback": "use LOWER()", "explanation": "", "chart_type": "none"}'
        res_v1 = await pipeline.run(
            "Singers from France",
            aer_enabled=False,
            pipeline_version="v1",
        )
    assert res_v1["pipeline_version"] == "v1"
    assert res_v1["status"] == "error"
    assert res_v1["final_status"] == "error"
    assert res_v1["retries"] == 2
    assert "Validation failed:" in (res_v1["error"] or "")
    assert "LOWER(column)" in mock_val.call_args_list[0].kwargs.get("system_prompt", "")
    assert "LOWER(" in mock_sql.call_args_list[0].kwargs.get("system_prompt", "")


@pytest.mark.asyncio
async def test_run_benchmark_system_version_mapping():
    args_v2 = parse_args(["--dataset", "spider", "--system", "pipeline", "--provider", "ollama", "--model", "q", "--out", "r.jsonl"])
    assert args_v2.system == "pipeline"
    args_v1 = parse_args(["--dataset", "spider", "--system", "pipeline_v1", "--provider", "ollama", "--model", "q", "--out", "r.jsonl"])
    assert args_v1.system == "pipeline_v1"

    q = BenchmarkQuestion(
        question_id="0",
        index=0,
        dataset="spider",
        db_id="singer",
        question="Tell me about singers",
        gold_sql="SELECT * FROM singer",
        db_path=Path("dummy.sqlite"),
        schema_ddl=SMALL_SCHEMA,
        difficulty="easy",
        evidence="",
    )
    empty_bank = ExperienceBank(storage_path=None, auto_seed=False)
    p = WorkflowStateMachine(pipeline_version="v2")
    with (
        patch("app.services.pipeline.get_schema", return_value=SMALL_SCHEMA),
        patch.object(p.query_planner.llm, "generate", new_callable=AsyncMock, return_value='["Get"]'),
        patch.object(p.sql_generator.llm, "generate", new_callable=AsyncMock, return_value="SELECT * FROM singer;"),
        patch("app.services.pipeline.execute_query", return_value=[{"Name": "A"}]),
        patch.object(p.validator.llm, "generate", new_callable=AsyncMock, return_value='{"is_valid": true}'),
    ):
        out = await run_pipeline_question(q, p, use_evidence=False, empty_bank=empty_bank, pipeline_version="v2", benchmark_mode=True)
    assert out["pipeline_version"] == "v2"
    assert out["final_status"] == "ok"
    assert out["exec_valid_sql"] is True


def test_validate_resume_compatibility_pipeline_version_safety():
    base_row = {"question_id": "0", "model": "m1", "quantization": "FP16 (vLLM)", "seed": 42, "num_ctx": 8192}

    # Refuses when current run is v2 and existing row is missing pipeline_version
    with pytest.raises(ValueError, match="pipeline_version"):
        validate_resume_compatibility(
            [dict(base_row)],
            model="m1",
            quantization="FP16 (vLLM)",
            seed=42,
            num_ctx=8192,
            out_path=Path("r.jsonl"),
            pipeline_version="v2",
        )

    # Refuses when existing row has pipeline_version='v1' and current run is 'v2'
    with pytest.raises(ValueError, match="pipeline_version"):
        validate_resume_compatibility(
            [{**base_row, "pipeline_version": "v1"}],
            model="m1",
            quantization="FP16 (vLLM)",
            seed=42,
            num_ctx=8192,
            out_path=Path("r.jsonl"),
            pipeline_version="v2",
        )

    # Refuses when existing row has pipeline_version='v2' and current run is 'v1'
    with pytest.raises(ValueError, match="pipeline_version"):
        validate_resume_compatibility(
            [{**base_row, "pipeline_version": "v2"}],
            model="m1",
            quantization="FP16 (vLLM)",
            seed=42,
            num_ctx=8192,
            out_path=Path("r.jsonl"),
            pipeline_version="v1",
        )

    # Allows matching v2->v2, and allows legacy ae340f6 rows (missing pipeline_version) when resuming v1
    validate_resume_compatibility(
        [{**base_row, "pipeline_version": "v2"}],
        model="m1",
        quantization="FP16 (vLLM)",
        seed=42,
        num_ctx=8192,
        out_path=Path("r.jsonl"),
        pipeline_version="v2",
    )
    validate_resume_compatibility(
        [dict(base_row)],
        model="m1",
        quantization="FP16 (vLLM)",
        seed=42,
        num_ctx=8192,
        out_path=Path("r.jsonl"),
        pipeline_version="v1",
    )


@pytest.mark.asyncio
async def test_baseline_jsonl_resume_compatibility(tmp_path):
    # Legacy or current baseline rows (missing pipeline_version or pipeline_version=None) must resume cleanly
    base_row = {"question_id": "0", "model": "m1", "quantization": "FP16 (vLLM)", "seed": 42, "num_ctx": 8192}
    validate_resume_compatibility(
        [dict(base_row), {**base_row, "question_id": "1", "pipeline_version": None}],
        model="m1",
        quantization="FP16 (vLLM)",
        seed=42,
        num_ctx=8192,
        out_path=Path("baseline.jsonl"),
        pipeline_version=None,
    )

    # End-to-end check that run_benchmark_async writes pipeline_version=None for baseline and can resume
    import sqlite3
    import json

    db_file = tmp_path / "singer.sqlite"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE singer (id INTEGER PRIMARY KEY, name TEXT);")
    conn.commit()
    conn.close()

    q = BenchmarkQuestion(
        question_id="0",
        index=0,
        dataset="spider",
        db_id="singer",
        question="Count singers",
        gold_sql="SELECT COUNT(*) FROM singer",
        db_path=db_file,
        schema_ddl="CREATE TABLE singer (id INTEGER PRIMARY KEY, name TEXT);",
        difficulty="easy",
        evidence="",
    )
    out_jsonl = tmp_path / "spider_baseline.jsonl"
    mock_llm = AsyncMock()
    mock_llm.generate.return_value = "SELECT COUNT(*) FROM singer;"
    args = parse_args([
        "--dataset", "spider",
        "--system", "baseline",
        "--provider", "vllm",
        "--model", "m1",
        "--out", str(out_jsonl),
        "--skip-eval",
    ])

    with (
        patch("eval.benchmark.run_benchmark.load_dataset", return_value=[q]),
        patch("eval.benchmark.run_benchmark.build_llm_backend", return_value=mock_llm),
        patch("eval.benchmark.run_benchmark.get_schema", return_value=q.schema_ddl),
    ):
        await run_benchmark_async(args)
        rows = [json.loads(ln) for ln in out_jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(rows) == 1
        assert rows[0]["system"] == "baseline"
        assert rows[0]["pipeline_version"] is None
        # Resuming the same baseline JSONL must pass validate_resume_compatibility without error
        await run_benchmark_async(args)
