"""Tests for Phase 12 host-owned external market data feeds and offline recording wrapper."""
from datetime import datetime, timezone
import json

import pytest

from finquint.orchestration.context.task_card import AcceptanceCriterion, TaskCard
from finquint.orchestration.data import (
    DataPolicy,
    FeedError,
    FeedRegistry,
    HttpMarketFeed,
    MarketInstrument,
    RecordedFeed,
    SimulatedDataAgent,
    SimulatedDataReviewer,
    parse_stooq_csv,
    parse_yahoo_chart_json,
)
from finquint.orchestration.evals import data as data_suite
from finquint.orchestration.evals.e2e import make_stooq_csv_bytes
from finquint.orchestration.host import Stack
from finquint.orchestration.models.core import ModelCaller
from finquint.orchestration.planning.catalog import CONFIG_PATH as DATASETS_PATH, FileDatasetCatalog


def _yahoo_json_bytes(periods=150):
    stooq_df = parse_stooq_csv(make_stooq_csv_bytes(periods=periods), "SPY")
    timestamps = [
        int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
        for d in stooq_df["timestamp"]
    ]
    payload = {
        "chart": {
            "result": [{
                "timestamp": timestamps,
                "indicators": {
                    "quote": [{
                        "open": stooq_df["open"].tolist(),
                        "close": stooq_df["close"].tolist(),
                        "high": stooq_df["high"].tolist(),
                        "low": stooq_df["low"].tolist(),
                        "volume": stooq_df["volume"].tolist(),
                    }]
                },
            }],
            "error": None,
        }
    }
    return json.dumps(payload).encode("utf-8")


def test_parse_stooq_csv_valid_and_date_filter():
    raw = make_stooq_csv_bytes(periods=30, start="2024-01-02")
    df = parse_stooq_csv(raw, "SPY", start_date="2024-01-10", end_date="2024-01-25")
    assert list(df.columns[:4]) == ["timestamp", "symbol", "open", "close"]
    assert set(df["symbol"]) == {"SPY"}
    assert df["timestamp"].min() >= "2024-01-10"
    assert df["timestamp"].max() <= "2024-01-25"
    assert len(df) > 0


@pytest.mark.parametrize("bad_payload", [
    b"",
    b"<html><body>Exceeded the daily hits limit</body></html>",
    b"No data",
    b"Date,High,Low\n2024-01-02,10,9\n",
    b"Date,Open,Close\nnot-a-date,10,11\n",
])
def test_parse_stooq_csv_fails_closed(bad_payload):
    with pytest.raises(FeedError):
        parse_stooq_csv(bad_payload, "SPY")


def test_parse_yahoo_chart_json_valid_and_fail_closed():
    raw = _yahoo_json_bytes(periods=25)
    df = parse_yahoo_chart_json(raw, "SPY")
    assert len(df) == 25
    assert list(df.columns[:4]) == ["timestamp", "symbol", "open", "close"]
    assert set(df["symbol"]) == {"SPY"}

    for bad in (
        b"",
        b"not json",
        json.dumps({"chart": {"error": {"code": "Not Found"}, "result": None}}).encode(),
        json.dumps({"chart": {"error": None, "result": []}}).encode(),
        json.dumps({"chart": {"error": None, "result": [{"timestamp": [1704153600], "indicators": {"quote": [{"open": [100.0], "close": []}]}}]}}).encode(),
    ):
        with pytest.raises(FeedError):
            parse_yahoo_chart_json(bad, "SPY")


def test_market_instrument_validation():
    with pytest.raises(ValueError):
        MarketInstrument("../etc", "SPY", "spy.us", "bad id")
    with pytest.raises(ValueError):
        MarketInstrument("spy_1", "bad symbol!", "spy.us", "bad sym")
    with pytest.raises(ValueError):
        MarketInstrument("spy_1", "SPY", "https://evil.com/x", "bad vendor")
    with pytest.raises(ValueError):
        MarketInstrument("spy_1", "SPY", "spy.us", "bad dates", start_date="2024-05-01", end_date="2024-01-01")


def test_http_market_feed_describe_zero_network_and_allowlist_enforcement():
    calls = []

    def transport(url, headers, timeout):
        calls.append((url, headers, timeout))
        return make_stooq_csv_bytes(periods=180)

    inst = MarketInstrument("spy_daily", "SPY", "spy.us", "SPY daily bars", start_date="2024-01-02", end_date="2024-09-09")
    feed = HttpMarketFeed("stooq_us", [inst], provider="stooq", min_interval_seconds=0.0, transport=transport)

    # describe() must not trigger network calls and exposes only declared opaque metadata.
    desc = feed.describe()
    assert calls == []
    assert desc["feed_id"] == "stooq_us"
    assert desc["instruments"][0]["instrument_id"] == "spy_daily"
    assert "vendor_symbol" not in desc["instruments"][0]

    # Arbitrary URLs, paths, or unknown IDs fail closed.
    for bad in ({"instrument_id": "https://evil.com/spy"}, {"instrument_id": "../spy"}, {"instrument_id": "unknown"}, {"url": "https://stooq.com"}):
        with pytest.raises(FeedError):
            feed.fetch(bad)
    assert calls == []

    # Valid opaque instrument_id fetches once over HTTPS to stooq.com.
    fetched = feed.fetch({"instrument_id": "spy_daily"}, clock=lambda: 1736942400.0)
    assert len(calls) == 1
    assert calls[0][0].startswith("https://stooq.com/q/d/l/?s=spy.us")
    assert fetched.uri == "feed://stooq_us/spy_daily"
    assert len(fetched.dataset.data) == 180
    assert "profile" in feed.describe()["instruments"][0]


