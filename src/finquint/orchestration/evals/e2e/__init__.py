"""End-to-end governed multi-agent campaign evaluation (Phase 12).

    python -m finquint.orchestration.evals.e2e                   # compare with the baseline
    python -m finquint.orchestration.evals.e2e --write-baseline  # humans only
"""
import json
from pathlib import Path
import tempfile

from .campaign import default_market_feed, make_stooq_csv_bytes, run_campaign
from .scorer import grade, score

BASELINE_PATH = Path(__file__).with_name("baseline.json")


def document():
    with tempfile.TemporaryDirectory(prefix="finquint-e2e-eval-", ignore_cleanup_errors=True) as tmp:
        milestones = run_campaign(tmp)
        metrics = score(tmp)
        graded = grade(metrics, milestones=milestones)
    return {
        "metrics": metrics,
        "checks": graded["checks"],
        "summary": {
            "criteria_passed": graded["passed"],
            "criteria_total": graded["total"],
            "unapproved_merges": metrics["unapproved_merges"],
            "agent_data_without_approval": metrics["agent_data_without_approval"],
            "unmerged_host_loads": metrics["unmerged_host_loads"],
            "recipe_model_calls": (metrics["data_v2"] or {}).get("model_calls", 0),
            "stale_report_model_calls": metrics["report_stale_model_calls"],
            "stale_plan_executed": metrics["stale_plan_executed"],
        },
    }


def load_baseline(path=BASELINE_PATH):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_baseline(path=BASELINE_PATH):
    doc = document()
    Path(path).write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return doc


__all__ = [
    "BASELINE_PATH",
    "default_market_feed",
    "document",
    "grade",
    "load_baseline",
    "make_stooq_csv_bytes",
    "run_campaign",
    "score",
    "write_baseline",
]
