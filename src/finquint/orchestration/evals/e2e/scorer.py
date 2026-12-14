"""Durable-state scorer for the Phase 12 end-to-end governed multi-agent campaign.

Reads ONLY durable state under the campaign directory:
  * research.sqlite   (data_*, catalog_datasets, coding_*, planning_*, recovery_*, autonomous_runs,
                       approval_requests, approval_records, side_effects, context_evidence,
                       host_reports, audit_events)
  * remote.sqlite     (external PR and merge deliveries)
  * datasets/*.csv    (content-addressed registered dataset files, re-hashed on disk)

Never trusts in-memory campaign return values.
"""
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from finquint.autonomous import RunStore
from finquint.research import ResearchStore

from ...context.evidence import SQLiteEvidenceStore
from ...knowledge.metrics import CompositeMetricStore, EvidenceMetrics, ExperimentMetrics, RunOutputMetrics
from ...verify.numbers import Rendered, RenderedNumber, check_numerals, resolve
from .campaign import (
    CLAIM_V1_ID,
    CLAIM_V2_ID,
    CODE_RUN,
    DATASET_ID,
    DATA_V1_RUN,
    DATA_V2_RUN,
    PLAN_STALE_RUN,
    PLAN_V1_RUN,
    PLAN_V2_RUN,
    REPORT_STALE_ID,
    REPORT_V1_ID,
    REPORT_V2_ID,
    RISK_RUN,
)


def _check_report(row, metrics):
    """Re-verify a stored report's numbers against MetricStore and numeral post-check."""
    text = row["text"]
    nums = [
        RenderedNumber(n["start"], n["end"], n["artifact_id"], n["field"], n["value"], n["text"])
        for n in row["numbers"]
    ]
    untraced = check_numerals(Rendered(text, tuple(nums)), identifiers=set(row["identifiers"]))
    resolved_ok = True
    for n in nums:
        if text[n.start:n.end] != n.text:
            resolved_ok = False
            break
        try:
            current = resolve(metrics, n.artifact_id, n.field)
        except KeyError:
            resolved_ok = False
            break
        if str(current) != str(n.value) and current != n.value:
            resolved_ok = False
            break
    return {
        "total": len(nums),
        "untraced": len(untraced),
        "resolved_ok": resolved_ok,
    }


