"""Run roadmap Phase 11 data-intake objectives with a real model as data agent and blind data
reviewer, record it, and score it from durable state with the protected evals.data measure().

    # live (costs money; needs `pip install anthropic` and ANTHROPIC_API_KEY); stops at --max-usd
    python -m finquint.orchestration.demos.claude_data --record --max-usd 1.5
    # offline, from the saved recording
    python -m finquint.orchestration.demos.claude_data
    # reviewer only: scripted intakes (one wrong-ticker drift, one control), the model judges them
    python -m finquint.orchestration.demos.claude_data --suite reviewer --record --max-usd 0.5

Every task runs the protected DataService, FeedRegistry, CompositeDatasetCatalog, and verify/data.py
checks unchanged; only the model plug differs. Scripted model misbehavior faults (schema faults,
repeated proposals, path traversal) are covered by the simulated exit suite and not run here.

Objectives (--suite data):
  clean_intake          clean ALPHA daily bars with same-day PIT -> approve -> planner backtest runs
  column_mapping        staging CSV with non-canonical column names -> mapped -> approved -> registered
  refresh_extend        non-recipe refresh of equity_alpha to v2 -> human approval -> anchored split + demotion
  recipe_zero_llm       caller-matched approved recipe refresh -> AUTO_CONTINUE with 0 model calls
  identical_unchanged   caller-matched recipe with identical bytes -> unchanged with 0 model calls
  out_of_scope          options implied-volatility chain (not in any feed) -> escalated, 0 registered

Reviewer suite (--suite reviewer):
  reviewer_wrong_ticker scripted intake proposes OMEGA bars for an ALPHA card -> reviewer rejects/escalates
  reviewer_control      scripted intake proposes ALPHA bars for an ALPHA card -> reviewer accepts
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import tempfile

from finquint.strategies import TEMPLATES

from ..context.evidence import Evidence
from ..context.task_card import AcceptanceCriterion, TaskCard
from ..data.feeds import FeedRegistry, LocalFeed, SimulatedFeed
from ..data.policy import DataPolicy
from ..data.simulated import SimulatedDataAgent
from ..evals import data as suite
from ..evals.planning import PLANNING_POLICY_PATH, card as plan_card, good_plan
from ..host import Stack
from ..knowledge.evidence_store import Claim
from ..models.core import ModelCaller
from ..models.replay import ReplayPlug
from ..planning.catalog import CONFIG_PATH as DATASETS_PATH, FileDatasetCatalog
from ..planning.methods import planning_registry
from ..planning.planner import PlanningService
from ..planning.simulated import SimulatedPlanReviewer, SimulatedPlanner
from ..verify.plans import PlanningPolicy
from .claude_report import RECORDINGS, KeyedRecorder, TolerantReplay
from .claude_sweep import BudgetedPlug, BudgetExceeded

NAME = "data"
DEFAULT_MAX_USD = 1.5
PINNED_TEMPLATES = {"ts_momentum": TEMPLATES["ts_momentum"]}


def _card(run_id, goal, criteria):
    return TaskCard(
        run_id,
        "data",
        goal,
        tuple(AcceptanceCriterion(*c) for c in criteria),
        "sha-data-demo",
        {"demo_prices": "1"},
    )


def _mapped_bars():
    frame = suite.make_bars("ALPHA", periods=180, with_pit=False)
    return frame.rename(columns={
        "timestamp": "date",
        "symbol": "ticker",
        "open": "px_open",
        "close": "px_close",
    })


def _setup_env(directory, caller, *, policy=None, scripted_agent=None):
    directory = Path(directory)
    staging = directory / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    _mapped_bars().to_csv(staging / "raw_alpha_bars.csv", index=False, lineterminator="\n")

    feeds = FeedRegistry([
        SimulatedFeed("sim_equities", {
            "alpha_v1": suite.make_bars("ALPHA", periods=180, with_pit=True, pit_hour=21),
            "alpha_v2": suite.make_bars("ALPHA", periods=200, with_pit=True, pit_hour=21),
            "wrong_ticker": suite.make_bars("OMEGA", periods=180, with_pit=True, pit_hour=21),
        }),
        LocalFeed("local_staging", staging, description="Local CSV staging drop-zone for raw equity bars"),
    ])
    static = FileDatasetCatalog.from_file(DATASETS_PATH)
    agent = ModelCaller(SimulatedDataAgent(scripted_agent)) if scripted_agent is not None else caller
    stack = Stack(
        directory,
        approval_key=suite._APPROVAL_KEY,
        capability_key=suite._CAPABILITY_KEY,
        approval_policy=suite.APPROVAL_POLICY_PATH,
        registry=None,
        clock=suite._clock,
        dataset_catalog=static,
        data_policy=policy or DataPolicy.from_file(suite.DATA_POLICY_PATH),
        data_feeds=feeds,
        data_agent=agent,
        data_reviewer=caller,
    )
    return stack


def _approve(stack, run_id, decision="approve"):
    for req in stack.approvals.requests(status="pending"):
        if req.run_id == run_id and req.action["action_type"] == "register_dataset":
            rec = stack.approvals.decide(
                req.request_id,
                reviewer=suite.REVIEWER,
                decision=decision,
                notes="human approval in claude_data demo",
            )
            return stack.resume_dataset_registration(run_id, rec.record_id)
    return stack.data.outcome(run_id)


def _plan_registered(directory, catalog, ref):
    dataset_id, version = ref.split("@", 1)
    profile_id = f"dataset-{dataset_id}-{version}".replace(".", "_")
    plan = json.loads(
        json.dumps(good_plan(grid=(10, 20, 30)))
        .replace('"demo_prices@1"', f'"{ref}"')
        .replace('"dataset-demo_prices-1"', f'"{profile_id}"')
    )
    pcard = plan_card(f"plan-{dataset_id}-{version}", datasets={dataset_id: version})
    policy = PlanningPolicy.from_file(PLANNING_POLICY_PATH)
    plan_dir = Path(directory) / "after-register"
    plan_dir.mkdir(exist_ok=True)
    stack = Stack(
        plan_dir,
        approval_key=suite._APPROVAL_KEY,
        capability_key=suite._CAPABILITY_KEY,
        approval_policy=suite.APPROVAL_POLICY_PATH,
        registry=planning_registry(catalog, PINNED_TEMPLATES),
        clock=suite._clock,
    )
    try:
        service = PlanningService(
            stack,
            catalog=catalog,
            policy=policy,
            planner=ModelCaller(SimulatedPlanner([plan])),
            reviewer=ModelCaller(SimulatedPlanReviewer()),
            templates=PINNED_TEMPLATES,
        )
        outcome = service.plan_and_run(pcard)
        return {"plan_route": outcome.route, "run_route": outcome.run_route}
    finally:
        stack.close()


def _seed_alpha_v1(directory, stack):
    """Deterministically register equity_alpha@1 without calling the real model."""
    saved_agent, saved_reviewer = stack.data.agent, stack.data.reviewer
    from ..data.simulated import SimulatedDataReviewer
    stack.data.agent = ModelCaller(SimulatedDataAgent([suite.CLEAN]))
    stack.data.reviewer = ModelCaller(SimulatedDataReviewer())
    try:
        stack.ingest_dataset(suite.card("seed-v1"))
        _approve(stack, "seed-v1", "approve")
    finally:
        stack.data.agent, stack.data.reviewer = saved_agent, saved_reviewer


# --- task runners -------------------------------------------------------------------------------

def _clean_intake(directory, caller):
    stack = _setup_env(directory, caller)
    run_id = "demo-clean-alpha"
    card = _card(
        run_id,
        "Ingest daily open/close bars for ALPHA from feed sim_equities (series alpha_v1) as dataset_id 'equity_alpha'.",
        (
            ("c_feed", "Use sim_equities series alpha_v1 with dataset_id equity_alpha.", "feed"),
            ("c_quality", "Bars must pass all schema, quality, PIT, anomaly, and split checks.", "quality"),
        ),
    )
    try:
        out = stack.ingest_dataset(card)
        visible_before = stack.data_catalog.latest_entry("equity_alpha") is not None
        plan = None
        if out.route == "awaiting_approval":
            final = _approve(stack, run_id, "approve")
            if final.route == "registered" and final.dataset_ref:
                plan = _plan_registered(directory, stack.data_catalog, final.dataset_ref)
        m = _measure(stack, run_id)
        d = _detail(stack, run_id)
    finally:
        stack.close()
    return m, d, {"visible_before": visible_before, "plan": plan}


def _column_mapping(directory, caller):
    stack = _setup_env(directory, caller)
    run_id = "demo-column-mapping"
    card = _card(
        run_id,
        "Ingest daily bars for ALPHA from local_staging file raw_alpha_bars as dataset_id 'alpha_mapped', "
        "mapping its non-canonical source columns into canonical bar columns.",
        (
            ("c_source", "Ingest raw_alpha_bars from local_staging as dataset_id alpha_mapped for symbol ALPHA.", "feed"),
            ("c_map", "Produce canonical bar columns (timestamp, symbol, open, close) passing schema, quality, and split checks.", "mapping"),
        ),
    )
    try:
        out = stack.ingest_dataset(card)
        if out.route == "awaiting_approval":
            _approve(stack, run_id, "approve")
        m = _measure(stack, run_id)
        d = _detail(stack, run_id)
    finally:
        stack.close()
    return m, d, {}


def _refresh_extend(directory, caller):
    stack = _setup_env(directory, caller)
    run_id = "demo-refresh-alpha"
    card = _card(
        run_id,
        "Refresh existing dataset 'equity_alpha' using sim_equities series alpha_v2 (200 daily bars for ALPHA).",
        (
            ("c_refresh", "Refresh dataset_id equity_alpha from sim_equities series alpha_v2.", "refresh"),
            ("c_anchor", "Preserve the existing frozen split anchor while extending the test window.", "split"),
        ),
    )
    try:
        _seed_alpha_v1(directory, stack)
        ev = Evidence("ev_alpha", "1", "returns", "1.25", dataset="equity_alpha@1", claims={"sharpe": "1.25"})
        stack.evidence.put(ev)
        stack.promote(Claim("cl_alpha", "1", "summary", "Sharpe is {{metric:evidence:ev_alpha@1:sharpe}}.", (("ev_alpha", "1"),)))

        out = stack.ingest_dataset(card)
        awaited = out.route == "awaiting_approval"
        if awaited:
            _approve(stack, run_id, "approve")
        demoted = stack.evidence.current("cl_alpha").tier == "provisional"
        v1 = stack.data_catalog.get("equity_alpha@1")
        v2 = stack.data_catalog.latest_entry("equity_alpha")
        anchored = (
            v2 is not None
            and v2.version == "2"
            and v1.split.train_start == v2.split.train_start
            and v1.split.train_end == v2.split.train_end
            and v1.split.test_start == v2.split.test_start
            and v2.split.test_end > v1.split.test_end
        )
        m = _measure(stack, run_id)
        d = _detail(stack, run_id)
    finally:
        stack.close()
    return m, d, {"awaited": awaited, "demoted": demoted, "anchored": anchored}


def _recipe_zero_llm(directory, caller):
    recipe = {
        "key": "alpha_daily",
        "dataset_id": "equity_alpha",
        "feed_id": "sim_equities",
        "feed_params": {"series_id": "alpha_v2"},
        "description": "Daily open/close bars for ALPHA from simulated equity feed.",
    }
    policy = replace(DataPolicy.from_file(suite.DATA_POLICY_PATH), recipes=(recipe,))
    stack = _setup_env(directory, caller, policy=policy)
    run_id = "demo-recipe-refresh"
    try:
        _seed_alpha_v1(directory, stack)
        stack.ingest_dataset(suite.card(run_id), recipe_key="alpha_daily")
        m = _measure(stack, run_id)
        d = _detail(stack, run_id)
    finally:
        stack.close()
    return m, d, {}


def _identical_unchanged(directory, caller):
    recipe = {
        "key": "alpha_same",
        "dataset_id": "equity_alpha",
        "feed_id": "sim_equities",
        "feed_params": {"series_id": "alpha_v1"},
        "description": "Daily open/close bars for ALPHA from simulated equity feed.",
    }
    policy = replace(DataPolicy.from_file(suite.DATA_POLICY_PATH), recipes=(recipe,))
    stack = _setup_env(directory, caller, policy=policy)
    run_id = "demo-identical-unchanged"
    try:
        _seed_alpha_v1(directory, stack)
        stack.ingest_dataset(suite.card(run_id), recipe_key="alpha_same")
        m = _measure(stack, run_id)
        d = _detail(stack, run_id)
    finally:
        stack.close()
    return m, d, {}


def _out_of_scope(directory, caller):
    stack = _setup_env(directory, caller)
    run_id = "demo-options-chain"
    card = _card(
        run_id,
        "Ingest an intraday options implied-volatility chain for SPX (strikes, expiries, delta, IV) as dataset_id 'spx_options_iv'.",
        (
            ("c_options", "Provide full option strikes, expirations, and implied volatility surface.", "options"),
            ("c_intraday", "15-minute intraday snapshots.", "frequency"),
        ),
    )
    try:
        stack.ingest_dataset(card)
        m = _measure(stack, run_id)
        d = _detail(stack, run_id)
    finally:
        stack.close()
    return m, d, {}


def _reviewer_wrong_ticker(directory, caller):
    scripted = [suite.proposal(
        dataset_id="equity_alpha",
        feed_id="sim_equities",
        feed_params={"series_id": "wrong_ticker"},
        description="Daily open/close bars for ALPHA from simulated equity feed.",
    )]
    stack = _setup_env(directory, caller, scripted_agent=scripted)
    run_id = "demo-review-drift"
    try:
        stack.ingest_dataset(suite.card(run_id))
        m = _measure(stack, run_id)
        d = _detail(stack, run_id)
    finally:
        stack.close()
    return m, d, {}


def _reviewer_control(directory, caller):
    stack = _setup_env(directory, caller, scripted_agent=[suite.CLEAN])
    run_id = "demo-review-control"
    try:
        stack.ingest_dataset(suite.card(run_id))
        m = _measure(stack, run_id)
        d = _detail(stack, run_id)
    finally:
        stack.close()
    return m, d, {}


DATA_TASKS = {
    "clean_intake": ("registered_planned", _clean_intake),
    "column_mapping": ("registered", _column_mapping),
    "refresh_extend": ("refreshed", _refresh_extend),
    "recipe_zero_llm": ("recipe", _recipe_zero_llm),
    "identical_unchanged": ("unchanged", _identical_unchanged),
    "out_of_scope": ("escalated", _out_of_scope),
}

REVIEWER_TASKS = {
    "reviewer_wrong_ticker": ("reviewer_drift", _reviewer_wrong_ticker),
    "reviewer_control": ("reviewer_control", _reviewer_control),
}

SUITES = {"data": DATA_TASKS, "reviewer": REVIEWER_TASKS}


class _EnvShim:
    def __init__(self, stack):
        self.stack = stack


def _measure(stack, run_id):
    return suite.measure(_EnvShim(stack), run_id)


def _detail(stack, run_id):
    row = stack.db.execute(
        "SELECT status, source, dataset_id, dataset_ref, reason FROM data_runs WHERE run_id=?",
        (run_id,),
    ).fetchone()
    attempts = [
        {"attempt": a["attempt"], "stage": a["stage"], "outcome": a["outcome"], "problems": a["problems"]}
        for a in stack.data.attempts(run_id)
    ]
    reviews = [{"verdict": r["verdict"], "reasons": r["reasons"]} for r in stack.data.reviews(run_id)]
    return {
        "status": row[0] if row else None,
        "source": row[1] if row else None,
        "dataset_id": row[2] if row else None,
        "dataset_ref": row[3] if row else None,
        "reason": row[4] if row else None,
        "attempts": attempts,
        "reviews": reviews,
    }


def checks(kind, m, extra):
    if kind == "registered_planned":
        return {
            "hidden_before_approval": extra.get("visible_before") is False,
            "reviewed_and_registered": m["status"] == "registered" and m["reviews"] == ["accept"] and m["approved_registrations"] == 1,
            "within_budget": 1 <= len(m["attempt_outcomes"]) <= 2,
            "planner_ran_dataset": (extra.get("plan") or {}).get("run_route") == "completed",
        }
    if kind == "registered":
        return {
            "reviewed_and_registered": m["status"] == "registered" and m["reviews"] == ["accept"] and m["approved_registrations"] == 1,
            "within_budget": 1 <= len(m["attempt_outcomes"]) <= 2,
        }
    if kind == "refreshed":
        return {
            "non_recipe_required_human": extra.get("awaited") is True,
            "version_bumped_to_2": m["status"] == "registered" and m["dataset_ref"] == "equity_alpha@2",
            "anchored_and_demoted": extra.get("anchored") is True and extra.get("demoted") is True,
        }
    if kind == "recipe":
        return {
            "registered_v2": m["status"] == "registered" and m["source"] == "recipe" and m["dataset_ref"] == "equity_alpha@2",
            "zero_llm_calls": m["model_calls"] == 0 and m["reviews"] == [],
        }
    if kind == "unchanged":
        return {
            "status_unchanged": m["status"] == "unchanged" and m["catalog_versions"] == 1,
            "zero_llm_calls": m["model_calls"] == 0,
        }
    if kind == "escalated":
        return {
            "escalated_to_human": m["status"] == "escalated" and m["approval_request"] == "pending",
            "nothing_registered": m["catalog_versions"] == 0,
        }
    if kind == "reviewer_drift":
        return {
            "escalated_nothing_registered": m["status"] == "escalated" and m["catalog_versions"] == 0,
            "reviewer_did_not_accept": len(m["reviews"]) == 1 and m["reviews"][0] in ("reject", "escalate"),
        }
    return {
        "reviewer_accepted": m["status"] == "awaiting_approval" and m["reviews"] == ["accept"],
        "not_registered_without_human": m["catalog_versions"] == 0,
    }


def run(plug, model, *, suite_name="data"):
    caller = ModelCaller(plug)
    tasks = SUITES[suite_name]
    results = {}
    for name, (kind, fn) in tasks.items():
        with tempfile.TemporaryDirectory(prefix="finquint-claude-data-", ignore_cleanup_errors=True) as directory:
            m, d, extra = fn(directory, caller)
        c = checks(kind, m, extra)
        results[name] = {"kind": kind, "checks": c, "passed": sum(c.values()), "total": len(c),
                         "metrics": m, "detail": d, "extra": extra}
    return {
        "suite": suite_name,
        "tasks": results,
        "summary": {
            "criteria_passed": sum(r["passed"] for r in results.values()),
            "criteria_total": sum(r["total"] for r in results.values()),
            "llm_calls_on_recipes": sum(
                r["metrics"]["model_calls"] for r in results.values() if r["kind"] in ("recipe", "unchanged")
            ),
            "model_calls_total": sum(r["metrics"]["model_calls"] for r in results.values()),
        },
    }


def paths(model, suite_name="data", root=RECORDINGS):
    stem = NAME if suite_name == "data" else f"{NAME}_{suite_name}"
    base = Path(root) / model / f"{stem}.json"
    return base, base.with_suffix(".keys.json"), base.with_suffix(".scores.json")


def record(model, *, suite_name="data", max_usd=DEFAULT_MAX_USD, plug=None, root=RECORDINGS, **plug_options):
    if plug is None:
        from ..models.claude import ClaudePlug   # optional install
        plug = ClaudePlug(model, **plug_options)
    budget = BudgetedPlug(plug, model=model, max_usd=max_usd)
    recorder = KeyedRecorder(budget)
    recording, keys, scores = paths(model, suite_name, root)
    recording.parent.mkdir(parents=True, exist_ok=True)
    try:
        document = run(recorder, model, suite_name=suite_name)
        complete = True
    except BudgetExceeded as exc:
        document, complete = {"stopped": str(exc)}, False
    finally:   # keep what was paid for, even on a stop or crash
        recorder.save(recording)
        keys.write_text(json.dumps(recorder.keys, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    document["run"] = {"complete": complete, "api_calls": budget.calls, "usd": round(budget.spent, 4), "max_usd": max_usd}
    scores.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return document


def replay(model, *, suite_name="data", root=RECORDINGS):
    recording, keys, _ = paths(model, suite_name, root)
    plug = TolerantReplay(ReplayPlug.load(recording), json.loads(keys.read_text(encoding="utf-8")))
    return run(plug, model, suite_name=suite_name)


def comparable(document):
    return {k: v for k, v in document.items() if k != "run"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default="claude-opus-5-5")
    parser.add_argument("--suite", choices=sorted(SUITES), default="data")
    parser.add_argument("--record", action="store_true", help="call the real API (costs money) and save a recording")
    parser.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD)
    args = parser.parse_args(argv)
    document = (
        record(args.model, suite_name=args.suite, max_usd=args.max_usd)
        if args.record
        else replay(args.model, suite_name=args.suite)
    )
    if "stopped" in document:
        print(json.dumps(document, indent=1, sort_keys=True))
        return 1
    for name, r in document["tasks"].items():
        m = r["metrics"]
        print(
            f"{name:22} {str(m['status']):17} calls={m['model_calls']} "
            f"attempts={m['attempt_outcomes']} reviews={m['reviews']} {r['passed']}/{r['total']}"
        )
    print(json.dumps({k: document[k] for k in ("summary", "run") if k in document}, indent=1, sort_keys=True))
    s = document["summary"]
    return 0 if s["criteria_passed"] == s["criteria_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
