import pytest

from finquint.pipeline import PipelineContext, PipelineStage, QuantPipeline


class AddOne(PipelineStage):
    name = "add_one"

    def run(self, data, context):
        context.set("seen", True)
        return data + 1


class Fail(PipelineStage):
    name = "fail"

    def run(self, data, context):
        raise ValueError("expected failure")


def test_pipeline_tracks_results_and_metrics():
    result = QuantPipeline().add(AddOne()).run(1)
    assert result.data == 2
    assert result.context.get("seen") is True
    assert result.context.metrics["add_one"]["status"] == "success"


def test_pipeline_records_and_raises_errors():
    context = PipelineContext()
    with pytest.raises(ValueError, match="expected failure"):
        QuantPipeline().add(Fail()).run(context=context)
    assert context.errors == [{"stage": "fail", "error": "expected failure"}]


def test_continue_on_error():
    result = QuantPipeline(continue_on_error=True).add(Fail()).add(AddOne()).run(1)
    assert result.data == 2
    assert result.context.metrics["fail"]["status"] == "failed"


def test_repeated_stage_names_preserve_metrics_and_stage_history():
    result = QuantPipeline("repeated").add(AddOne()).add(AddOne()).add(AddOne()).run(1)
    assert result.data == 4
    assert list(result.context.metrics) == ["add_one", "add_one#2", "add_one#3"]
    assert all(m["status"] == "success" for m in result.context.metrics.values())
    assert [h["metric_key"] for h in result.context.stage_history] == ["add_one", "add_one#2", "add_one#3"]
    assert [h["index"] for h in result.context.stage_history] == [0, 1, 2]


def test_strict_contracts_validate_required_and_produced_context_keys():
    from finquint.fixed_income import Bond
    from finquint.fixed_income.stages import BondPricingStage, BondRiskStage

    bond = Bond(face_value=100, coupon_rate=0.05, maturity_years=5, frequency=2)
    bad = QuantPipeline("bad", strict_contracts=True).add(BondRiskStage(bond))
    assert bad.validate_contracts() == ["stage 0 (bond_risk) requires missing context keys: ytm"]
    with pytest.raises(ValueError, match="missing context keys: ytm"):
        bad.run()

    # Satisfied by preceding stage or explicit constructor yield or pre-populated context
    good = QuantPipeline("good", strict_contracts=True).add(BondPricingStage(bond, annual_yield=0.04)).add(BondRiskStage(bond))
    assert good.validate_contracts() == []
    res = good.run()
    assert res.context.get("dv01") > 0

    explicit = QuantPipeline("explicit", strict_contracts=True).add(BondRiskStage(bond, annual_yield=0.04))
    assert explicit.validate_contracts() == []
    assert explicit.run().context.get("modified_duration") > 0


def test_performance_stage_accepts_returns_sequence():
    from finquint.performance import PerformanceAnalysisStage

    res = QuantPipeline("perf_returns").add(PerformanceAnalysisStage(periods_per_year=252)).run([0.01, -0.005, 0.008])
    summary = res.context.get("performance_summary")
    assert summary["observations"] == 3
    assert len(res.context.get("performance_returns")) == 3

