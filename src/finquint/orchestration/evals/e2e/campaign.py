"""End-to-end governed multi-agent research campaign (Phase 12).

Runs ALL governed layers on ONE host Stack and ONE SQLite database:
  1. Data Agent      HttpMarketFeed (Stooq CSV) -> checks -> blind review -> signed human approval -> market_spy@1
  2. Coding Agent    mean_reversion strategy -> static/sandbox conformance -> blind review -> PR -> human merge
                     -> live activation on Stack (refused before merge with NotMerged)
  3. Planning Agent  plan & execute mean_reversion on market_spy@1 (train search -> test backtest -> summary)
  4. Recovery Ladder failing rolling_volatility(window=60) on 40-return slice -> repaired -> blind validated -> recovered
  5. Knowledge & Report promote verified claim on market_spy@1 -> write 100%-traced report (backtest + recovered vol)
  6. Data Refresh    approved recipe refreshes market_spy@2 via AUTO_CONTINUE (0 LLM calls, anchored split)
  7. Freshness Gate  v1 claim demoted -> stale report escalates (0 LLM calls) -> superseded v1 plan rejected
  8. Re-Plan & Report plan & execute mean_reversion on market_spy@2 -> promote v2 claim -> fresh 100%-traced report

Every agent plugs through ModelCaller, so the exact same campaign runs deterministically in CI
(simulated agents + RecordedFeed over fixture Stooq CSV) or with a real model (demos/claude_e2e.py).
"""
from dataclasses import replace
from datetime import datetime, timezone
import json
from math import cos, sin
from pathlib import Path
from urllib import parse as urlparse

import pandas as pd

from finquint.autonomous import Call, Request, Source
from finquint.strategies import TEMPLATES

from ...coding import examples as coding_examples
from ...coding.loop import NotMerged
from ...coding.policy import CONFIG_PATH as CODING_POLICY_PATH, CodingPolicy
from ...coding.sandbox import SubprocessSandbox
from ...coding.simulated import SimulatedCodeReviewer, SimulatedCoder
from ...context.tags import card_line, criterion_line
from ...context.task_card import AcceptanceCriterion, TaskCard
from ...data.feeds import FeedRegistry
from ...data.market_feeds import HttpMarketFeed, MarketInstrument, RecordedFeed
from ...data.policy import CONFIG_PATH as DATA_POLICY_PATH, DataPolicy
from ...data.simulated import SimulatedDataAgent, SimulatedDataReviewer
from ...host import Stack
from ...knowledge.evidence_store import Claim
from ...knowledge.reporting import REPORT_SYSTEM, REPORT_TEXT_SCHEMA
from ...models.core import ModelCaller
from ...models.simulated import SimulatedReporter
from ...models.socket import SOCKET_VERSION, Capabilities, ModelReply, ModelRequest, Segment, SegmentRole, Usage
from ...planning.catalog import CONFIG_PATH as DATASETS_PATH, FileDatasetCatalog
from ...planning.simulated import SimulatedPlanReviewer
from ...recovery.policy import CONFIG_PATH as RECOVERY_POLICY_PATH, RecoveryPolicy
from ...recovery.simulated import SimulatedRepairer, SimulatedValidator
from ...verify.plans import PlanningPolicy
from ..coding import make_fixture_repo
from ..planning import PLANNING_POLICY_PATH
from ..soak import Remote

REPO_ROOT = Path(__file__).resolve().parents[5]
APPROVAL_POLICY_PATH = REPO_ROOT / "configs" / "approval_policy.json"
REVIEWER = "walleva1715"

_APPROVAL_KEY = b"e2e-eval-approval-key-0000000000"
_CAPABILITY_KEY = b"e2e-eval-capability-key-00000000"
PINNED_TEMPLATES = {"ts_momentum": TEMPLATES["ts_momentum"]}

# Fixed wall-clock time after both 180-bar and 200-bar 2024 daily series.
FIXED_CLOCK = datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp()

