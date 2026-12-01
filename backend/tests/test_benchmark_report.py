from pathlib import Path
import pytest
from eval.benchmark.report import assert_run_parity, exact_mcnemar_pvalue, wilson_ci
from eval.benchmark.run_benchmark import clean_single_line_sql, validate_resume_compatibility


def test_clean_single_line_sql_preserves_spaces():
    sql = "SELECT  'a  b' ,\n  name\tFROM t"
    assert clean_single_line_sql(sql) == "SELECT  'a  b' ,   name FROM t"
    assert clean_single_line_sql("") == "ERROR_EMPTY_SQL"


def test_assert_run_parity_passes_and_fails():
    base = {
        "question_id": "0",
        "model": "m1",
        "provider": "ollama",
        "quantization": "Q4_K_M",
        "seed": 42,
        "temperature": 0.0,
        "num_ctx": 8192,
    }
    good = {"baseline": [dict(base)], "pipeline": [dict(base)]}
    res = assert_run_parity(good)
    assert res["model"] == "m1"

    bad = {"baseline": [dict(base)], "pipeline": [{**base, "num_ctx": 4096}]}
    with pytest.raises(ValueError, match="Parity check failed"):
        assert_run_parity(bad)

    missing = {"baseline": [dict(base)], "pipeline": [{k: v for k, v in base.items() if k != "quantization"}]}
    with pytest.raises(ValueError, match="missing required field"):
        assert_run_parity(missing)


def test_stats_helpers():
    pct, lo, hi = wilson_ci(10, 20)
    assert pct == 50.0 and 0.0 < lo < 50.0 < hi < 100.0
    assert exact_mcnemar_pvalue(6, 0) == pytest.approx(0.03125)


def test_validate_resume_compatibility():
    rows = [{"question_id": "0", "model": "m1", "quantization": "AWQ", "seed": 42, "num_ctx": 8192}]
    validate_resume_compatibility(rows, model="m1", quantization="AWQ", seed=42, num_ctx=8192, out_path=Path("r.jsonl"))
    with pytest.raises(ValueError, match="Cannot resume"):
        validate_resume_compatibility(rows, model="m2", quantization="AWQ", seed=42, num_ctx=8192, out_path=Path("r.jsonl"))
    with pytest.raises(ValueError, match="Delete"):
        validate_resume_compatibility(rows, model="m1", quantization="FP16", seed=42, num_ctx=8192, out_path=Path("r.jsonl"))
