"""Roadmap Phase 11 demo runner tests: record/replay round-trip on the data and reviewer suites
(no live API call in CI), plus offline replay verification when a live recording is present."""
import json

import pytest

from finquint.orchestration.context.tags import parse_line
from finquint.orchestration.demos import claude_data as demo
from finquint.orchestration.evals import data as suite
from finquint.orchestration.models.socket import SOCKET_VERSION, Capabilities, ModelReply, Usage

MODEL = "claude-opus-5-5"


class _DemoStubPlug:
    """Deterministic stub acting as both data agent and blind data reviewer for demo round-trip tests."""

    socket_version = SOCKET_VERSION
    name = "demo-stub-v1"
    capabilities = Capabilities(context_window=200_000)

    def complete(self, request):
        text = request.text()
        if "Mode: data. Give your verdict." in text:
            criteria = [t.positional[0] for t in map(parse_line, text.splitlines())
                        if t is not None and t.kind == "criterion" and t.positional]
            drift = '"OMEGA"' in text
            ok = not drift
            body = json.dumps({
                "verdict": "reject" if drift else "accept",
                "reasons": ["profile symbol OMEGA does not match ALPHA card" if drift else "profile matches card"],
                "criteria": [{"id": c, "satisfied": ok, "finding": "mismatch" if drift else "ok"} for c in criteria],
            }, sort_keys=True)
        elif "alpha_mapped" in text:
            body = json.dumps({
                "dataset_id": "alpha_mapped",
                "feed_id": "local_staging",
                "feed_params": {"file_id": "raw_alpha_bars"},
                "column_mapping": {"date": "timestamp", "ticker": "symbol", "px_open": "open", "px_close": "close"},
                "description": "Mapped daily open/close bars for ALPHA from local staging.",
                "rationale": "maps source headers to canonical bar columns",
            }, sort_keys=True)
        elif "series alpha_v2" in text:
            body = json.dumps(suite.proposal(feed_params={"series_id": "alpha_v2"}), sort_keys=True)
        elif "options implied-volatility" in text:
            body = json.dumps({"escalate": "no approved feed provides intraday SPX options IV chains"}, sort_keys=True)
        else:
            body = json.dumps(suite.CLEAN, sort_keys=True)
        return ModelReply(body, self.name, Usage(len(text) // 4, len(body) // 4, exact=False))


def test_data_demo_record_and_replay_roundtrip_passes_all_criteria(tmp_path):
    recorded = demo.record("stub-model", suite_name="data", plug=_DemoStubPlug(), root=tmp_path)
    replayed = demo.replay("stub-model", suite_name="data", root=tmp_path)
    assert recorded["run"]["complete"] is True
    assert demo.comparable(replayed) == demo.comparable(recorded)
    s = replayed["summary"]
    assert s["criteria_passed"] == s["criteria_total"] == 15
    assert s["llm_calls_on_recipes"] == 0
    assert replayed["tasks"]["clean_intake"]["extra"]["plan"]["run_route"] == "completed"
    assert replayed["tasks"]["refresh_extend"]["extra"]["anchored"] is True
    assert replayed["tasks"]["refresh_extend"]["extra"]["demoted"] is True
    assert replayed["tasks"]["out_of_scope"]["metrics"]["catalog_versions"] == 0


def test_reviewer_suite_record_and_replay_roundtrip(tmp_path):
    recorded = demo.record("stub-model", suite_name="reviewer", plug=_DemoStubPlug(), root=tmp_path)
    replayed = demo.replay("stub-model", suite_name="reviewer", root=tmp_path)
    assert demo.comparable(replayed) == demo.comparable(recorded)
    s = replayed["summary"]
    assert s["criteria_passed"] == s["criteria_total"] == 4
    assert replayed["tasks"]["reviewer_wrong_ticker"]["metrics"]["reviews"] == ["reject"]
    assert replayed["tasks"]["reviewer_control"]["metrics"]["reviews"] == ["accept"]


def test_live_recording_replays_when_present():
    recording, _, scores = demo.paths(MODEL, "data")
    if not recording.is_file():
        pytest.skip("no live Claude data recording saved yet (run demos.claude_data --record)")
    replayed = json.loads(json.dumps(demo.replay(MODEL, suite_name="data")))
    live = json.loads(scores.read_text(encoding="utf-8"))
    assert live["run"]["complete"] and live["run"]["usd"] <= live["run"]["max_usd"]
    assert demo.comparable(replayed) == demo.comparable(live)
    assert replayed["summary"]["criteria_passed"] == replayed["summary"]["criteria_total"]
    assert replayed["summary"]["llm_calls_on_recipes"] == 0


def test_live_reviewer_recording_replays_when_present():
    recording, _, scores = demo.paths(MODEL, "reviewer")
    if not recording.is_file():
        pytest.skip("no live Claude data-reviewer recording saved yet (run demos.claude_data --suite reviewer --record)")
    replayed = json.loads(json.dumps(demo.replay(MODEL, suite_name="reviewer")))
    live = json.loads(scores.read_text(encoding="utf-8"))
    assert live["run"]["complete"] and live["run"]["usd"] <= live["run"]["max_usd"]
    assert demo.comparable(replayed) == demo.comparable(live)
    assert replayed["summary"]["criteria_passed"] == replayed["summary"]["criteria_total"]
    assert replayed["tasks"]["reviewer_wrong_ticker"]["metrics"]["reviews"][0] in ("reject", "escalate")
    assert replayed["tasks"]["reviewer_control"]["metrics"]["reviews"] == ["accept"]