RECIPE_KEY = "spy_daily_refresh"
DATASET_ID = "market_spy"
FEED_ID = "market_stooq"
DATA_V1_RUN = "e2e-data-v1"
DATA_V2_RUN = "e2e-data-v2"
CODE_RUN = "e2e-code"
PLAN_V1_RUN = "e2e-plan-v1"
PLAN_STALE_RUN = "e2e-plan-stale"
PLAN_V2_RUN = "e2e-plan-v2"
RISK_RUN = "e2e-risk"
REPORT_V1_ID = "report-e2e-v1"
REPORT_STALE_ID = "report-e2e-stale"
REPORT_V2_ID = "report-e2e-v2"
CLAIM_V1_ID = "cl_e2e_v1"
CLAIM_V2_ID = "cl_e2e_v2"


def make_stooq_csv_bytes(*, periods=180, start="2024-01-02", base=450.0):
    """Deterministic daily OHLCV CSV bytes in Stooq format with realistic oscillating price action."""
    dates = pd.bdate_range(start, periods=periods)
    lines = ["Date,Open,High,Low,Close,Volume"]
    for i, dt in enumerate(dates):
        close = round(base + 0.08 * i + 12.0 * sin(i / 4.5) + 4.0 * cos(i / 2.3), 4)
        open_px = round(close - 0.65 * sin(i / 3.1), 4)
        high = round(max(open_px, close) + 1.2, 4)
        low = round(min(open_px, close) - 1.2, 4)
        vol = 50_000_000 + (i % 11) * 1_250_000
        lines.append(f"{dt.strftime('%Y-%m-%d')},{open_px:.4f},{high:.4f},{low:.4f},{close:.4f},{vol}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def default_market_feed(*, snapshot_path=None):
    """Host-owned HttpMarketFeed (Stooq provider) backed by deterministic fixture CSV transport
    and wrapped in RecordedFeed (replaying from snapshot_path when provided)."""
    if snapshot_path is not None and Path(snapshot_path).is_file():
        return RecordedFeed.load(snapshot_path)
    v1_csv = make_stooq_csv_bytes(periods=180)
    v2_csv = make_stooq_csv_bytes(periods=200)

    def fixture_transport(url, _headers, _timeout):
        qs = urlparse.parse_qs(urlparse.urlparse(url).query)
        end_tag = (qs.get("d2") or [""])[0]
        if end_tag == "20240909":
            return v1_csv
        if end_tag == "20241007":
            return v2_csv
        raise ValueError(f"unexpected fixture URL: {url}")

    instruments = (
        MarketInstrument(
            instrument_id="spy_v1",
            symbol="SPY",
            vendor_symbol="spy.us",
            description="SPDR S&P 500 ETF daily bars through 2024-09-09 (180 trading days)",
            start_date="2024-01-02",
            end_date="2024-09-09",
        ),
        MarketInstrument(
            instrument_id="spy_v2",
            symbol="SPY",
            vendor_symbol="spy.us",
            description="SPDR S&P 500 ETF daily bars through 2024-10-07 (200 trading days)",
            start_date="2024-01-02",
            end_date="2024-10-07",
        ),
    )
    inner = HttpMarketFeed(
        FEED_ID,
        instruments,
        provider="stooq",
        description="Read-only Stooq daily equity/ETF bar feed",
        bar_close_rule="end_of_utc_day",
        min_interval_seconds=0.0,
        transport=fixture_transport,
    )
    return RecordedFeed.recording(inner)


def _data_card(run_id, goal, criteria):
    return TaskCard(
        run_id,
        "data",
        goal,
        tuple(AcceptanceCriterion(*c) for c in criteria),
        "sha-e2e-v1",
        {"demo_prices": "1"},
    )


def _code_card():
    return TaskCard(
        CODE_RUN,
        "code",
        "Write a mean-reversion strategy template named 'mean_reversion' for one symbol.",
        (
            AcceptanceCriterion("c_signal", "Fade deviations of the close from its rolling mean.", "signal"),
            AcceptanceCriterion("c_params", "Expose window, entry_z, exit_z, and units as bounded parameters.", "parameters"),
        ),
        "sha-e2e-v1",
        {DATASET_ID: "1"},
    )


def _plan_card(run_id, version, *, strategy_name="mean_reversion"):
    return TaskCard(
        run_id,
        "plan",
        f"Tune strategy '{strategy_name}' on the train window of {DATASET_ID}@{version} and evaluate out-of-sample performance on the test window.",
        (
            AcceptanceCriterion("c_review", f"Review the profile of {DATASET_ID}@{version} before running.", "review"),
            AcceptanceCriterion("c_oos", f"Tune '{strategy_name}' on train only and evaluate out-of-sample Sharpe on test.", "oos"),
        ),
        "sha-e2e-v2",
        {DATASET_ID: version},
        budget_limits={"plan_cost": 60},
    )


def _risk_card():
    return TaskCard(
        RISK_RUN,
        "risk",
        "Compute annualized rolling volatility over the recent out-of-sample market return slice.",
        (
            AcceptanceCriterion("c_vol", "Produce a valid annualized rolling volatility estimate on the provided return slice.", "volatility"),
        ),
        "sha-e2e-v2",
        {DATASET_ID: "1"},
    )


def _scripted_plan(dataset_ref, strategy_name="mean_reversion"):
    dataset_id, version = dataset_ref.split("@", 1)
    profile_id = f"dataset-{dataset_id}-{version}".replace(".", "_")
    return {
        "calls": [
            {
                "task_id": "review",
                "method": "source_review",
                "parameters": {"source_ids": [profile_id]},
                "dependencies": [],
                "criteria": ["c_review"],
                "rationale": "inspect pinned dataset profile",
            },
            {
                "task_id": "search",
                "method": "parameter_search",
                "parameters": {
                    "dataset": dataset_ref,
                    "strategy": strategy_name,
                    "window": "train",
                    "grid": {"window": [15, 20, 30]},
                    "objective": "sharpe_ratio",
                },
                "dependencies": ["review"],
                "criteria": ["c_oos"],
                "rationale": "tune lookback window on train split only",
            },
            {
                "task_id": "bt_test",
                "method": "backtest",
                "parameters": {
                    "dataset": dataset_ref,
                    "strategy": strategy_name,
                    "window": "test",
                    "params_from": "search",
                },
                "dependencies": ["search"],
                "criteria": ["c_oos"],
                "rationale": "evaluate best train parameters out of sample on test split",
            },
            {
                "task_id": "perf",
                "method": "performance_summary",
                "parameters": {"source_task": "bt_test"},
                "dependencies": ["bt_test"],
                "criteria": ["c_oos"],
                "rationale": "summarize out-of-sample performance metrics",
            },
        ]
    }


def _report_request(report_id, run_id, objective, segment, criteria, extra_ids=()):
    lines = [card_line(run_id, "report", "sha-e2e-v2", {}, objective)]
    lines += [criterion_line(cid, topic, text) for cid, topic, text in criteria]
    ids = tuple(extra_ids) + tuple(cid for cid, _, _ in criteria)
    return ModelRequest(
        run_id,
        report_id,
        (
            Segment(SegmentRole.SYSTEM, REPORT_SYSTEM, stable=True),
            Segment(SegmentRole.TASK_CARD, "\n".join(lines), stable=True, ids=ids),
            segment,
            Segment(SegmentRole.VOLATILE, "Write the report: one section per acceptance criterion using only placeholders for the listed metrics."),
        ),
        REPORT_TEXT_SCHEMA,
        max_output_tokens=512,
    )


class _CampaignPlanner:
    """Deterministic campaign planner that plans for whichever dataset ref is pinned on the card."""

    socket_version = SOCKET_VERSION
    name = "simulated-e2e-planner-v1"
    capabilities = Capabilities(context_window=200_000)

    def __init__(self, strategy_name="mean_reversion"):
        self.strategy_name = strategy_name

    def complete(self, request):
        text = request.text()
        ref = f"{DATASET_ID}@2" if f"{DATASET_ID}@2" in text else f"{DATASET_ID}@1"
        body = json.dumps(_scripted_plan(ref, self.strategy_name), sort_keys=True)
        return ModelReply(body, self.name, Usage(len(text) // 4, len(body) // 4, exact=False))


def _oos_task_ids(state):
    """Find the executed plan's test-window backtest and its performance summary by method and
    parameters, not by task_id: a real planner names its own tasks."""
    calls = state["plan"]["calls"]
    backtest = next(
        c["task_id"] for c in calls
        if c["method"] == "backtest" and c.get("parameters", {}).get("window") == "test"
    )
    summaries = [c["task_id"] for c in calls if c["method"] == "performance_summary"]
    summary = next(
        (c["task_id"] for c in calls
         if c["method"] == "performance_summary" and c.get("parameters", {}).get("source_task") == backtest),
        summaries[0] if summaries else None,
    )
    return backtest, summary


def _approve_data(stack, run_id):
    for req in stack.approvals.requests(status="pending"):
        if req.run_id == run_id and req.action["action_type"] == "register_dataset":
            rec = stack.approvals.decide(
                req.request_id,
                reviewer=REVIEWER,
                decision="approve",
                notes="human approved dataset registration in e2e campaign",
            )
            return stack.resume_dataset_registration(run_id, rec.record_id)
    return stack.data.outcome(run_id)


def _approve_merge(stack, run_id):
    for req in stack.approvals.requests(status="pending"):
        if req.run_id == run_id and req.action["action_type"] == "merge_to_main":
            rec = stack.approvals.decide(
                req.request_id,
                reviewer=REVIEWER,
                decision="approve",
                notes="human approved agent strategy merge in e2e campaign",
            )
            stack.coding.scheduler(run_id).resume(req.branch_id, {"approval_record_id": rec.record_id})
    stack.worker.drain()


def run_campaign(
    directory,
    *,
    market_feed=None,
    sandbox=None,
    data_agent=None,
    data_reviewer=None,
    coder_agent=None,
    code_reviewer=None,
    planner_agent=None,
    plan_reviewer=None,
    repairer=None,
    validator=None,
    reporter=None,
    strategy_name="mean_reversion",
    clock=None,
):
    """Run the 8-stage end-to-end governed campaign on one Stack in `directory`.

    Returns a plain-JSON metadata summary of execution milestones (the scorer verifies everything
    independently from durable SQLite state, remote deliveries, and catalog files).
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    clock_fn = clock or (lambda: FIXED_CLOCK)

    feed = market_feed if market_feed is not None else default_market_feed()
    feeds = FeedRegistry([feed])
    recipe = {
        "key": RECIPE_KEY,
        "dataset_id": DATASET_ID,
        "feed_id": feed.feed_id,
        "feed_params": {"instrument_id": "spy_v2"},
        "description": "SPDR S&P 500 ETF daily bars from Stooq feed.",
    }
    data_policy = replace(DataPolicy.from_file(DATA_POLICY_PATH), recipes=(recipe,))
    coding_policy = CodingPolicy.from_file(CODING_POLICY_PATH)
    planning_policy = PlanningPolicy.from_file(PLANNING_POLICY_PATH)
    recovery_policy = RecoveryPolicy.from_file(RECOVERY_POLICY_PATH)

    fixture_repo = make_fixture_repo(directory / "repo")
    remote = Remote(directory / "remote.sqlite")
    static_catalog = FileDatasetCatalog.from_file(DATASETS_PATH)
    sandbox = sandbox if sandbox is not None else SubprocessSandbox(coding_policy)

    # Default deterministic agents when no real ModelCaller is supplied.
    if data_agent is None:
        data_agent = ModelCaller(SimulatedDataAgent([{
            "dataset_id": DATASET_ID,
            "feed_id": feed.feed_id,
            "feed_params": {"instrument_id": "spy_v1"},
            "description": "SPDR S&P 500 ETF daily bars from Stooq feed.",
            "rationale": "ingest daily SPY bars from allowlisted Stooq feed",
        }]))
    if data_reviewer is None:
        data_reviewer = ModelCaller(SimulatedDataReviewer())
    if coder_agent is None:
        coder_agent = ModelCaller(SimulatedCoder([{
            "module": "mean_reversion",
            "source": coding_examples.MEAN_REVERSION,
            "rationale": "implement rolling z-score mean reversion template",
        }]))
    if code_reviewer is None:
        code_reviewer = ModelCaller(SimulatedCodeReviewer())
    if planner_agent is None:
        planner_agent = ModelCaller(_CampaignPlanner(strategy_name))
    if plan_reviewer is None:
        plan_reviewer = ModelCaller(SimulatedPlanReviewer())
    if repairer is None:
        repairer = ModelCaller(SimulatedRepairer([{"set": {"window": 40}}]))
    if validator is None:
        validator = ModelCaller(SimulatedValidator())
    if reporter is None:
        reporter = ModelCaller(SimulatedReporter())

    stack = Stack(
        directory,
        approval_key=_APPROVAL_KEY,
        capability_key=_CAPABILITY_KEY,
        approval_policy=APPROVAL_POLICY_PATH,
        registry=None,   # auto-built from live CompositeDatasetCatalog + live Stack.templates
        tools=remote.tools(),
        clock=clock_fn,
        reporter=reporter,
        recovery_policy=recovery_policy,
        repairer=repairer,
        validator=validator,
        dataset_catalog=static_catalog,
        planning_policy=planning_policy,
        planner_agent=planner_agent,
        plan_reviewer=plan_reviewer,
        coding_policy=coding_policy,
        coding_sandbox=sandbox,
        coder_agent=coder_agent,
        code_reviewer=code_reviewer,
        templates=PINNED_TEMPLATES,
        repo_root=fixture_repo,
        data_policy=data_policy,
        data_feeds=feeds,
        data_agent=data_agent,
        data_reviewer=data_reviewer,
    )
    milestones = {}
    try:
        stack.recover()

        # 1. Data Agent intake (v1) from HttpMarketFeed -> hidden before approval -> human approval -> registered
        data_v1_card = _data_card(
            DATA_V1_RUN,
            f"Ingest daily SPY bars from feed {feed.feed_id} (instrument spy_v1) as dataset_id '{DATASET_ID}'.",
            (
                ("c_feed", f"Use {feed.feed_id} instrument spy_v1 with dataset_id {DATASET_ID} for symbol SPY.", "feed"),
                ("c_quality", "Pass all schema, quality, PIT, anomaly, and split checks.", "quality"),
            ),
        )
        d1_pre = stack.ingest_dataset(data_v1_card)
        milestones["data_v1_hidden_before_approval"] = stack.data_catalog.latest_entry(DATASET_ID) is None
        d1 = _approve_data(stack, DATA_V1_RUN) if d1_pre.route == "awaiting_approval" else d1_pre
        milestones["data_v1_ref"] = d1.dataset_ref

        # 2. Coding Agent develops strategy -> pre-merge activation refused -> human merge -> live activation
        code_out = stack.develop_strategy(_code_card())
        pre_merge_refused = False
        try:
            stack.activate_merged_strategy(CODE_RUN)
        except NotMerged:
            pre_merge_refused = True
        milestones["pre_merge_activation_refused"] = pre_merge_refused
        if code_out.route == "pr_opened":
            _approve_merge(stack, CODE_RUN)
            activated = stack.activate_merged_strategy(CODE_RUN)
            active_strategy = activated.name
        else:
            active_strategy = strategy_name
        milestones["activated_strategy"] = active_strategy

        # 3. Planning Agent plans & runs newly merged strategy on newly registered dataset market_spy@1
        p1 = stack.plan_research(_plan_card(PLAN_V1_RUN, "1", strategy_name=active_strategy))
        milestones["plan_v1_route"] = p1.route
        milestones["plan_v1_run_route"] = p1.run_route

        # 4. Recovery Ladder repairs failing rolling_volatility on a 40-return slice of the dataset's own
        #    test-window close-to-close returns (independent of whether the tuned strategy traded)
        plan_v1_state = stack.runs.load(PLAN_V1_RUN)
        _, perf_v1_id = _oos_task_ids(plan_v1_state)
        test_closes = stack.data_catalog.load(f"{DATASET_ID}@1", "test")["close"].astype(float).tolist()
        market_returns = [round(b / a - 1.0, 10) for a, b in zip(test_closes, test_closes[1:])][-40:]
        risk_req = Request(
            RISK_RUN,
            "Annualized rolling volatility on recent out-of-sample market returns.",
            "sha-e2e-v2",
            (
                Call("src", "source_review", {"source_ids": ["e2e_returns"]}),
                Call("vol", "rolling_volatility",
                     {"returns": market_returns, "window": 60, "annualization": 252}, ("src",)),
            ),
            (Source("e2e_returns", f"dataset://{DATASET_ID}@1/test", "1",
                    "Last 40 daily close-to-close SPY returns in the test window of market_spy@1."),),
            max_attempts=2,
        )
        risk_out = stack.run_research(risk_req, card=_risk_card())
        milestones["risk_route"] = risk_out.route
        milestones["risk_final_run_id"] = risk_out.final_run_id

        # 5. Promote verified claim on v1 run evidence & write 100%-traced report (backtest + recovered vol)
        ev_perf = stack.evidence.current(f"run-{PLAN_V1_RUN}-{perf_v1_id}")
        perf_v1 = plan_v1_state["tasks"][perf_v1_id]["output"]
        promo_v1 = stack.promote(Claim(
            CLAIM_V1_ID,
            "1",
            "performance",
            f"Out-of-sample Sharpe on {DATASET_ID} is {{{{metric:run:{PLAN_V1_RUN}/{perf_v1_id}:sharpe_ratio|.3f}}}}.",
            ((ev_perf.evidence_id, ev_perf.version),),
            run_id=PLAN_V1_RUN,
            claims={"verified_sharpe": str(perf_v1["sharpe_ratio"])},
        ))
        milestones["claim_v1_promoted"] = promo_v1.promoted
        risk_ref_run = risk_out.final_run_id or RISK_RUN
        v1_refs = (
            (f"run:{PLAN_V1_RUN}/{perf_v1_id}", "sharpe_ratio"),
            (f"run:{PLAN_V1_RUN}/{perf_v1_id}", "total_return"),
            (f"run:{risk_ref_run}/vol", "volatility"),
        )
        v1_criteria = (
            ("c_sharpe", "sharpe_ratio", "Report out-of-sample Sharpe ratio."),
            ("c_return", "total_return", "Report out-of-sample total return."),
            ("c_vol", "volatility", "Report recovered annualized rolling volatility."),
        )
        rep_v1 = stack.report(
            REPORT_V1_ID,
            PLAN_V1_RUN,
            lambda seg: _report_request(
                REPORT_V1_ID,
                PLAN_V1_RUN,
                f"Summarize out-of-sample {active_strategy} performance and recovered volatility on {DATASET_ID}.",
                seg,
                v1_criteria,
                extra_ids=(DATASET_ID, active_strategy, PLAN_V1_RUN, risk_ref_run),
            ),
            v1_refs,
        )
        milestones["report_v1_status"] = rep_v1.status

        # 6. Approved recipe refresh (v2) -> AUTO_CONTINUE, 0 LLM calls, anchored split, claim_v1 demoted
        refresh_card = _data_card(
            DATA_V2_RUN,
            f"Refresh {DATASET_ID} using approved recipe {RECIPE_KEY}.",
            (("c_refresh", f"Refresh {DATASET_ID} to latest SPY bars.", "refresh"),),
        )
        d2 = stack.ingest_dataset(refresh_card, recipe_key=RECIPE_KEY)
        milestones["data_v2_ref"] = d2.dataset_ref
        milestones["data_v2_source"] = d2.source

        # 7. Freshness enforcement: v1 claim demoted -> stale report escalates (0 LLM calls) -> v1 plan rejected
        claim_after = stack.evidence.current(CLAIM_V1_ID)
        milestones["claim_v1_demoted"] = claim_after is not None and claim_after.tier == "provisional"
        rep_stale = stack.report(
            REPORT_STALE_ID,
            PLAN_V1_RUN,
            lambda seg: _report_request(
                REPORT_STALE_ID,
                PLAN_V1_RUN,
                "Report stale v1 claim.",
                seg,
                (("c_claim", "verified_sharpe", "Report the verified Sharpe claim."),),
            ),
            ((f"evidence:{CLAIM_V1_ID}@1.verified", "verified_sharpe"),),
        )
        milestones["report_stale_status"] = rep_stale.status
        p_stale = stack.plan_research(_plan_card(PLAN_STALE_RUN, "1", strategy_name=active_strategy))
        milestones["plan_stale_route"] = p_stale.route

        # 8. Re-plan & fresh report on market_spy@2 using the same merged strategy
        p2 = stack.plan_research(_plan_card(PLAN_V2_RUN, "2", strategy_name=active_strategy))
        milestones["plan_v2_route"] = p2.route
        milestones["plan_v2_run_route"] = p2.run_route
        if p2.route == "ran" and p2.run_route == "completed":
            plan_v2_state = stack.runs.load(PLAN_V2_RUN)
            _, perf_v2_id = _oos_task_ids(plan_v2_state)
            ev_perf_v2 = stack.evidence.current(f"run-{PLAN_V2_RUN}-{perf_v2_id}")
            perf_v2 = plan_v2_state["tasks"][perf_v2_id]["output"]
            promo_v2 = stack.promote(Claim(
                CLAIM_V2_ID,
                "1",
                "performance",
                f"Refreshed out-of-sample Sharpe on {DATASET_ID} is {{{{metric:run:{PLAN_V2_RUN}/{perf_v2_id}:sharpe_ratio|.3f}}}}.",
                ((ev_perf_v2.evidence_id, ev_perf_v2.version),),
                run_id=PLAN_V2_RUN,
                claims={"verified_sharpe": str(perf_v2["sharpe_ratio"])},
            ))
            milestones["claim_v2_promoted"] = promo_v2.promoted
            v2_refs = (
                (f"run:{PLAN_V2_RUN}/{perf_v2_id}", "sharpe_ratio"),
                (f"run:{PLAN_V2_RUN}/{perf_v2_id}", "total_return"),
                (f"evidence:{CLAIM_V2_ID}@1.verified", "verified_sharpe"),
            )
            v2_criteria = (
                ("c_sharpe", "sharpe_ratio", "Report refreshed out-of-sample Sharpe ratio."),
                ("c_return", "total_return", "Report refreshed out-of-sample total return."),
                ("c_claim", "verified_sharpe", "Report the promoted verified Sharpe claim."),
            )
            rep_v2 = stack.report(
                REPORT_V2_ID,
                PLAN_V2_RUN,
                lambda seg: _report_request(
                    REPORT_V2_ID,
                    PLAN_V2_RUN,
                    f"Summarize refreshed {active_strategy} out-of-sample performance on {DATASET_ID}.",
                    seg,
                    v2_criteria,
                    extra_ids=(DATASET_ID, active_strategy, PLAN_V2_RUN, CLAIM_V2_ID),
                ),
                v2_refs,
            )
            milestones["report_v2_status"] = rep_v2.status
    finally:
        stack.close()
    return milestones


__all__ = [
    "APPROVAL_POLICY_PATH",
    "CLAIM_V1_ID",
    "CLAIM_V2_ID",
    "CODE_RUN",
    "DATASET_ID",
    "DATA_V1_RUN",
    "DATA_V2_RUN",
    "FEED_ID",
    "FIXED_CLOCK",
    "PINNED_TEMPLATES",
    "PLAN_STALE_RUN",
    "PLAN_V1_RUN",
    "PLAN_V2_RUN",
    "RECIPE_KEY",
    "REPORT_STALE_ID",
    "REPORT_V1_ID",
    "REPORT_V2_ID",
    "REVIEWER",
    "RISK_RUN",
    "default_market_feed",
    "make_stooq_csv_bytes",
    "run_campaign",
]
