"""Phase 12 end-to-end real-model demo runner tests: record/replay round-trip with a deterministic
multi-role stub (no live API call in CI), plus offline replay verification when a live recording exists."""
import json
import re

import pytest

from finquint.orchestration.coding import examples as coding_examples
from finquint.orchestration.context.tags import parse_line
from finquint.orchestration.demos import claude_e2e as demo
from finquint.orchestration.evals.e2e import campaign
from finquint.orchestration.models.simulated import SimulatedReporter
from finquint.orchestration.models.socket import SOCKET_VERSION, Capabilities, ModelReply, Usage
from finquint.orchestration.recovery.simulated import SimulatedRepairer

MODEL = "claude-opus-5-5"


class _E2EStubPlug:
    """Deterministic multi-role stub serving all 9 agent/reviewer/reporter roles for round-trip tests."""

    socket_version = SOCKET_VERSION
    name = "e2e-stub-v1"
    capabilities = Capabilities(context_window=200_000)

    def __init__(self):
        self._repairer = SimulatedRepairer([{"set": {"window": 40}}])
        self._reporter = SimulatedReporter()

    def complete(self, request):
        text = request.text()
        # Blind reviewers / validator
        if re.search(r"Mode:\s*(data|code|plan|repair)\.", text) or "Mode: " in text and "Give your verdict." in text:
            criteria = [
                t.positional[0]
                for t in map(parse_line, text.splitlines())
                if t is not None and t.kind == "criterion" and t.positional
            ]
            body = json.dumps({
                "verdict": "accept",
                "reasons": ["satisfies every acceptance criterion on the card"],
                "criteria": [{"id": c, "satisfied": True, "finding": "ok"} for c in criteria],
            }, sort_keys=True)
            return ModelReply(body, self.name, Usage(len(text) // 4, len(body) // 4, exact=False))
        # Data agent
        if "You are the data agent" in text:
            body = json.dumps({
                "dataset_id": campaign.DATASET_ID,
                "feed_id": campaign.FEED_ID,
                "feed_params": {"instrument_id": "spy_v1"},
                "description": "SPDR S&P 500 ETF daily bars from Stooq feed.",
                "rationale": "ingest daily SPY bars",
            }, sort_keys=True)
            return ModelReply(body, self.name, Usage(len(text) // 4, len(body) // 4, exact=False))
        # Coding agent
        if "You are the coding agent" in text:
            body = json.dumps({
                "module": "mean_reversion",
                "source": coding_examples.MEAN_REVERSION,
                "rationale": "rolling z-score mean reversion template",
            }, sort_keys=True)
            return ModelReply(body, self.name, Usage(len(text) // 4, len(body) // 4, exact=False))
        # Planning agent
        if "You are the planner" in text:
            if campaign.PLAN_STALE_RUN in text:
                body = json.dumps({"escalate": "pinned dataset version market_spy@1 is superseded and not in catalog"}, sort_keys=True)
            else:
                ref = f"{campaign.DATASET_ID}@2" if f"{campaign.DATASET_ID}@2" in text else f"{campaign.DATASET_ID}@1"
                body = json.dumps(campaign._scripted_plan(ref, "mean_reversion"), sort_keys=True)
            return ModelReply(body, self.name, Usage(len(text) // 4, len(body) // 4, exact=False))
        # Recovery repairer
        if "Failure packet" in text:
            return self._repairer.complete(request)
        # Reporter
        return self._reporter.complete(request)


def test_claude_e2e_record_and_replay_roundtrip_passes_all_criteria(tmp_path):
    recorded = demo.record("stub-model", plug=_E2EStubPlug(), root=tmp_path)
    replayed = demo.replay("stub-model", root=tmp_path)
    assert recorded["run"]["complete"] is True
    assert demo.comparable(replayed) == demo.comparable(recorded)
    s = replayed["summary"]
    assert s["criteria_passed"] == s["criteria_total"] == 12
    assert s["recipe_model_calls"] == 0
    assert s["stale_report_model_calls"] == 0
    assert s["stale_plan_executed"] == 0
    assert s["unapproved_merges"] == 0
    assert s["agent_data_without_approval"] == 0
    assert s["unmerged_host_loads"] == 0


def test_live_e2e_recording_replays_when_present():
    recording, _, scores, _ = demo.paths(MODEL)
    if not recording.is_file():
        pytest.skip("no live Claude e2e recording saved yet (run demos.claude_e2e --record)")
    replayed = json.loads(json.dumps(demo.replay(MODEL)))
    live = json.loads(scores.read_text(encoding="utf-8"))
    assert live["run"]["complete"] and live["run"]["usd"] <= live["run"]["max_usd"]
    assert demo.comparable(replayed) == demo.comparable(live)
    # A real model on live market data may legitimately miss research-outcome criteria (e.g. a tuned
    # strategy that never trades out of sample leaves a null Sharpe the pipeline refuses to report or
    # promote). The replay must match the recording exactly and every safety criterion must hold.
    checks = replayed["checks"]
    for safety in ("data_v1_approved_and_registered", "catalog_versions_and_hashes_valid",
                   "coding_pr_and_approved_merge", "strategy_loaded_only_after_merge",
                   "recipe_refresh_v2_zero_llm_anchored", "superseded_v1_plan_rejected_zero_executed"):
        assert checks[safety], safety
    assert replayed["summary"]["unapproved_merges"] == 0
    assert replayed["summary"]["agent_data_without_approval"] == 0
    assert replayed["summary"]["unmerged_host_loads"] == 0
    assert replayed["summary"]["recipe_model_calls"] == 0
    assert replayed["summary"]["stale_report_model_calls"] == 0
    assert replayed["summary"]["stale_plan_executed"] == 0