def test_http_market_feed_rate_limit_and_max_bytes():
    now = [100.0]
    slept = []

    def fake_monotonic():
        return now[0]

    def fake_sleep(secs):
        slept.append(secs)
        now[0] += secs

    raw = make_stooq_csv_bytes(periods=10)
    inst = MarketInstrument("spy_1", "SPY", "spy.us", "SPY")
    feed = HttpMarketFeed(
        "stooq_rl",
        [inst],
        provider="stooq",
        min_interval_seconds=2.0,
        transport=lambda u, h, t: raw,
        monotonic=fake_monotonic,
        sleep=fake_sleep,
    )
    feed.fetch({"instrument_id": "spy_1"})
    now[0] += 0.5
    feed.fetch({"instrument_id": "spy_1"})
    assert slept == [pytest.approx(1.5)]

    capped = HttpMarketFeed(
        "stooq_cap",
        [inst],
        provider="stooq",
        max_bytes=50,
        min_interval_seconds=0.0,
        transport=lambda u, h, t: raw,
    )
    with pytest.raises(FeedError, match="max_bytes"):
        capped.fetch({"instrument_id": "spy_1"})


def test_recorded_feed_roundtrip_and_tamper_detection(tmp_path):
    raw = _yahoo_json_bytes(periods=180)
    inst = MarketInstrument("spy_yahoo", "SPY", "SPY", "SPY via Yahoo", start_date="2024-01-02", end_date="2024-09-09")
    live = HttpMarketFeed("yahoo_us", [inst], provider="yahoo", min_interval_seconds=0.0, transport=lambda u, h, t: raw)
    rec = RecordedFeed.recording(live)
    initial_desc = rec.describe()
    fetched_live = rec.fetch({"instrument_id": "spy_yahoo"}, clock=lambda: 1736942400.0)
    snap = rec.save(tmp_path / "spy_yahoo.json")

    replayed = RecordedFeed.load(snap)
    assert replayed.describe() == initial_desc
    fetched_replay = replayed.fetch({"instrument_id": "spy_yahoo"})
    assert fetched_replay.raw_sha256 == fetched_live.raw_sha256
    assert fetched_replay.uri == fetched_live.uri
    assert len(fetched_replay.dataset.data) == 180

    # Tampering with recorded CSV bytes fails closed on SHA-256 check.
    doc = json.loads(snap.read_text(encoding="utf-8"))
    key = next(iter(doc["entries"]))
    doc["entries"][key]["csv"] += "2024-12-31,SPY,999.0,999.0,999.0,999.0,1\n"
    snap.write_text(json.dumps(doc), encoding="utf-8")
    tampered = RecordedFeed.load(snap)
    with pytest.raises(FeedError, match="integrity check failed"):
        tampered.fetch({"instrument_id": "spy_yahoo"})


def test_data_service_ingests_http_market_feed_end_to_end(tmp_path):
    raw = make_stooq_csv_bytes(periods=180)
    inst = MarketInstrument("spy_daily", "SPY", "spy.us", "SPY daily bars", start_date="2024-01-02", end_date="2024-09-09")
    feed = HttpMarketFeed("stooq_us", [inst], provider="stooq", min_interval_seconds=0.0, transport=lambda u, h, t: raw)
    agent = ModelCaller(SimulatedDataAgent([{
        "dataset_id": "spy_stooq",
        "feed_id": "stooq_us",
        "feed_params": {"instrument_id": "spy_daily"},
        "description": "Daily SPY bars from Stooq.",
        "rationale": "ingest daily SPY bars",
    }]))
    stack = Stack(
        tmp_path,
        approval_key=data_suite._APPROVAL_KEY,
        capability_key=data_suite._CAPABILITY_KEY,
        approval_policy=data_suite.APPROVAL_POLICY_PATH,
        registry=None,
        clock=data_suite._clock,
        dataset_catalog=FileDatasetCatalog.from_file(DATASETS_PATH),
        data_policy=DataPolicy.from_file(data_suite.DATA_POLICY_PATH),
        data_feeds=FeedRegistry([feed]),
        data_agent=agent,
        data_reviewer=ModelCaller(SimulatedDataReviewer()),
    )
    try:
        card = TaskCard(
            "run-stooq-spy",
            "data",
            "Ingest daily SPY bars from stooq_us as spy_stooq.",
            (AcceptanceCriterion("c1", "Use stooq_us instrument spy_daily for SPY.", "feed"),),
            "sha-test",
            {"demo_prices": "1"},
        )
        out = stack.ingest_dataset(card)
        assert out.route == "awaiting_approval"
        req = [r for r in stack.approvals.requests(status="pending") if r.run_id == "run-stooq-spy"][0]
        rec = stack.approvals.decide(req.request_id, reviewer=data_suite.REVIEWER, decision="approve", notes="ok")
        final = stack.resume_dataset_registration("run-stooq-spy", rec.record_id)
        assert final.route == "registered"
        assert final.dataset_ref == "spy_stooq@1"
        assert len(stack.data_catalog.load("spy_stooq@1")) == 180
    finally:
        stack.close()