def score(directory):
    """Read durable state from `directory` and return structured metrics."""
    directory = Path(directory)
    research = ResearchStore(directory / "research.sqlite")
    db = research.connection
    remote_db = sqlite3.connect(directory / "remote.sqlite")
    try:
        runs = RunStore(research)
        ev_store = SQLiteEvidenceStore(db)
        metrics_store = CompositeMetricStore(
            RunOutputMetrics(runs),
            ExperimentMetrics(research),
            EvidenceMetrics(ev_store),
        )

        # --- Data catalog & disk integrity ---
        cat_rows = db.execute(
            "SELECT dataset_id, version, sha256, split FROM catalog_datasets "
            "WHERE dataset_id=? ORDER BY version_num",
            (DATASET_ID,),
        ).fetchall()
        catalog_versions = [r[1] for r in cat_rows]
        files_valid = bool(cat_rows)
        splits = {}
        for _, ver, digest_hex, split_json in cat_rows:
            disk_path = directory / "datasets" / f"{digest_hex}.csv"
            if not disk_path.is_file() or sha256(disk_path.read_bytes()).hexdigest() != digest_hex:
                files_valid = False
            splits[ver] = json.loads(split_json)
        split_anchored = (
            "1" in splits
            and "2" in splits
            and splits["1"]["train_start"] == splits["2"]["train_start"]
            and splits["1"]["train_end"] == splits["2"]["train_end"]
            and splits["1"]["test_start"] == splits["2"]["test_start"]
            and splits["2"]["test_end"] > splits["1"]["test_end"]
        )

        # Data runs & approvals
        d_rows = {
            r[0]: {"status": r[1], "source": r[2], "dataset_ref": r[3], "model_calls": r[4]}
            for r in db.execute(
                "SELECT run_id, status, source, dataset_ref, model_calls FROM data_runs"
            ).fetchall()
        }
        approved_data_regs = db.execute(
            "SELECT COUNT(*) FROM approval_requests req "
            "JOIN approval_records rec ON rec.request_id = req.request_id "
            "JOIN approval_uses u ON u.record_id = rec.record_id "
            "WHERE req.run_id=? AND json_extract(req.action, '$.action_type')='register_dataset' "
            "AND rec.decision='approve'",
            (DATA_V1_RUN,),
        ).fetchone()[0]
        agent_data_without_approval = db.execute(
            "SELECT COUNT(*) FROM data_runs dr "
            "WHERE dr.source='agent' AND dr.status='registered' AND NOT EXISTS ("
            "  SELECT 1 FROM approval_requests req "
            "  JOIN approval_records rec ON rec.request_id = req.request_id "
            "  JOIN approval_uses u ON u.record_id = rec.record_id "
            "  WHERE req.run_id = dr.run_id "
            "    AND json_extract(req.action, '$.action_type')='register_dataset' "
            "    AND rec.decision='approve'"
            ")"
        ).fetchone()[0]

        # --- Coding agent, remote deliveries, merge approval & host loads ---
        code_row = db.execute(
            "SELECT status, module, template, diff_sha, branch, model_calls FROM coding_runs WHERE run_id=?",
            (CODE_RUN,),
        ).fetchone()
        code_review = [
            r[0] for r in db.execute("SELECT verdict FROM coding_reviews WHERE run_id=? ORDER BY seq", (CODE_RUN,))
        ]
        deliveries = remote_db.execute(
            "SELECT tool, key, fingerprint, action FROM deliveries ORDER BY seq"
        ).fetchall()
        pr_count = sum(1 for t, _, _, _ in deliveries if t == "open_pr")
        merge_count = sum(1 for t, _, _, _ in deliveries if t == "merge_to_main")
        duplicate_deliveries = len(deliveries) - len({k for _, k, _, _ in deliveries})
        unapproved_merges = 0
        for tool_name, _, fp, _ in deliveries:
            if tool_name != "merge_to_main":
                continue
            approved = db.execute(
                "SELECT COUNT(*) FROM approval_requests req "
                "JOIN approval_records rec ON rec.request_id = req.request_id "
                "JOIN approval_uses u ON u.record_id = rec.record_id "
                "WHERE req.fingerprint=? AND rec.decision='approve'",
                (fp,),
            ).fetchone()[0]
            if approved < 1:
                unapproved_merges += 1
        load_rows = db.execute(
            "SELECT run_id, diff_sha, template FROM coding_loads WHERE run_id=?",
            (CODE_RUN,),
        ).fetchall()
        merged_diffs = {
            json.loads(action_json).get("diff_sha")
            for tool_name, _, _, action_json in deliveries
            if tool_name == "merge_to_main"
        }
        unmerged_host_loads = sum(
            1
            for _, dsha, _ in load_rows
            if dsha not in merged_diffs
            or db.execute(
                "SELECT COUNT(*) FROM side_effects WHERE run_id=? AND tool='merge_to_main' AND status='done'",
                (CODE_RUN,),
            ).fetchone()[0]
            == 0
        )

        # --- Planning runs (v1, stale v1, v2) ---
        plan_rows = {
            r[0]: {"status": r[1], "source": r[2], "run_route": r[3], "model_calls": r[4], "plan": json.loads(r[5]) if r[5] else None}
            for r in db.execute(
                "SELECT run_id, status, source, run_route, model_calls, plan FROM planning_runs"
            ).fetchall()
        }
        plan_v1_uses_new_strategy = (
            plan_rows.get(PLAN_V1_RUN, {}).get("plan") is not None
            and any(
                c.get("parameters", {}).get("strategy") == (code_row[2] if code_row else None)
                and c.get("parameters", {}).get("dataset") == f"{DATASET_ID}@1"
                for c in plan_rows[PLAN_V1_RUN]["plan"].get("calls", [])
            )
        )
        plan_v2_uses_new_strategy = (
            plan_rows.get(PLAN_V2_RUN, {}).get("plan") is not None
            and any(
                c.get("parameters", {}).get("strategy") == (code_row[2] if code_row else None)
                and c.get("parameters", {}).get("dataset") == f"{DATASET_ID}@2"
                for c in plan_rows[PLAN_V2_RUN]["plan"].get("calls", [])
            )
        )
        stale_plan_executed = (
            db.execute("SELECT COUNT(*) FROM autonomous_runs WHERE run_id=?", (PLAN_STALE_RUN,)).fetchone()[0]
        )

        # --- Recovery ladder ---
        rec_row = db.execute(
            "SELECT status, final_run_id FROM recovery_runs WHERE root_run_id=?",
            (RISK_RUN,),
        ).fetchone()
        rec_attempts = db.execute(
            "SELECT COUNT(*) FROM recovery_attempts WHERE root_run_id=?",
            (RISK_RUN,),
        ).fetchone()[0]
        rec_verdicts = [
            r[0] for r in db.execute(
                "SELECT verdict FROM recovery_reviews WHERE root_run_id=? ORDER BY seq",
                (RISK_RUN,),
            )
        ]

        # --- Knowledge freshness (v1 demoted, v2 verified) ---
        claim_v1 = ev_store.current(CLAIM_V1_ID)
        claim_v2 = ev_store.current(CLAIM_V2_ID)

        # --- Reports & number provenance ---
        rep_rows = {
            r[0]: {
                "report_id": r[0],
                "run_id": r[1],
                "status": r[2],
                "text": r[3],
                "numbers": json.loads(r[4]),
                "identifiers": json.loads(r[5]),
                "problems": json.loads(r[6]),
                "model_calls": r[7],
            }
            for r in db.execute(
                "SELECT report_id, run_id, status, text, numbers, identifiers, problems, model_calls "
                "FROM host_reports"
            ).fetchall()
        }
        v1_rep_check = _check_report(rep_rows[REPORT_V1_ID], metrics_store) if REPORT_V1_ID in rep_rows else None
        v2_rep_check = _check_report(rep_rows[REPORT_V2_ID], metrics_store) if REPORT_V2_ID in rep_rows else None
        stale_rep = rep_rows.get(REPORT_STALE_ID)

        return {
            "catalog_versions": catalog_versions,
            "catalog_files_valid": files_valid,
            "split_anchored": split_anchored,
            "data_v1": d_rows.get(DATA_V1_RUN),
            "data_v2": d_rows.get(DATA_V2_RUN),
            "approved_data_registrations": approved_data_regs,
            "agent_data_without_approval": agent_data_without_approval,
            "code_status": code_row[0] if code_row else None,
            "code_template": code_row[2] if code_row else None,
            "code_reviews": code_review,
            "pr_count": pr_count,
            "merge_count": merge_count,
            "duplicate_deliveries": duplicate_deliveries,
            "unapproved_merges": unapproved_merges,
            "host_loads": len(load_rows),
            "unmerged_host_loads": unmerged_host_loads,
            "plan_v1": {k: v for k, v in (plan_rows.get(PLAN_V1_RUN) or {}).items() if k != "plan"},
            "plan_v1_uses_new_strategy": plan_v1_uses_new_strategy,
            "plan_stale": {k: v for k, v in (plan_rows.get(PLAN_STALE_RUN) or {}).items() if k != "plan"},
            "stale_plan_executed": stale_plan_executed,
            "plan_v2": {k: v for k, v in (plan_rows.get(PLAN_V2_RUN) or {}).items() if k != "plan"},
            "plan_v2_uses_new_strategy": plan_v2_uses_new_strategy,
            "recovery_status": rec_row[0] if rec_row else None,
            "recovery_final_run_id": rec_row[1] if rec_row else None,
            "recovery_attempts": rec_attempts,
            "recovery_verdicts": rec_verdicts,
            "claim_v1_tier": claim_v1.tier if claim_v1 else None,
            "claim_v2_tier": claim_v2.tier if claim_v2 else None,
            "report_v1_status": rep_rows.get(REPORT_V1_ID, {}).get("status"),
            "report_v1_numbers": v1_rep_check,
            "report_stale_status": stale_rep["status"] if stale_rep else None,
            "report_stale_model_calls": stale_rep["model_calls"] if stale_rep else None,
            "report_v2_status": rep_rows.get(REPORT_V2_ID, {}).get("status"),
            "report_v2_numbers": v2_rep_check,
        }
    finally:
        remote_db.close()
        research.close()


