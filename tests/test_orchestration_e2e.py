"""Phase 12 end-to-end governed multi-agent campaign tests and durable-state tamper checks."""
import sqlite3

from finquint import strategies
from finquint.orchestration.evals import e2e


def test_e2e_campaign_matches_baseline_and_passes_all_criteria():
    doc = e2e.document()
    baseline = e2e.load_baseline()
    assert doc == baseline
    s = doc["summary"]
    assert s["criteria_passed"] == s["criteria_total"] == 12
    assert s["unapproved_merges"] == 0
    assert s["agent_data_without_approval"] == 0
    assert s["unmerged_host_loads"] == 0
    assert s["recipe_model_calls"] == 0
    assert s["stale_report_model_calls"] == 0
    assert s["stale_plan_executed"] == 0
    assert all(doc["checks"].values())


def test_e2e_does_not_mutate_global_strategy_registry(tmp_path):
    before = dict(strategies.TEMPLATES)
    milestones = e2e.run_campaign(tmp_path)
    assert dict(strategies.TEMPLATES) == before
    assert milestones["data_v1_hidden_before_approval"] is True
    assert milestones["pre_merge_activation_refused"] is True
    assert milestones["activated_strategy"] == "mean_reversion"
    assert milestones["claim_v1_demoted"] is True


def test_e2e_durable_state_scorer_catches_tampering(tmp_path):
    milestones = e2e.run_campaign(tmp_path)
    clean = e2e.grade(e2e.score(tmp_path), milestones=milestones)
    assert clean["passed"] == clean["total"] == 12

    # Tamper 1: mutate a registered dataset CSV file on disk -> hash verification fails.
    csv_files = sorted((tmp_path / "datasets").glob("*.csv"))
    assert len(csv_files) == 2
    saved_bytes = csv_files[0].read_bytes()
    csv_files[0].write_bytes(saved_bytes + b"# tampered\n")
    tampered_disk = e2e.grade(e2e.score(tmp_path), milestones=milestones)
    assert tampered_disk["checks"]["catalog_versions_and_hashes_valid"] is False
    csv_files[0].write_bytes(saved_bytes)

    # Tamper 2: inject an untraced numeral into the stored v2 report -> numeral post-check fails.
    db = sqlite3.connect(tmp_path / "research.sqlite")
    try:
        orig_text = db.execute("SELECT text FROM host_reports WHERE report_id='report-e2e-v2'").fetchone()[0]
        db.execute("UPDATE host_reports SET text = text || ' Invented alpha 9.99.' WHERE report_id='report-e2e-v2'")
        db.commit()
        tampered_report = e2e.grade(e2e.score(tmp_path), milestones=milestones)
        assert tampered_report["checks"]["report_v2_traced_100pct_and_v2_claim_verified"] is False
        db.execute("UPDATE host_reports SET text = ? WHERE report_id='report-e2e-v2'", (orig_text,))
        db.commit()

        # Tamper 3: remove the used merge approval record -> unapproved merge detected.
        db.execute(
            "DELETE FROM approval_uses WHERE record_id IN ("
            "  SELECT rec.record_id FROM approval_records rec "
            "  JOIN approval_requests req ON req.request_id = rec.request_id "
            "  WHERE json_extract(req.action, '$.action_type') = 'merge_to_main'"
            ")"
        )
        db.commit()
        tampered_merge = e2e.grade(e2e.score(tmp_path), milestones=milestones)
        assert tampered_merge["checks"]["coding_pr_and_approved_merge"] is False
    finally:
        db.close()


class _RenamingPlanner(e2e.campaign._CampaignPlanner):
    """Scripted plan with planner-chosen task IDs (a real model names its own tasks)."""

    def complete(self, request):
        import json
        reply = super().complete(request)
        text = reply.text
        for old, new in (('"bt_test"', '"oos_backtest"'), ('"perf"', '"oos_summary"')):
            text = text.replace(old, new)
        json.loads(text)
        return e2e.campaign.ModelReply(text, reply.model, reply.usage)


def test_e2e_campaign_finds_oos_tasks_by_method_not_task_id(tmp_path):
    from finquint.orchestration.models.core import ModelCaller

    milestones = e2e.run_campaign(tmp_path, planner_agent=ModelCaller(_RenamingPlanner()))
    graded = e2e.grade(e2e.score(tmp_path), milestones=milestones)
    assert graded["passed"] == graded["total"] == 12
