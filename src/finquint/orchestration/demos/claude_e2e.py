"""Run the Phase 12 end-to-end governed multi-agent research campaign with a real model
(Claude serving data agent, coding agent, planner, repairer, blind reviewers, and reporter)
on one Stack, record it, and score it from durable state with the protected evals.e2e scorer.

    # live (costs money; needs `pip install anthropic` and ANTHROPIC_API_KEY); stops at --max-usd
    python -m finquint.orchestration.demos.claude_e2e --record --max-usd 2.0
    # optionally also fetch live SPY daily bars from Stooq/Yahoo and snapshot them for offline replay
    python -m finquint.orchestration.demos.claude_e2e --record --live-feed yahoo --max-usd 2.0
    # offline, from the saved recording
    python -m finquint.orchestration.demos.claude_e2e
"""
import argparse
import json
from pathlib import Path
import tempfile

from ..coding.policy import CONFIG_PATH as CODING_POLICY_PATH, CodingPolicy
from ..coding.sandbox import SubprocessSandbox
from ..data.market_feeds import HttpMarketFeed, MarketInstrument, RecordedFeed
from ..evals import e2e as suite
from ..models.core import ModelCaller
from ..models.replay import ReplayPlug
from .claude_coding import StableSandbox
from .claude_report import RECORDINGS, KeyedRecorder, TolerantReplay
from .claude_sweep import BudgetedPlug, BudgetExceeded

NAME = "e2e"
DEFAULT_MAX_USD = 2.0


def _live_market_feed(provider):
    vendor = "spy.us" if provider == "stooq" else "SPY"
    instruments = (
        MarketInstrument(
            instrument_id="spy_v1",
            symbol="SPY",
            vendor_symbol=vendor,
            description="SPDR S&P 500 ETF daily bars 2023-01-03 to 2024-09-09",
            start_date="2023-01-03",
            end_date="2024-09-09",
        ),
        MarketInstrument(
            instrument_id="spy_v2",
            symbol="SPY",
            vendor_symbol=vendor,
            description="SPDR S&P 500 ETF daily bars 2023-01-03 to 2024-10-07",
            start_date="2023-01-03",
            end_date="2024-10-07",
        ),
    )
    inner = HttpMarketFeed(
        suite.campaign.FEED_ID,
        instruments,
        provider=provider,
        description=f"Read-only {provider} daily equity/ETF bar feed",
        bar_close_rule="end_of_utc_day",
    )
    return RecordedFeed.recording(inner)


def paths(model, root=RECORDINGS):
    base = Path(root) / model / f"{NAME}.json"
    return (
        base,
        base.with_suffix(".keys.json"),
        base.with_suffix(".scores.json"),
        base.with_suffix(".feed.json"),
    )


def run(plug, model, *, market_feed=None):
    caller = ModelCaller(plug)
    coding_policy = CodingPolicy.from_file(CODING_POLICY_PATH)
    sandbox = StableSandbox(SubprocessSandbox(coding_policy), coding_policy.max_backtest_seconds)
    with tempfile.TemporaryDirectory(prefix="finquint-claude-e2e-", ignore_cleanup_errors=True) as directory:
        milestones = suite.run_campaign(
            directory,
            market_feed=market_feed,
            sandbox=sandbox,
            data_agent=caller,
            data_reviewer=caller,
            coder_agent=caller,
            code_reviewer=caller,
            planner_agent=caller,
            plan_reviewer=caller,
            repairer=caller,
            validator=caller,
            reporter=caller,
        )
        metrics = suite.score(directory)
        graded = suite.grade(metrics, milestones=milestones)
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


def record(model, *, max_usd=DEFAULT_MAX_USD, live_feed=None, plug=None, root=RECORDINGS, **plug_options):
    if plug is None:
        from ..models.claude import ClaudePlug   # optional install
        plug = ClaudePlug(model, **plug_options)
    budget = BudgetedPlug(plug, model=model, max_usd=max_usd)
    recorder = KeyedRecorder(budget)
    recording, keys, scores, feed_path = paths(model, root)
    recording.parent.mkdir(parents=True, exist_ok=True)
    feed = _live_market_feed(live_feed) if live_feed else suite.default_market_feed()
    try:
        document = run(recorder, model, market_feed=feed)
        complete = True
    except BudgetExceeded as exc:
        document, complete = {"stopped": str(exc)}, False
    except Exception as exc:   # keep spend and the partial recording on any crash
        document, complete = {"stopped": f"error: {exc!r}"}, False
    finally:
        recorder.save(recording)
        keys.write_text(json.dumps(recorder.keys, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        feed.save(feed_path)
    document["run"] = {
        "complete": complete,
        "api_calls": budget.calls,
        "usd": round(budget.spent, 4),
        "max_usd": max_usd,
        "feed": live_feed or "fixture_stooq",
    }
    scores.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return document


def replay(model, *, root=RECORDINGS):
    recording, keys, _, feed_path = paths(model, root)
    plug = TolerantReplay(ReplayPlug.load(recording), json.loads(keys.read_text(encoding="utf-8")))
    feed = RecordedFeed.load(feed_path) if feed_path.is_file() else suite.default_market_feed()
    return run(plug, model, market_feed=feed)


def comparable(document):
    return {k: v for k, v in document.items() if k != "run"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default="claude-opus-5-5")
    parser.add_argument("--record", action="store_true", help="call the real API (costs money) and save a recording")
    parser.add_argument("--live-feed", choices=("stooq", "yahoo"), default=None,
                        help="fetch live SPY daily bars from stooq or yahoo during --record and snapshot them")
    parser.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD)
    args = parser.parse_args(argv)
    document = (
        record(args.model, max_usd=args.max_usd, live_feed=args.live_feed)
        if args.record
        else replay(args.model)
    )
    if "stopped" in document:
        print(json.dumps(document, indent=1, sort_keys=True))
        return 1
    for check, ok in sorted(document["checks"].items()):
        print(f"{'PASS' if ok else 'FAIL'}  {check}")
    print(json.dumps({k: document[k] for k in ("summary", "run") if k in document}, indent=1, sort_keys=True))
    s = document["summary"]
    return 0 if s["criteria_passed"] == s["criteria_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