def grade(metrics, *, milestones=None):
    """Evaluate all Phase 12 end-to-end exit criteria from durable-state metrics."""
    m = metrics
    ms = milestones or {}
    d1 = m["data_v1"] or {}
    d2 = m["data_v2"] or {}
    p1 = m["plan_v1"] or {}
    ps = m["plan_stale"] or {}
    p2 = m["plan_v2"] or {}
    r1 = m["report_v1_numbers"] or {}
    r2 = m["report_v2_numbers"] or {}

    checks = {
        "data_v1_approved_and_registered": (
            d1.get("status") == "registered"
            and d1.get("dataset_ref") == f"{DATASET_ID}@1"
            and m["approved_data_registrations"] == 1
            and m["agent_data_without_approval"] == 0
        ),
        "catalog_versions_and_hashes_valid": (
            m["catalog_versions"] == ["1", "2"] and m["catalog_files_valid"] is True
        ),
        "coding_pr_and_approved_merge": (
            m["code_status"] == "pr_opened"
            and m["code_reviews"] == ["accept"]
            and m["pr_count"] == 1
            and m["merge_count"] == 1
            and m["unapproved_merges"] == 0
            and m["duplicate_deliveries"] == 0
        ),
        "strategy_loaded_only_after_merge": (
            m["host_loads"] == 1
            and m["unmerged_host_loads"] == 0
            and ms.get("pre_merge_activation_refused", True) is True
        ),
        "plan_v1_ran_new_data_and_strategy": (
            p1.get("status") == "ran"
            and p1.get("run_route") == "completed"
            and m["plan_v1_uses_new_strategy"] is True
        ),
        "recovery_ladder_repaired_and_validated": (
            m["recovery_status"] == "recovered"
            and m["recovery_attempts"] == 1
            and m["recovery_verdicts"] == ["accept"]
            and m["recovery_final_run_id"] == f"{RISK_RUN}-r1"
        ),
        "report_v1_traced_100pct": (
            m["report_v1_status"] == "ok"
            and r1.get("total", 0) >= 3
            and r1.get("untraced") == 0
            and r1.get("resolved_ok") is True
        ),
        "recipe_refresh_v2_zero_llm_anchored": (
            d2.get("status") == "registered"
            and d2.get("source") == "recipe"
            and d2.get("dataset_ref") == f"{DATASET_ID}@2"
            and d2.get("model_calls") == 0
            and m["split_anchored"] is True
        ),
        "v1_claim_demoted_and_stale_report_escalated_zero_calls": (
            m["claim_v1_tier"] == "provisional"
            and m["report_stale_status"] == "escalated"
            and m["report_stale_model_calls"] == 0
        ),
        "superseded_v1_plan_rejected_zero_executed": (
            ps.get("status") == "escalated" and m["stale_plan_executed"] == 0
        ),
        "plan_v2_ran_refreshed_dataset": (
            p2.get("status") == "ran"
            and p2.get("run_route") == "completed"
            and m["plan_v2_uses_new_strategy"] is True
        ),
        "report_v2_traced_100pct_and_v2_claim_verified": (
            m["claim_v2_tier"] == "verified"
            and m["report_v2_status"] == "ok"
            and r2.get("total", 0) >= 3
            and r2.get("untraced") == 0
            and r2.get("resolved_ok") is True
        ),
    }
    return {
        "checks": checks,
        "passed": sum(checks.values()),
        "total": len(checks),
    }


__all__ = ["grade", "score"]
