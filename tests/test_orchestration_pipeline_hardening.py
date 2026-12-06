"""Regression tests for pipeline hardening: CODER_SYSTEM limits, planning USD cap, Stack Phases 9-10 wiring."""
import pytest

from finquint.orchestration.coding.loop import CODER_SYSTEM, NotMerged
from finquint.orchestration.coding.policy import CONFIG_PATH as CODING_POLICY_PATH, CodingPolicy
from finquint.orchestration.coding.sandbox import SandboxResult
from finquint.orchestration.coding.simulated import SimulatedCodeReviewer, SimulatedCoder
from finquint.orchestration.coding.static import MAX_DESCRIPTION
from finquint.orchestration.context.evidence import Evidence
from finquint.orchestration.demos import claude_planning
from finquint.orchestration.evals import coding as coding_suite
from finquint.orchestration.evals import planning as planning_suite
from finquint.orchestration.evals.soak import Remote
from finquint.orchestration.host import Stack
from finquint.orchestration.models.core import ModelCaller
from finquint.orchestration.planning.catalog import FileDatasetCatalog
from finquint.orchestration.planning.methods import planning_registry
from finquint.orchestration.planning.simulated import SimulatedPlanReviewer, SimulatedPlanner
from finquint.strategies import TEMPLATES


class _PassSandbox:
    def run(self, module, source, bars, symbol):
        return SandboxResult("passed", (), {"determinism": {"passed": True, "evidence": "ok"}}, 0.0)


def test_coder_system_states_max_description_limit(tmp_path):
    remote = Remote(tmp_path / "remote.sqlite")
    fixture_repo = coding_suite.make_fixture_repo(tmp_path / "repo")
    coder = SimulatedCoder([coding_suite.CLEAN])
    catalog = FileDatasetCatalog.from_file()
    stack = Stack(
        tmp_path,
        approval_key=b"a" * 32,
        capability_key=b"b" * 32,
        approval_policy=coding_suite.APPROVAL_POLICY_PATH,
        registry=None,
        tools=remote.tools(),
        dataset_catalog=catalog,
        coding_policy=CODING_POLICY_PATH,
        coding_sandbox=_PassSandbox(),
        coder_agent=ModelCaller(coder),
        code_reviewer=ModelCaller(SimulatedCodeReviewer()),
        repo_root=fixture_repo,
        templates=coding_suite.PINNED_TEMPLATES,
    )
    try:
        out = stack.develop_strategy(coding_suite.card("desc-limit"))
        assert out.route == "pr_opened"
        assert f"at most {MAX_DESCRIPTION} characters" in coder.seen[0]
        assert "{max_description}" in CODER_SYSTEM
    finally:
        stack.close()
        remote.close()


def test_planning_service_enforces_usd_cost_cap(tmp_path):
    catalog = FileDatasetCatalog.from_file()
    stack = Stack(
        tmp_path,
        approval_key=b"a" * 32,
        capability_key=b"b" * 32,
        approval_policy=planning_suite.APPROVAL_POLICY_PATH,
        registry=planning_registry(catalog, claude_planning.PINNED_TEMPLATES),
        dataset_catalog=catalog,
        planning_policy=planning_suite.PLANNING_POLICY_PATH,
        planner_agent=ModelCaller(SimulatedPlanner([planning_suite.good_plan()])),
        plan_reviewer=ModelCaller(SimulatedPlanReviewer()),
        templates=claude_planning.PINNED_TEMPLATES,
        pricing=lambda _reply: 0.25,
        planning_cost_cap_usd=0.20,
    )
    try:
        outcome = stack.plan_research(planning_suite.card("cap-run"))
        assert outcome.route == "escalated"
        assert "cost cap $0.20 exceeded" in outcome.reason
        assert stack.planning.spent_usd("cap-run") == pytest.approx(0.25)
        assert not stack.db.execute("SELECT 1 FROM autonomous_runs").fetchall()
    finally:
        stack.close()


def test_stack_unified_plan_research_and_strategy_activation(tmp_path):
    remote = Remote(tmp_path / "remote.sqlite")
    fixture_repo = coding_suite.make_fixture_repo(tmp_path / "repo")
    catalog = FileDatasetCatalog.from_file()
    planner = SimulatedPlanner([planning_suite.good_plan()])
    stack = Stack(
        tmp_path,
        approval_key=b"a" * 32,
        capability_key=b"b" * 32,
        approval_policy=coding_suite.APPROVAL_POLICY_PATH,
        registry=planning_registry(catalog, coding_suite.PINNED_TEMPLATES),
        tools=remote.tools(),
        dataset_catalog=catalog,
        planning_policy=planning_suite.PLANNING_POLICY_PATH,
        planner_agent=ModelCaller(planner),
        plan_reviewer=ModelCaller(SimulatedPlanReviewer()),
        coding_policy=CodingPolicy.from_file(CODING_POLICY_PATH),
        coding_sandbox=_PassSandbox(),
        coder_agent=ModelCaller(SimulatedCoder([coding_suite.CLEAN])),
        code_reviewer=ModelCaller(SimulatedCodeReviewer()),
        repo_root=fixture_repo,
        templates=coding_suite.PINNED_TEMPLATES,
    )
    try:
        # Store verified and provisional evidence; plan_research auto-feeds current items and filters to verified.
        stack.evidence.put(Evidence("ev_ver", "1", "oos", "verified prior result", tier="verified"))
        stack.evidence.put(Evidence("ev_prov", "1", "oos", "unverified draft", tier="provisional"))
        plan_out = stack.plan_research(planning_suite.card("stack-plan"))
        assert plan_out.route == "ran" and plan_out.run_route == "completed"
        assert "ev_ver" in planner.seen[0] and "ev_prov" not in planner.seen[0]

        # Coding lifecycle through Stack facade: PR -> NotMerged refused -> human approve -> activate_merged_strategy.
        code_out = stack.develop_strategy(coding_suite.card("stack-code"))
        assert code_out.route == "pr_opened"
        stack.worker.drain()
        with pytest.raises(NotMerged):
            stack.activate_merged_strategy("stack-code")

        for req in stack.approvals.requests(status="pending"):
            if req.run_id == "stack-code" and req.action["action_type"] == "merge_to_main":
                rec = stack.approvals.decide(req.request_id, reviewer="walleva1715", decision="approve", notes="lgtm")
                stack.coding.scheduler("stack-code").resume(req.branch_id, {"approval_record_id": rec.record_id})
        stack.worker.drain()

        tpl = stack.activate_merged_strategy("stack-code")
        assert tpl.name == "mean_reversion"
    finally:
        stack.close()
        remote.close()


def test_claude_planning_pins_strategy_catalog():
    assert set(claude_planning.PINNED_TEMPLATES) == {"ts_momentum"}
    assert "ts_momentum" in TEMPLATES
